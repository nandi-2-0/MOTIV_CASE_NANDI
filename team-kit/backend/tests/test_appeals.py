"""История обращений: запись из /chat и чтение /appeals (нужен PostgreSQL)."""

import os
import unittest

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
        Base.metadata.create_all(store.engine)
        with store.session() as db:
            db.execute(text("TRUNCATE TABLE appeals"))
            db.commit()
        self.app = create_app(demo=True)
        self.assertIsNotNone(getattr(self.app.state, "appeals", None))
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

        detail = await self.client.get(f"/appeals/{appeal_id}", headers=headers)
        self.assertEqual(detail.json()["status"], "open")

        await self.client.post(
            "/chat", headers=headers,
            json={"message": "А тариф какой?", "history": []},
        )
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


class NormalizeUrlTests(unittest.TestCase):
    def test_postgres_url_normalized(self):
        self.assertTrue(
            normalize_database_url("postgresql://motiv:motiv@db:5432/motiv").startswith("postgresql+psycopg://")
        )


if __name__ == "__main__":
    unittest.main()
