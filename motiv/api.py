"""HTTP-контракт и сборка зависимостей демонстрационного бэкенда."""

import os
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Callable, Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi import Path as PathParam
from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.concurrency import run_in_threadpool

from .application import (
    ActionDenied, AnswerModel, IntentModel, MissingAttachment, MissingSession, ProviderError, SupportAgent,
    TurnConflict, TurnInput,
)
from .billing import Billing
from .subscriber_api import install_subscriber_api
from .domain import Decision, Intent, Reason
from .knowledge import DEFAULT_SNAPSHOT, GraphKnowledge
from .parsing import MAX_UPLOAD, ExtractionError, UnsupportedAttachment, parse_attachment
from .providers import DeepSeek, DemoDiagnostics, DemoModel
from .storage import SqliteStore


IDENTIFIER = r"^[a-f0-9]{32}$"
ObjectId = Annotated[str, Field(pattern=IDENTIFIER)]
SessionId = Annotated[str, PathParam(pattern=IDENTIFIER)]
ReplayKey = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_.-]{1,80}$")]


class Settings(BaseModel):
    provider: Literal["mock", "deepseek"] = "mock"
    database: Path = Path(".local/motiv.sqlite3")
    knowledge_path: Path = DEFAULT_SNAPSHOT
    key: str = Field(default="", repr=False)
    model: str = "deepseek-v4-pro"
    effort: Literal["none", "low", "high", "max"] = "high"

    @classmethod
    def from_env(cls):
        return cls(
            provider=os.getenv("MOTIV_PROVIDER", "mock"),
            database=Path(os.getenv("MOTIV_DB_PATH", ".local/motiv.sqlite3")),
            knowledge_path=Path(os.getenv("MOTIV_KNOWLEDGE_PATH") or DEFAULT_SNAPSHOT),
            key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
            model=os.getenv("DEEPSEEK_MODEL", "deepseek-v4-pro"),
            effort=os.getenv("DEEPSEEK_REASONING_EFFORT", "high"),
        )


class NewMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    text: str = Field(default="", max_length=4000)
    attachment_ids: list[ObjectId] = Field(default_factory=list, max_length=3)
    confirm_action_id: ObjectId | None = None

    @model_validator(mode="after")
    def validate_content(self):
        if self.confirm_action_id is not None and (self.text or self.attachment_ids):
            raise ValueError("Подтверждение передаётся отдельным сообщением")
        if not (self.text or self.attachment_ids or self.confirm_action_id):
            raise ValueError("Добавьте текст, вложение или подтверждение действия")
        if len(set(self.attachment_ids)) != len(self.attachment_ids):
            raise ValueError("ID вложений должны быть уникальными")
        return self


class SessionResponse(BaseModel):
    session_id: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
    provider: Literal["mock", "deepseek"]
    data_mode: Literal["demo", "official"]


class ExtractedPartResponse(BaseModel):
    location: int
    text: str | None
    fields: dict[str, str | None] | None


class AttachmentResponse(BaseModel):
    id: str
    filename: str
    format: Literal["txt", "csv", "pdf"]
    location_kind: Literal["line", "page"]
    parts: list[ExtractedPartResponse]


class ActionResponse(BaseModel):
    id: str
    kind: Literal["create_handoff"]
    status: Literal["proposed", "executed"]
    ticket_id: str | None


class MessageResponse(BaseModel):
    text: str
    intent: Intent
    decision: Decision
    reason: Reason
    source_ids: list[str]
    action: ActionResponse | None
    attachments: list[AttachmentResponse]
    policy_version: str


class ArticleResponse(BaseModel):
    id: str
    intent: Intent
    title: str
    text: str


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


def error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def statuses(*codes: int) -> dict:
    return {code: {"model": ErrorResponse} for code in codes}


def create_app(
    settings: Settings | None = None, *, model_override: IntentModel | None = None,
    answer_override: AnswerModel | None = None,
    billing_override: Billing | None = None,
    subscriber_auth: Callable[[str], str | None] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    if settings.provider == "deepseek" and not settings.key:
        raise RuntimeError("Для MOTIV_PROVIDER=deepseek нужен DEEPSEEK_API_KEY")
    knowledge = GraphKnowledge(settings.knowledge_path)
    store = SqliteStore(settings.database)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with httpx.Client(timeout=httpx.Timeout(45.0, connect=5.0), follow_redirects=False) as client:
            model = model_override or (
                DemoModel() if settings.provider == "mock"
                else DeepSeek(client, settings.key, settings.model, settings.effort)
            )
            answer_model = answer_override or (model if isinstance(model, DeepSeek) else None)
            app.state.subscriber_support = build_support(client)
            app.state.agent = SupportAgent(store, model, knowledge, DemoDiagnostics(), answer_model)
            yield

    app = FastAPI(title="МОТИВ — демо API поддержки", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> HealthResponse:
        return HealthResponse(status="ok", provider=settings.provider,
                              data_mode="official" if os.getenv("MOTIV_BILLING_MODE") == "official" else "demo")

    build_support = install_subscriber_api(
        app, settings.database, billing=billing_override, authenticate=subscriber_auth,
    )
    if os.getenv("MOTIV_BILLING_MODE") == "official":
        return app

    @app.post("/v1/sessions", status_code=201)
    def create_session() -> SessionResponse:
        return SessionResponse(session_id=store.create_session())

    @app.get("/v1/sources/{source_id}", responses=statuses(404))
    def source(source_id: str) -> ArticleResponse:
        article = knowledge.get(source_id)
        if article is None:
            raise error(404, "source_not_found", "Статья не найдена")
        return ArticleResponse(**asdict(article))

    @app.post("/v1/sessions/{session_id}/messages", responses=statuses(403, 404, 409, 502))
    def message(
        request: Request, session_id: SessionId, payload: NewMessage, key: ReplayKey,
    ) -> MessageResponse:
        turn = TurnInput(payload.text, tuple(payload.attachment_ids), payload.confirm_action_id)
        try:
            reply = request.app.state.agent.handle(session_id, key, turn)
        except MissingSession as exc:
            raise error(404, "session_not_found", str(exc)) from exc
        except MissingAttachment as exc:
            raise error(404, "attachment_not_found", str(exc)) from exc
        except ActionDenied as exc:
            raise error(403, "action_denied", str(exc)) from exc
        except TurnConflict as exc:
            raise error(409, "turn_conflict", str(exc)) from exc
        except ProviderError as exc:
            raise error(502, "provider_error", str(exc)) from exc
        return MessageResponse(**asdict(reply))

    @app.post(
        "/v1/sessions/{session_id}/attachments", status_code=201,
        responses={
            **statuses(404, 413, 415),
            422: {"description": "Файл не читается или запрос не прошёл валидацию"},
        },
        openapi_extra={"requestBody": {
            "required": True,
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }},
    )
    async def upload(
        request: Request, session_id: SessionId,
        filename: Annotated[str, Query(min_length=1, max_length=160, pattern=r"^[^\\/\x00-\x1f]+$")],
    ) -> AttachmentResponse:
        if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/octet-stream":
            raise error(415, "unsupported_media_type", "Передайте файл как application/octet-stream")
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_UPLOAD:
                raise error(413, "file_too_large", "Размер файла превышает 1 МиБ")
            data.extend(chunk)
        try:
            attachment = await run_in_threadpool(parse_attachment, filename, bytes(data))
            await run_in_threadpool(store.add_attachment, session_id, attachment)
        except UnsupportedAttachment as exc:
            raise error(415, "unsupported_format", str(exc)) from exc
        except ExtractionError as exc:
            raise error(422, "extraction_failed", str(exc)) from exc
        except MissingSession as exc:
            raise error(404, "session_not_found", str(exc)) from exc
        return AttachmentResponse(**asdict(attachment))

    return app
