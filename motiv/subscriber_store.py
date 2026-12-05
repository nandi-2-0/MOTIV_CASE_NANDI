"""Привязка сессий к абонентам и журнал переходов операций."""

import hashlib
import json
import sqlite3
import time
from uuid import uuid4

from .storage import SqliteStore


class SubscriberStore(SqliteStore):
    def __init__(self, path):
        super().__init__(path)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS subscriber_sessions (
                    id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, subscriber TEXT NOT NULL,
                    expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS subscriber_context (
                    session_id TEXT PRIMARY KEY REFERENCES subscriber_sessions(id),
                    topic TEXT NOT NULL, reason INTEGER
                );
                CREATE TABLE IF NOT EXISTS subscriber_operations (
                    id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES subscriber_sessions(id),
                    payload TEXT NOT NULL, state TEXT NOT NULL, challenge TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0, expires REAL NOT NULL, reference TEXT
                );
            """)

    def bind(self, subscriber: str, token: str) -> str:
        session_id = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO subscriber_sessions VALUES (?, ?, ?, ?)",
                       (session_id, self.digest(token), subscriber, time.time() + 8 * 3600))
        return session_id

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def subscriber(self, session_id, token):
        with self.connect() as db:
            row = db.execute(
                "SELECT subscriber FROM subscriber_sessions WHERE id=? AND token_hash=? AND expires>?",
                (session_id, self.digest(token), time.time()),
            ).fetchone()
        return row[0] if row else None

    def context(self, session_id):
        with self.connect() as db:
            return db.execute(
                "SELECT topic, reason FROM subscriber_context WHERE session_id=?", (session_id,),
            ).fetchone() or (None, None)

    def remember(self, session_id, topic, reason):
        with self.connect() as db:
            db.execute("""
                INSERT INTO subscriber_context VALUES (?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET topic=excluded.topic, reason=excluded.reason
            """, (session_id, topic, reason))

    def propose(self, session_id, payload):
        action_id = uuid4().hex
        with self.connect() as db:
            db.execute("""
                INSERT INTO subscriber_operations(id, session_id, payload, state, expires)
                VALUES (?, ?, ?, 'proposed', ?)
            """, (action_id, session_id, json.dumps(payload, ensure_ascii=False), time.time() + 600))
        return {"id": action_id, "state": "proposed", **payload}

    def claim(self, session_id, action_id, step):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM subscriber_operations WHERE id=? AND session_id=?", (action_id, session_id),
            ).fetchone()
            if row is None:
                return None, False
            item = dict(row)
            item["payload"] = json.loads(item["payload"])
            state = item["state"]
            if state in {"proposed", "sms_sent"} and item["expires"] < time.time():
                state = "expired"
                db.execute("UPDATE subscriber_operations SET state=? WHERE id=?", (state, action_id))
            transitions = {
                ("start", "proposed"): "starting",
                ("code", "sms_sent"): "executing",
                ("cancel", "proposed"): "cancelled",
                ("cancel", "sms_sent"): "cancelled",
            }
            next_state = transitions.get((step, state))
            item["state"] = next_state or state
            if next_state:
                db.execute("UPDATE subscriber_operations SET state=? WHERE id=?", (next_state, action_id))
            return item, bool(next_state)

    def finish(self, action_id, claimed, state, *, challenge=None, reference=None, invalid=False):
        with self.connect() as db:
            db.execute("""
                UPDATE subscriber_operations
                SET state=?, challenge=?, reference=?, attempts=attempts+?
                WHERE id=? AND state=?
            """, (state, challenge, reference, int(invalid), action_id, claimed))
