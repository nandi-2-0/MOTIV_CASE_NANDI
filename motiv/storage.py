"""SQLite. Сессии, извлечённые вложения, история и атомарная запись демозаявки."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4

from .application import (
    ActionResult, Attachment, Evidence, ExtractedPart, MissingAttachment, MissingSession,
    Reply, Snapshot, TurnConflict, TurnInput,
)
from .domain import Decision, Dialogue, Intent, PendingHandoff, Reason


def encode(value) -> str:
    return json.dumps(asdict(value), ensure_ascii=False, sort_keys=True)


def read_dialogue(raw: str) -> Dialogue:
    value = json.loads(raw)
    value["intent"] = Intent(value["intent"])
    if value["awaiting"] is not None:
        value["awaiting"] = Reason(value["awaiting"])
    if pending := value["pending"]:
        value["pending"] = PendingHandoff(pending["id"], Intent(pending["intent"]), Reason(pending["reason"]))
    return Dialogue(**value)


def read_attachment(value: dict) -> Attachment:
    return Attachment(**{**value, "parts": tuple(ExtractedPart(**part) for part in value["parts"])})


def read_reply(raw: str) -> Reply:
    value = json.loads(raw)
    return Reply(
        text=value["text"], intent=Intent(value["intent"]), decision=Decision(value["decision"]),
        reason=Reason(value["reason"]), source_ids=tuple(value["source_ids"]),
        action=ActionResult(**value["action"]) if value["action"] else None,
        attachments=tuple(read_attachment(item) for item in value["attachments"]),
        policy_version=value["policy_version"],
    )


class SqliteStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY, version INTEGER NOT NULL, dialogue TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attachments (
                    session_id TEXT NOT NULL REFERENCES sessions(id), id TEXT NOT NULL,
                    result TEXT NOT NULL, PRIMARY KEY (session_id, id)
                );
                CREATE TABLE IF NOT EXISTS turns (
                    session_id TEXT NOT NULL REFERENCES sessions(id), key TEXT NOT NULL,
                    version INTEGER NOT NULL, request TEXT NOT NULL, response TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    PRIMARY KEY (session_id, key), UNIQUE (session_id, version)
                );
                CREATE TABLE IF NOT EXISTS handoff_tickets (
                    id TEXT PRIMARY KEY, action_id TEXT NOT NULL UNIQUE,
                    session_id TEXT NOT NULL REFERENCES sessions(id), reason TEXT NOT NULL
                );
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def create_session(self) -> str:
        session_id = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO sessions VALUES (?, 0, ?)", (session_id, encode(Dialogue())))
        return session_id

    def load(self, session_id: str) -> Snapshot:
        with self.connect() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT version, dialogue FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                raise MissingSession("Сессия не найдена")
            history = db.execute(
                "SELECT request, response FROM turns WHERE session_id = ? ORDER BY version DESC LIMIT 6",
                (session_id,),
            ).fetchall()
        messages = tuple((json.loads(req)["text"], json.loads(res)["text"]) for req, res in reversed(history))
        return Snapshot(row[0], read_dialogue(row[1]), messages)

    def add_attachment(self, session_id: str, attachment: Attachment) -> None:
        with self.connect() as db:
            if db.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is None:
                raise MissingSession("Сессия не найдена")
            db.execute("INSERT INTO attachments VALUES (?, ?, ?)", (session_id, attachment.id, encode(attachment)))

    def attachments(self, session_id: str, ids: tuple[str, ...]) -> tuple[Attachment, ...]:
        result = []
        with self.connect() as db:
            for attachment_id in ids:
                row = db.execute(
                    "SELECT result FROM attachments WHERE session_id = ? AND id = ?",
                    (session_id, attachment_id),
                ).fetchone()
                if row is None:
                    raise MissingAttachment("Вложение не найдено в этой сессии")
                result.append(read_attachment(json.loads(row[0])))
        return tuple(result)

    @staticmethod
    def cached(db, session_id: str, key: str, request: TurnInput) -> Reply | None:
        row = db.execute(
            "SELECT request, response FROM turns WHERE session_id = ? AND key = ?", (session_id, key),
        ).fetchone()
        if row is None:
            return None
        if row[0] != encode(request):
            raise TurnConflict("Ключ идемпотентности уже использован для другого запроса")
        return read_reply(row[1])

    def replay(self, session_id: str, key: str, request: TurnInput) -> Reply | None:
        with self.connect() as db:
            return self.cached(db, session_id, key, request)

    def commit(
        self, session_id: str, version: int, key: str, request: TurnInput,
        dialogue: Dialogue, reply: Reply, evidence: Evidence,
    ) -> Reply:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (replay := self.cached(db, session_id, key, request)) is not None:
                return replay
            row = db.execute("SELECT version, dialogue FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if row is None:
                raise MissingSession("Сессия не найдена")
            if row[0] != version:
                raise TurnConflict("Сессия изменилась во время обработки. Повторите запрос.")
            if reply.action is not None and reply.action.status == "executed":
                previous = read_dialogue(row[1]).pending
                if previous is None or reply.action.ticket_id is None:
                    raise RuntimeError("Для заявки требуется подтверждённое действие")
                db.execute(
                    "INSERT INTO handoff_tickets VALUES (?, ?, ?, ?)",
                    (reply.action.ticket_id, reply.action.id, session_id, previous.reason),
                )
            db.execute(
                "INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, key, version + 1, encode(request), encode(reply), encode(evidence)),
            )
            db.execute(
                "UPDATE sessions SET version = ?, dialogue = ? WHERE id = ?",
                (version + 1, encode(dialogue), session_id),
            )
        return reply
