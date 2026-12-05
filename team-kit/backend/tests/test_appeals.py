"""История обращений: запись из /chat и чтение /appeals (нужен PostgreSQL)."""

import asyncio
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import blake2b
from threading import Event
from unittest.mock import patch

import httpx
from sqlalchemy import text

from backend.appeals import AppealStore, normalize_database_url
from backend.main import create_app
from backend.orm import Base
from evaluate import decode_events, login

DSN = (os.getenv("MOTIV_DATABASE_URL") or "").strip()


@unittest.skipUnless(DSN, "Задайте MOTIV_DATABASE_URL=postgresql://motiv:motiv@127.0.0.1:5432/motiv")
class AppealsStoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        os.environ["MOTIV_DATABASE_URL"] = DSN
        store = AppealStore(DSN)
        self.addCleanup(store.engine.dispose)
        Base.metadata.create_all(store.engine)
        with store.session() as db:
            db.execute(text("TRUNCATE TABLE appeals"))
            db.commit()
        self.app = create_app(demo=True)
        self.assertIsNotNone(getattr(self.app.state, "appeals", None))
        self.addCleanup(self.app.state.appeals.engine.dispose)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://demo",
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_chat_creates_appeal_visible_in_list_and_detail(self):
        headers = await login(self.client, "9000000001")
        empty = await self.client.get("/appeals", headers=headers)
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["results"], [])

        chat = await self.client.post(
            "/chat", headers=headers,
            json={"message": "Какой у меня баланс?", "history": []},
        )
        self.assertEqual(chat.status_code, 200)
        events = decode_events(chat)
        self.assertTrue(any(e["type"] == "card" for e in events), events)

        listed = await self.client.get("/appeals", headers=headers)
        self.assertEqual(listed.status_code, 200)
        results = listed.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertIn("баланс", results[0]["title"].casefold())
        self.assertEqual(results[0]["status"], "open")

        closed = await self.client.post("/appeals/close", headers=headers)
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()["closed"]["status"], "answered")

        detail = await self.client.get(f"/appeals/{results[0]['id']}", headers=headers)
        self.assertEqual(detail.status_code, 200)
        body = detail.json()
        self.assertEqual(body["status"], "answered")
        roles = [m["role"] for m in body["messages"]]
        self.assertEqual(roles[0], "user")
        self.assertIn("assistant", roles)
        self.assertTrue(any("Баланс" in m["text"] for m in body["messages"] if m["role"] == "assistant"))

    async def test_close_starts_new_appeal(self):
        headers = await login(self.client, "9000000001")
        await self.client.post(
            "/chat", headers=headers,
            json={"message": "Какой у меня баланс?", "history": []},
        )
        await self.client.post("/appeals/close", headers=headers)
        await self.client.post(
            "/chat", headers=headers,
            json={"message": "Сколько у меня осталось ГБ?", "history": []},
        )
        listed = await self.client.get("/appeals", headers=headers)
        results = listed.json()["results"]
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0]["status"], "open")
        self.assertEqual(results[1]["status"], "answered")

    async def test_close_clears_dialogue_only_after_history_is_saved(self):
        headers = await login(self.client, "9000000001")
        session = self.app.state.stand.session(headers["Authorization"])
        store = self.app.state.appeals
        profile = (await self.client.get("/profile", headers=headers)).json()
        first_question = "Сколько стоит услуга?"
        short_reply = "Роуминг"
        saving = Event()
        release = Event()
        record = store.record_turn

        def delayed_record(**kwargs):
            saving.set()
            if not release.wait(5):
                raise TimeoutError("Тест не разблокировал запись хода")
            return record(**kwargs)

        with patch.object(store, "record_turn", side_effect=delayed_record):
            turn = asyncio.create_task(self.client.post("/chat", headers=headers, json={"message": first_question}))
            try:
                self.assertTrue(await asyncio.to_thread(saving.wait, 5))
                rejected = await self.client.post("/appeals/close", headers=headers)
                self.assertEqual(rejected.status_code, 409)
                self.assertEqual(session.pending_request, first_question)
            finally:
                release.set()
                first = await turn
        self.assertEqual(first.status_code, 200)
        self.assertEqual(session.unresolved_turns, 1)

        with patch.object(store, "close_open", side_effect=RuntimeError("history unavailable")):
            failed = await self.client.post("/appeals/close", headers=headers)
        self.assertEqual(failed.status_code, 503)
        self.assertEqual(session.pending_request, first_question)
        self.assertEqual(session.unresolved_turns, 1)
        old = store.list_for(session.number)[0]
        self.assertEqual(old["status"], "open")

        closed = await self.client.post("/appeals/close", headers=headers)
        self.assertEqual(closed.status_code, 200)
        self.assertEqual(closed.json()["closed"]["id"], old["id"])
        self.assertEqual((session.previous, session.previous_kb, session.pending_request, session.unresolved_turns),
                         ((), "", "", 0))
        self.assertEqual((await self.client.get("/profile", headers=headers)).json(), profile)
        repeated = await self.client.post("/appeals/close", headers=headers)
        self.assertEqual(repeated.json(), {"closed": None})

        new_chat = await self.client.post("/chat", headers=headers, json={"message": short_reply})
        listed = store.list_for(session.number)
        self.assertEqual({item["status"] for item in listed}, {"answered", "open"})
        new = next(item for item in listed if item["status"] == "open")
        for appeal_id, question in ((old["id"], first_question), (new["id"], short_reply)):
            history = store.get_for(session.number, appeal_id)["messages"]
            self.assertEqual([m["text"] for m in history if m["role"] == "user"], [question])

        fresh_headers = await login(self.client, "9000000001")
        fresh_chat = await self.client.post("/chat", headers=fresh_headers, json={"message": short_reply})
        self.assertEqual(decode_events(new_chat), decode_events(fresh_chat))

    async def test_resume_reopens_same_appeal(self):
        headers = await login(self.client, "9000000001")
        await self.client.post(
            "/chat", headers=headers,
            json={"message": "Какой у меня баланс?", "history": []},
        )
        listed = await self.client.get("/appeals", headers=headers)
        appeal_id = listed.json()["results"][0]["id"]
        await self.client.post("/appeals/close", headers=headers)

        resume = await self.client.post(f"/appeals/{appeal_id}/resume", headers=headers)
        self.assertEqual(resume.status_code, 200)
        events = decode_events(resume)
        self.assertTrue(any(e["type"] == "message" for e in events), events)
        self.assertFalse(any("followups" in event for event in events))

        detail = await self.client.get(f"/appeals/{appeal_id}", headers=headers)
        self.assertEqual(detail.json()["status"], "open")

        fresh = await self.client.post(
            "/chat", headers=headers,
            json={"message": "А тариф какой?", "history": []},
        )
        self.assertIn("followups", decode_events(fresh)[-1])
        again = await self.client.get("/appeals", headers=headers)
        self.assertEqual(len(again.json()["results"]), 1)
        self.assertEqual(again.json()["results"][0]["id"], appeal_id)

    async def test_appeals_isolated_per_subscriber(self):
        first = await login(self.client, "9000000001")
        second = await login(self.client, "9000000002")
        await self.client.post(
            "/chat", headers=first,
            json={"message": "Какой у меня баланс?", "history": []},
        )
        other = await self.client.get("/appeals", headers=second)
        self.assertEqual(other.json()["results"], [])
        own = await self.client.get("/appeals", headers=first)
        self.assertEqual(len(own.json()["results"]), 1)

    async def test_unknown_appeal_is_404(self):
        headers = await login(self.client, "9000000001")
        response = await self.client.get("/appeals/missing-id", headers=headers)
        self.assertEqual(response.status_code, 404)

    async def test_blocked_secrets_are_absent_from_existing_appeal_and_postgresql(self):
        headers = await login(self.client, "9000000001")
        await self.client.post("/chat", headers=headers, json={"message": "Какой у меня баланс?"})
        before = (await self.client.get("/appeals", headers=headers)).json()["results"]
        for secret in ("S" * 43, headers["Authorization"].removeprefix("Bearer ")):
            await self.client.post("/chat", headers=headers, json={"message": "Мой токен " + secret})
        after = (await self.client.get("/appeals", headers=headers)).json()["results"]
        self.assertEqual(after, before)
        detail = (await self.client.get("/appeals/" + before[0]["id"], headers=headers)).text
        with self.app.state.appeals.session() as db:
            stored = str(db.execute(text("SELECT title, messages, model_calls FROM appeals")).all())
        for secret in ("S" * 43, headers["Authorization"].removeprefix("Bearer ")):
            self.assertNotIn(secret, detail)
            self.assertNotIn(secret, stored)

    async def test_passwords_and_split_tokens_are_absent_from_postgresql(self):
        headers = await login(self.client, "9000000004")
        token = headers["Authorization"].removeprefix("Bearer ")
        split = "\u200b".join(token[i:i + 8] for i in range(0, len(token), 8))
        for secret in ("Мой пароль AuditMarkerAlpha", "Мой паро\u200bль AuditMarkerAlpha", "Мой токен " + split):
            response = await self.client.post("/chat", headers=headers, json={"message": secret})
            self.assertEqual(response.status_code, 200)
        self.assertEqual((await self.client.get("/appeals", headers=headers)).json()["results"], [])
        with self.app.state.appeals.session() as db:
            self.assertEqual(db.execute(text("SELECT title, messages FROM appeals")).all(), [])

    async def test_parallel_writers_across_store_instances_do_not_lose_turns(self):
        stores = [AppealStore(DSN), AppealStore(DSN)]
        for store in stores:
            self.addCleanup(store.engine.dispose)

        def write(index):
            return stores[index % 2].record_turn(msisdn="9000000004", user_text=f"Вопрос про тариф {index}", events=[])

        def concurrent_writes():
            with ThreadPoolExecutor(max_workers=8) as pool:
                return list(pool.map(write, range(16)))

        turns = await asyncio.to_thread(concurrent_writes)
        self.assertEqual(len({turn.id for turn in turns}), 1)
        detail = stores[0].get_for("9000000004", turns[0].id)
        self.assertEqual(len(detail["messages"]), 16)

    async def test_waiting_writer_does_not_serialize_other_subscribers(self):
        store = self.app.state.appeals
        first = "9000000001"
        key = int.from_bytes(blake2b(("appeals:" + first).encode(), digest_size=8).digest(), signed=True)
        with store.session() as blocker:
            blocker.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
            pending = asyncio.create_task(asyncio.to_thread(store.record_turn, msisdn=first,
                                                           user_text="Какой баланс?", events=[]))
            try:
                await asyncio.sleep(0.05)
                self.assertFalse(pending.done())
                other = await asyncio.wait_for(asyncio.to_thread(
                    store.record_turn, msisdn="9000000002", user_text="Какой тариф?", events=[]), 1)
                self.assertIsNotNone(other)
                self.assertEqual(await asyncio.wait_for(asyncio.to_thread(store.list_for, first), 1), [])
            finally:
                blocker.rollback()
                self.assertIsNotNone(await pending)


class NormalizeUrlTests(unittest.TestCase):
    def test_postgres_url_normalized(self):
        self.assertTrue(
            normalize_database_url("postgresql://motiv:motiv@db:5432/motiv").startswith("postgresql+psycopg://")
        )


if __name__ == "__main__":
    unittest.main()
