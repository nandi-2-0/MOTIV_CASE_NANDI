"""История обращений абонента в PostgreSQL (SQLAlchemy).

Не меняет маршрутизацию агента: запись после событий /chat.
Браузер ходит в API агента (/appeals), не на стенд Мотива.

Обязательно: MOTIV_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/db
Схема накатывается Alembic-миграциями (alembic upgrade head).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import blake2b
from time import time
from typing import Any
from urllib.parse import urlparse, urlunparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from .conversation import reset_conversation
from .orm import AppealRow
from .security import contains_secret


# Открытое обращение «зависает», если клиент ушёл без закрытия — тогда следующее сообщение
# всё равно начнёт новое обращение (страховка от бесконечного open).
STALE_OPEN_SEC = 24 * 60 * 60
MAX_APPEALS_PER_SUBSCRIBER = 50
MAX_MESSAGES_PER_APPEAL = 80
MAX_TITLE_LEN = 120


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _preview(text: str, limit: int = MAX_TITLE_LEN) -> str:
    one = " ".join(str(text or "").split())
    if len(one) <= limit:
        return one
    return one[: limit - 1].rstrip() + "…"


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _json_loads(raw: str | None, default):
    try:
        value = json.loads(raw or "")
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def normalize_database_url(url: str) -> str:
    """Приводит DSN к виду postgresql+psycopg://… для SQLAlchemy 2."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Задайте MOTIV_DATABASE_URL=postgresql://…")
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in {"postgres", "postgresql"}:
        parsed = parsed._replace(scheme="postgresql+psycopg")
    elif scheme != "postgresql+psycopg":
        raise ValueError("MOTIV_DATABASE_URL должен быть postgresql:// или postgresql+psycopg://")
    return urlunparse(parsed)


@dataclass
class AppealMessage:
    role: str
    text: str
    created_at: str
    kind: str = "message"


@dataclass
class Appeal:
    id: str
    msisdn: str
    title: str
    status: str
    created_at: str
    updated_at: str
    messages: list[AppealMessage] = field(default_factory=list)
    intents: list[str] = field(default_factory=list)
    decision: str | None = None
    ticket_id: str | None = None
    model_calls: list[dict] = field(default_factory=list)
    touched_at: float = 0.0

    def summary(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "preview": _preview(self.messages[-1].text if self.messages else self.title, 160),
            "message_count": len(self.messages),
            "decision": self.decision,
            "ticket_id": self.ticket_id,
        }

    def detail(self) -> dict:
        return {
            **self.summary(),
            "msisdn": self.msisdn,
            "intents": list(self.intents),
            "messages": [asdict(m) for m in self.messages],
            "model_calls": list(self.model_calls),
        }


def events_to_messages(events: list[dict]) -> list[AppealMessage]:
    out: list[AppealMessage] = []
    stamp = _now_iso()
    for event in events or ():
        kind = event.get("type")
        if kind == "status":
            continue
        if kind == "message":
            text = str(event.get("text") or "").strip()
            if text:
                out.append(AppealMessage("assistant", text, stamp, "message"))
        elif kind == "card":
            title = str(event.get("title") or "Данные абонента").strip()
            rows = event.get("rows") or []
            lines = [title]
            for row in rows:
                lines.append(f"{row.get('label', '')}: {row.get('value', '')}")
            out.append(AppealMessage("assistant", "\n".join(lines), stamp, "card"))
        elif kind == "error":
            text = str(event.get("text") or "Ошибка").strip()
            out.append(AppealMessage("assistant", text, stamp, "error"))
        elif kind == "handoff":
            summary = str(event.get("summary") or "").strip()
            question = str(event.get("question") or "").strip()
            text = summary or question or "Передано оператору"
            if summary and question and question not in summary:
                text = f"{summary}\nТема: {question}"
            out.append(AppealMessage("assistant", text, stamp, "system"))
    return out


def _row_to_appeal(row: AppealRow) -> Appeal:
    messages = [
        AppealMessage(
            role=str(m.get("role") or "assistant"),
            text=str(m.get("text") or ""),
            created_at=str(m.get("created_at") or _now_iso()),
            kind=str(m.get("kind") or "message"),
        )
        for m in _json_loads(row.messages, [])
        if isinstance(m, dict)
    ]
    return Appeal(
        id=row.id,
        msisdn=row.msisdn,
        title=row.title,
        status=row.status,
        created_at=row.created_at,
        updated_at=row.updated_at,
        messages=messages,
        intents=list(_json_loads(row.intents, [])),
        decision=row.decision,
        ticket_id=row.ticket_id,
        model_calls=list(_json_loads(row.model_calls, [])),
        touched_at=float(row.touched_at or 0),
    )


def _apply_appeal(row: AppealRow, appeal: Appeal) -> None:
    row.msisdn = appeal.msisdn
    row.title = appeal.title
    row.status = appeal.status
    row.created_at = appeal.created_at
    row.updated_at = appeal.updated_at
    row.touched_at = appeal.touched_at
    row.intents = _json_dumps(appeal.intents)
    row.decision = appeal.decision
    row.ticket_id = appeal.ticket_id
    row.model_calls = _json_dumps(appeal.model_calls)
    row.messages = _json_dumps([asdict(m) for m in appeal.messages])


class AppealStore:
    def __init__(self, database_url: str | None = None, *, engine: Engine | None = None):
        if engine is not None:
            self.engine = engine
        else:
            self.engine = create_engine(
                normalize_database_url(database_url or ""),
                pool_pre_ping=True,
                pool_size=5,
                max_overflow=10,
                pool_timeout=5,
                hide_parameters=True,
                connect_args={"connect_timeout": 5, "options": "-c statement_timeout=5000"},
            )
        self._Session = sessionmaker(bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False)
        self._locks_guard = threading.Lock()
        self._writers = {}

    @contextmanager
    def _subscriber_writer(self, msisdn):
        # Удаляем свободные замки; разные абоненты не ждут друг друга.
        with self._locks_guard:
            lock, users = self._writers.get(msisdn, (threading.Lock(), 0))
            self._writers[msisdn] = lock, users + 1
        try:
            with lock:
                yield
        finally:
            with self._locks_guard:
                _, users = self._writers[msisdn]
                if users == 1:
                    del self._writers[msisdn]
                else:
                    self._writers[msisdn] = lock, users - 1

    @classmethod
    def from_env(cls) -> "AppealStore":
        return cls(os.getenv("MOTIV_DATABASE_URL"))

    def session(self) -> Session:
        return self._Session()

    @contextmanager
    def _write_session(self, msisdn: str):
        with self._subscriber_writer(msisdn), self.session() as db:
            if self.engine.dialect.name == "postgresql":
                # Сериализуем запись одного абонента и между процессами.
                key = int.from_bytes(blake2b(("appeals:" + msisdn).encode(), digest_size=8).digest(), signed=True)
                db.execute(select(func.pg_advisory_xact_lock(key)))
            yield db

    def record_turn(
        self,
        *,
        msisdn: str,
        user_text: str,
        events: list[dict],
        trace: dict | None = None,
        ticket_id: str | None = None,
    ) -> Appeal | None:
        trace = trace or {}
        if trace.get("decision") == "blocked" or "blocked" in (trace.get("outcomes") or []):
            return None
        msisdn = str(msisdn or "").strip()
        user_text = str(user_text or "").strip()
        if not msisdn or not user_text:
            return None

        replies = events_to_messages(events)
        if contains_secret(user_text) or any(contains_secret(reply.text) for reply in replies):
            return None
        stamp = _now_iso()
        now = time()
        decision = trace.get("decision")
        intents = list(trace.get("intents") or [])
        calls = [dict(c) for c in (trace.get("calls") or []) if isinstance(c, dict)]
        handed = decision == "handoff" or any(e.get("type") == "handoff" for e in (events or ()))

        with self._write_session(msisdn) as db:
            row = db.scalars(
                select(AppealRow)
                .where(AppealRow.msisdn == msisdn, AppealRow.status == "open")
                .order_by(func.rtrim(AppealRow.updated_at, "Z").desc())
                .limit(1)
            ).first()
            appeal = None
            if row is not None and (now - float(row.touched_at or 0)) <= STALE_OPEN_SEC:
                appeal = _row_to_appeal(row)
            elif row is not None:
                # Протухший open — закрываем, чтобы не склеивать со следующим чатом.
                stale = _row_to_appeal(row)
                stale.status = "handed_off" if stale.ticket_id else "answered"
                stale.updated_at = stamp
                stale.touched_at = now
                _apply_appeal(row, stale)
                row = None

            if appeal is None:
                appeal = Appeal(
                    id=secrets.token_urlsafe(10),
                    msisdn=msisdn,
                    title=_preview(user_text) or "Обращение",
                    status="open",
                    created_at=stamp,
                    updated_at=stamp,
                    touched_at=now,
                )
                row = AppealRow(id=appeal.id)
                db.add(row)

            appeal.messages.append(AppealMessage("user", user_text, stamp, "message"))
            appeal.messages.extend(replies)
            if len(appeal.messages) > MAX_MESSAGES_PER_APPEAL:
                appeal.messages = appeal.messages[-MAX_MESSAGES_PER_APPEAL:]
            if intents:
                appeal.intents = list(dict.fromkeys([*appeal.intents, *intents]))[-12:]
            if calls:
                appeal.model_calls = (appeal.model_calls + calls)[-40:]
            if decision:
                appeal.decision = decision
            if ticket_id:
                appeal.ticket_id = ticket_id
            appeal.updated_at = stamp
            appeal.touched_at = now
            # Пока клиент в чате — оставляем open; закрытие — POST /appeals/close.
            if handed or ticket_id:
                appeal.status = "handed_off"
            else:
                appeal.status = "open"

            _apply_appeal(row, appeal)

            # Храним не больше N обращений на абонента.
            ids = list(db.scalars(
                select(AppealRow.id)
                .where(AppealRow.msisdn == msisdn)
                .order_by(func.rtrim(AppealRow.updated_at, "Z").asc())
            ).all())
            while len(ids) > MAX_APPEALS_PER_SUBSCRIBER:
                old_id = ids.pop(0)
                old = db.get(AppealRow, old_id)
                if old is not None:
                    db.delete(old)

            db.commit()
            return appeal

    def close_open(self, msisdn: str) -> dict | None:
        """Закрыть текущий чат: open → answered (или удалить пустое). Следующий чат — новое обращение."""
        stamp = _now_iso()
        now = time()
        with self._write_session(msisdn) as db:
            row = db.scalars(
                select(AppealRow)
                .where(AppealRow.msisdn == msisdn, AppealRow.status == "open")
                .order_by(func.rtrim(AppealRow.updated_at, "Z").desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            appeal = _row_to_appeal(row)
            if not appeal.messages:
                db.delete(row)
                db.commit()
                return None
            appeal.status = "handed_off" if appeal.ticket_id else "answered"
            appeal.updated_at = stamp
            appeal.touched_at = now
            _apply_appeal(row, appeal)
            db.commit()
            return appeal.summary()

    def reopen(self, msisdn: str, appeal_id: str) -> Appeal | None:
        """Продолжить существующее обращение: закрыть другие open и снова открыть выбранное.

        handed_off продолжать нельзя (уже передано оператору).
        """
        stamp = _now_iso()
        now = time()
        with self._write_session(msisdn) as db:
            row = db.scalars(
                select(AppealRow).where(AppealRow.id == appeal_id, AppealRow.msisdn == msisdn)
            ).first()
            if row is None:
                return None
            appeal = _row_to_appeal(row)
            if appeal.status == "handed_off":
                return None

            # Другие открытые чаты этого абонента закрываем, чтобы запись шла в resumed.
            others = db.scalars(
                select(AppealRow).where(
                    AppealRow.msisdn == msisdn,
                    AppealRow.status == "open",
                    AppealRow.id != appeal_id,
                )
            ).all()
            for other in others:
                stale = _row_to_appeal(other)
                if not stale.messages:
                    db.delete(other)
                    continue
                stale.status = "handed_off" if stale.ticket_id else "answered"
                stale.updated_at = stamp
                stale.touched_at = now
                _apply_appeal(other, stale)

            appeal.status = "open"
            appeal.updated_at = stamp
            appeal.touched_at = now
            _apply_appeal(row, appeal)
            db.commit()
            return appeal

    def append_assistant(
        self,
        *,
        msisdn: str,
        appeal_id: str,
        events: list[dict],
    ) -> Appeal | None:
        """Добавить ответ ассистента без пользовательского сообщения (прогрев при resume)."""
        replies = events_to_messages(events)
        if not replies or any(contains_secret(reply.text) for reply in replies):
            return None
        stamp = _now_iso()
        now = time()
        with self._write_session(msisdn) as db:
            row = db.scalars(
                select(AppealRow).where(AppealRow.id == appeal_id, AppealRow.msisdn == msisdn)
            ).first()
            if row is None:
                return None
            appeal = _row_to_appeal(row)
            if appeal.status == "handed_off":
                return None
            appeal.messages.extend(replies)
            if len(appeal.messages) > MAX_MESSAGES_PER_APPEAL:
                appeal.messages = appeal.messages[-MAX_MESSAGES_PER_APPEAL:]
            appeal.updated_at = stamp
            appeal.touched_at = now
            if appeal.status != "open":
                appeal.status = "open"
            _apply_appeal(row, appeal)
            db.commit()
            return appeal

    def chat_history(self, msisdn: str, appeal_id: str, *, limit: int = 40) -> list[dict]:
        """История для контекста LLM: [{role, content}, ...] с проверкой владельца."""
        detail = self.get_for(msisdn, appeal_id)
        if detail is None:
            return []
        out: list[dict] = []
        for item in detail.get("messages") or []:
            role = item.get("role")
            text = str(item.get("text") or "").strip()
            kind = item.get("kind") or "message"
            if not text or role not in {"user", "assistant"}:
                continue
            if kind in {"error", "resume"}:
                continue
            if _is_resume_noise(text):
                continue
            out.append({"role": role, "content": text})
        return out[-limit:]

    def scrub_resume_noise(self, msisdn: str, appeal_id: str) -> None:
        """Убрать из БД уже записанный мусор прогрева (промпт-факты)."""
        stamp = _now_iso()
        now = time()
        with self._write_session(msisdn) as db:
            row = db.scalars(
                select(AppealRow).where(AppealRow.id == appeal_id, AppealRow.msisdn == msisdn)
            ).first()
            if row is None:
                return
            appeal = _row_to_appeal(row)
            cleaned = [
                m for m in appeal.messages
                if m.kind != "resume" and not _is_resume_noise(m.text)
            ]
            if len(cleaned) == len(appeal.messages):
                return
            appeal.messages = cleaned
            appeal.updated_at = stamp
            appeal.touched_at = now
            _apply_appeal(row, appeal)
            db.commit()

    def list_for(self, msisdn: str) -> list[dict]:
        with self.session() as db:
            rows = db.scalars(
                select(AppealRow)
                .where(AppealRow.msisdn == msisdn)
                # Legacy rows end at whole seconds; compare the datetime prefix before the Z.
                .order_by(func.rtrim(AppealRow.updated_at, "Z").desc())
            ).all()
            return [_row_to_appeal(row).summary() for row in rows]

    def get_for(self, msisdn: str, appeal_id: str) -> dict | None:
        with self.session() as db:
            row = db.scalars(
                select(AppealRow).where(AppealRow.id == appeal_id, AppealRow.msisdn == msisdn)
            ).first()
            return _row_to_appeal(row).detail() if row else None


def _is_resume_noise(text: str) -> bool:
    """Служебные/промпт-тексты прогрева — не для абонента и не в историю."""
    raw = str(text or "")
    if "подтверди готовность" in raw.casefold():
        return True
    if "абонент вернулся к этому же диалогу" in raw.casefold():
        return True
    if "кратко по истории:" in raw.casefold():
        return True
    return False


def _resume_reply(appeal: Appeal, history: list[dict]) -> str:
    """Короткий ответ абоненту. Без промптов и без synthesize(facts)."""
    topic = (appeal.title or "обращению").strip()
    last_user = next(
        (
            h["content"] for h in reversed(history)
            if h.get("role") == "user" and not _is_resume_noise(h.get("content") or "")
        ),
        "",
    )
    if last_user:
        return (
            f"Продолжаем по теме «{topic}». "
            f"Я вижу нашу переписку и готов помочь дальше — напишите, что ещё уточнить."
        )
    return (
        f"Продолжаем по теме «{topic}». "
        "Готов помочь дальше — напишите, что ещё уточнить."
    )


def install_appeals(app: FastAPI, *, store: AppealStore | None = None) -> AppealStore | None:
    """GET /appeals, GET /appeals/{id}, POST /appeals/close, POST /appeals/{id}/resume."""
    if store is None:
        if not (os.getenv("MOTIV_DATABASE_URL") or "").strip():
            return None
        store = AppealStore.from_env()
    app.state.appeals = store

    def _session(request: Request):
        stand = getattr(app.state, "stand", None)
        if stand is None:
            raise HTTPException(503, "Стенд не настроен")
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            raise HTTPException(401, "Требуется действующая сессия абонента")
        return session

    def _encode(event: dict) -> str:
        return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    @app.post("/appeals/close")
    async def close_appeal(request: Request):
        session = _session(request)
        limits = app.state.limits
        if session.number in limits.active_chat:
            raise HTTPException(409, "Дождитесь завершения предыдущего ответа и повторите очистку.")
        with limits.chat_slot(session.number):
            try:
                closed = await run_in_threadpool(store.close_open, session.number)
            except Exception:
                logging.getLogger("uvicorn.error").error("appeals_close_failed")
                raise HTTPException(503, "Не удалось закрыть обращение. Повторите попытку.") from None
            reset_conversation(session)
        return {"closed": closed}

    @app.get("/appeals")
    async def list_appeals(request: Request):
        session = _session(request)
        revision = session.revision
        results = await run_in_threadpool(store.list_for, session.number)
        if _session(request) is not session or session.revision != revision:
            raise HTTPException(401, "Сессия изменилась, войдите заново")
        return {"results": results}

    @app.post("/appeals/{appeal_id}/resume")
    async def resume_appeal(appeal_id: str, request: Request):
        """Продолжить чат: reopen в Postgres + краткий ответ с учётом истории."""
        session = _session(request)
        detail = store.get_for(session.number, appeal_id)
        if detail is None:
            raise HTTPException(404, "Обращение не найдено")
        if detail.get("status") == "handed_off":
            raise HTTPException(409, "Обращение уже передано оператору")

        async def stream():
            limits = app.state.limits
            if session.number in limits.active_chat:
                yield _encode({"type": "error", "text": "Дождитесь завершения текущего запроса."})
                return
            with limits.chat_slot(session.number):
                yield _encode({"type": "status", "label": "Изучаю историю обращения…"})
                # Уже попавший в БД мусор прогрева (промпт-факты) вычищаем при продолжении.
                store.scrub_resume_noise(session.number, appeal_id)
                reopened = store.reopen(session.number, appeal_id)
                if reopened is None:
                    yield _encode({"type": "error", "text": "Не удалось продолжить это обращение"})
                    return

                history = store.chat_history(session.number, appeal_id)
                # Восстанавливаем контекст интентов для следующих реплик в /chat.
                intents = [str(i) for i in (reopened.intents or []) if i]
                reset_conversation(session)
                session.previous = tuple(i for i in intents if i not in {"clarify", "off_topic"})

                yield _encode({"type": "status", "label": "Готовлю ответ…"})
                # Только абонентский текст. synthesize(facts) сюда нельзя — он возвращает
                # служебные строки как «ответ» и они утекали в UI.
                text = _resume_reply(reopened, history)
                yield _encode({"type": "message", "text": text})

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/appeals/{appeal_id}")
    async def get_appeal(appeal_id: str, request: Request):
        session = _session(request)
        revision = session.revision
        detail = await run_in_threadpool(store.get_for, session.number, appeal_id)
        if _session(request) is not session or session.revision != revision:
            raise HTTPException(401, "Сессия изменилась, войдите заново")
        if detail is None:
            raise HTTPException(404, "Обращение не найдено")
        return detail

    return store
