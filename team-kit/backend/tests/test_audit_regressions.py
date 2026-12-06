"""Регрессии повторного аудита: приватность, API-лимиты, диагностика и история."""

import asyncio
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select

from backend.appeals import AppealStore, install_appeals
from backend.deepseek import DeepSeekTrial
from backend.demo import local_date
from backend.fixtures import fixture_profiles
from backend.main import create_app, private_for_model
from backend.official import OfficialStand
from backend.orm import AppealRow, Base
from backend.security import RequestLimits, contains_secret, security_text
from evaluate import login


class PrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.provider_calls = []

        def upstream(request):
            self.provider_calls.append(json.loads(request.content))
            return httpx.Response(200, json={
                "usage": {"prompt_tokens": 70, "completion_tokens": 20},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "intents": ["balance"], "yesterday": False, "services": [],
                    "kb_query": "", "needs_review": False,
                })}}],
            })

        self.trial = DeepSeekTrial("synthetic-audit-key", transport=httpx.MockTransport(upstream))
        with patch.dict(os.environ, {"MOTIV_DATABASE_URL": "", "MOTIV_DIAGNOSTICS_TOKEN": "audit-monitor"}):
            self.app = create_app(demo=True, trial=self.trial)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        engine = create_engine("sqlite:///" + str(Path(self.directory.name) / "history.sqlite3"),
                               connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.store = AppealStore(engine=engine)
        self.addCleanup(engine.dispose)
        install_appeals(self.app, store=self.store)
        self.client = httpx.AsyncClient(base_url="http://audit", transport=httpx.ASGITransport(app=self.app))
        self.addAsyncCleanup(self.client.aclose)
        self.headers = await login(self.client, "9000000004")

    async def chat(self, text):
        response = await self.client.post("/chat", headers=self.headers, json={"message": text})
        self.assertEqual(response.status_code, 200)
        return response

    async def test_obfuscated_passwords_never_reach_model_or_history(self):
        for separator in ("", "\u200b", "\u200d", "\u2060", "\ufeff"):
            text = f"Мой паро{separator}ль AuditMarkerAlpha. Сколько у меня кэша?"
            with self.subTest(separator=repr(separator)):
                self.assertTrue(private_for_model(text))
                await self.chat(text)
        await self.chat("Мой ｐａｓｓｗｏｒｄ AuditMarkerAlpha. Сколько у меня кэша?")
        self.assertEqual(self.provider_calls, [])
        self.assertEqual(self.store.list_for("9000000004"), [])
        with self.store.session() as db:
            self.assertEqual(db.scalars(select(AppealRow)).all(), [])

    async def test_split_active_token_is_blocked_and_does_not_modify_history(self):
        await self.chat("Какой у меня баланс?")
        before = self.store.list_for("9000000004")
        token = self.headers["Authorization"].removeprefix("Bearer ")
        for separator in ("\u200b", "\u200d", "\u2060", "\ufeff"):
            split = separator.join(token[i:i + 8] for i in range(0, len(token), 8))
            await self.chat("Мой токен " + split)
            self.assertEqual(self.app.state.metrics[-1]["decision"], "blocked")
        self.assertEqual(self.store.list_for("9000000004"), before)
        with self.store.session() as db:
            for row in db.scalars(select(AppealRow)).all():
                self.assertNotIn(token, security_text(row.messages + row.title))
        self.assertEqual((await self.client.get("/profile", headers=self.headers)).status_code, 200)

    async def test_store_rejects_secrets_without_relying_on_chat_decision(self):
        store = AppealStore(engine=Mock())
        for value in ("Пароль AuditMarkerAlpha", "паро\u200bль AuditMarkerAlpha", "S" * 43,
                      "S" * 20 + "\u200b" + "S" * 23, "Код из SMS ١٢٣٤", "Мой PIN 1234"):
            self.assertTrue(contains_secret(value))
            with patch.object(store, "session") as session:
                self.assertIsNone(store.record_turn(msisdn="9000000004", user_text=value,
                                                    events=[], trace={"decision": "clarify"}))
                self.assertIsNone(store.record_turn(msisdn="9000000004", user_text="Баланс?",
                                                    events=[{"type": "message", "text": value}]))
                session.assert_not_called()

    async def test_normal_chat_and_billing_amounts_still_use_history(self):
        self.assertFalse(contains_secret("Списали 200 рублей. Почему?"))
        await self.chat("Какой у меня баланс?")
        self.assertEqual(len(self.store.list_for("9000000004")), 1)
        await self.chat("Сколько у меня кэша?")
        self.assertEqual(len(self.provider_calls), 1)

    async def test_health_never_exposes_model_or_last_chat(self):
        for after_chat in (False, True):
            if after_chat:
                await self.chat("Сколько у меня кэша?")
            with patch.dict(os.environ, {"MOTIV_BUILD_SHA": "a" * 40}):
                response = await self.client.get("/health")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"ok": True, "demo": True, "appeals": True, "build_sha": "a" * 40})
            self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_diagnostics_require_separate_operator_token(self):
        await self.chat("Сколько у меня кэша?")
        for headers in ({}, self.headers, {"Authorization": "Bearer wrong"}):
            response = await self.client.get("/internal/status", headers=headers)
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("deepseek", response.text)
        response = await self.client.get("/internal/status", headers={"Authorization": "Bearer audit-monitor"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["last_chat"]["intents"], ["balance"])
        self.assertEqual(response.json()["deepseek_trial"]["attempted"], 1)
        self.assertEqual(response.headers["cache-control"], "no-store")
        with patch.dict(os.environ, {"MOTIV_DATABASE_URL": "", "MOTIV_DIAGNOSTICS_TOKEN": ""}):
            app = create_app(demo=True)
        async with httpx.AsyncClient(base_url="http://audit", transport=httpx.ASGITransport(app=app)) as client:
            self.assertEqual((await client.get("/internal/status")).status_code, 404)


class OfficialReadLimitsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.profiles = fixture_profiles(local_date())
        self.reads = 0
        self.active = self.peak = 0
        self.wait = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.fail = False

        async def upstream(request):
            if request.url.path == "/oauth/token":
                from urllib.parse import parse_qs
                number = parse_qs(request.content.decode())["username"][0]
                return httpx.Response(200, json={"access_token": "upstream-" + number, "expires_in": 3600})
            self.reads += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.entered.set()
            try:
                if self.wait:
                    await self.release.wait()
                if self.fail:
                    return httpx.Response(503)
                number = request.headers["authorization"].removeprefix("Bearer upstream-")
                return httpx.Response(200, json=self.profiles[number] if request.url.path == "/profile" else {"results": []})
            finally:
                self.active -= 1

        self.stand = OfficialStand("audit-team", "synthetic-team-secret", transport=httpx.MockTransport(upstream))
        with patch.dict(os.environ, {"MOTIV_DATABASE_URL": ""}):
            self.app = create_app(official=self.stand)
        self.client = httpx.AsyncClient(base_url="http://audit", transport=httpx.ASGITransport(app=self.app))
        self.addAsyncCleanup(self.client.aclose)
        self.headers = await login(self.client, "9000000004")
        self.reads = self.peak = 0
        self.entered.clear()

    async def test_profile_and_kb_share_subscriber_rate_across_sessions(self):
        second = await login(self.client, "9000000004")
        before = self.reads
        for i in range(120):
            response = await self.client.get("/profile" if i % 2 else "/kb/search?q=роуминг",
                                             headers=self.headers if i % 2 else second)
            self.assertEqual(response.status_code, 200)
        self.assertEqual((await self.client.get("/profile", headers=second)).status_code, 429)
        self.assertEqual(self.reads - before, 120)
        other = await login(self.client, "9000000008")
        self.assertEqual((await self.client.get("/profile", headers=other)).status_code, 200)

    async def test_parallel_reads_are_rejected_before_upstream_and_slots_recover(self):
        self.wait = True
        pending = [asyncio.create_task(self.client.get("/profile" if i % 2 else "/kb/search?q=роуминг",
                                                      headers=self.headers)) for i in range(80)]
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            # Даём всем задачам дойти до слота, не ожидая заблокированный upstream.
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            self.release.set()
            responses = await asyncio.gather(*pending)
        self.assertEqual(sum(r.status_code == 200 for r in responses), 2)
        self.assertEqual(sum(r.status_code == 429 for r in responses), 78)
        self.assertEqual(self.peak, 2)
        self.assertEqual(self.app.state.limits.active_requests, {})
        self.fail = True
        self.assertEqual((await self.client.get("/profile", headers=self.headers)).status_code, 502)
        self.assertEqual(self.app.state.limits.active_requests, {})
        self.fail = False
        self.assertEqual((await self.client.get("/profile", headers=self.headers)).status_code, 200)

    async def test_team_concurrency_limit_and_cancelled_slots(self):
        accounts = [await login(self.client, f"9{i:09d}") for i in range(1, 11)]
        self.wait = True
        self.peak = 0
        self.entered.clear()
        pending = [asyncio.create_task(self.client.get("/profile", headers=h)) for h in accounts]
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            for _ in range(5):
                await asyncio.sleep(0)
            self.assertEqual(self.active, 8)
            for task in pending:
                task.cancel()
        finally:
            self.release.set()
            await asyncio.gather(*pending, return_exceptions=True)
        self.assertEqual(self.peak, 8)
        self.assertEqual(self.app.state.limits.active_requests, {})

    async def test_team_rate_limit_applies_across_subscribers(self):
        self.app.state.limits.check("official_read_total", 600, 60)
        deadline = self.app.state.limits.windows[("official_read_total", None)][1]
        self.app.state.limits.windows[("official_read_total", None)] = (600, deadline)
        before = self.reads
        self.assertEqual((await self.client.get("/profile", headers=self.headers)).status_code, 429)
        self.assertEqual(self.reads, before)

    async def test_logout_during_read_prevents_disclosure(self):
        self.wait = True
        pending = asyncio.create_task(self.client.get("/profile", headers=self.headers))
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            await self.client.post("/session/logout", headers=self.headers)
        finally:
            self.release.set()
            response = await pending
        self.assertEqual(response.status_code, 401)

    async def test_obfuscated_credentials_cannot_be_sent_to_kb(self):
        session = self.stand.session(self.headers["Authorization"])
        for text in ("Мой паро\u200bль AuditMarkerAlpha", "synthetic-\u200bteam-secret",
                     session.stand_access_token[:5] + "\u200b" + session.stand_access_token[5:]):
            before = self.reads
            response = await self.client.get("/kb/search", params={"q": text}, headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.reads, before)

    async def test_global_login_limit_precedes_creation_of_untrusted_ip_keys(self):
        limits = self.app.state.limits
        limits.check("official_login_total", 120, 60)
        deadline = limits.windows[("official_login_total", None)][1]
        limits.windows[("official_login_total", None)] = 120, deadline
        before = dict(limits.windows)
        async with httpx.AsyncClient(base_url="http://audit", transport=httpx.ASGITransport(
            app=self.app, client=("192.0.2.123", 12345),
        )) as client:
            response = await client.post("/oauth/token", data={
                "grant_type": "password", "username": "9000000004", "password": "wrong",
            })
        self.assertEqual(response.status_code, 429)
        self.assertEqual(limits.windows, before)


class LimiterCapacityTests(unittest.TestCase):
    def test_foreign_keys_cannot_block_new_subject_or_reset_existing_limit(self):
        now = [0]
        limits = RequestLimits(clock=lambda: now[0])
        limits.check("chat", 1, 60, "exhausted")
        for i in range(2000):
            limits.check("official_login_subscriber", 10, 300, str(i))
        limits.check("chat", 1, 60, "new-legit-subscriber")
        with self.assertRaises(HTTPException) as limited:
            limits.check("chat", 1, 60, "exhausted")
        self.assertEqual(limited.exception.status_code, 429)
        now[0] = 301
        limits.check("chat", 1, 60, "new-legit-subscriber")
        self.assertEqual(len(limits.windows), 1)

    def test_cleanup_preserves_live_penalties_and_expired_windows_reset(self):
        now = [0]
        limits = RequestLimits(clock=lambda: now[0])
        limits.check("login", 1, 300, "exhausted")
        limits.check("short", 1, 30, "finished")
        now[0] = 60
        limits.check("chat", 1, 60, "another-subscriber")
        self.assertNotIn(("short", "finished"), limits.windows)
        self.assertEqual(limits.windows[("login", "exhausted")], (1, 300))
        with self.assertRaises(HTTPException) as limited:
            limits.check("login", 1, 300, "exhausted")
        self.assertEqual(limited.exception.status_code, 429)
        now[0] = 300
        limits.check("login", 1, 300, "exhausted")
        self.assertEqual(limits.windows, {("login", "exhausted"): (1, 600)})

    def test_request_slots_release_after_exception(self):
        limits = RequestLimits()
        with self.assertRaises(RuntimeError):
            with limits.request_slot("official_read", "subscriber"):
                raise RuntimeError("simulated upstream failure")
        self.assertEqual(limits.active_requests, {})


class HistoryConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        engine = create_engine("sqlite:///" + str(Path(self.directory.name) / "history.sqlite3"),
                               connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.store = AppealStore(engine=engine)
        self.addCleanup(engine.dispose)

    async def test_delayed_read_does_not_block_another_subscribers_read_or_write(self):
        entered, release = threading.Event(), threading.Event()
        once = [True]

        def delayed(conn, cursor, statement, parameters, context, executemany):
            if once[0] and statement.lstrip().upper().startswith("SELECT"):
                once[0] = False
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test database wait timed out")

        event.listen(self.store.engine, "before_cursor_execute", delayed)
        pending = asyncio.create_task(asyncio.to_thread(self.store.list_for, "9000000001"))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            listed = await asyncio.wait_for(asyncio.to_thread(self.store.list_for, "9000000002"), 1)
            self.assertEqual(listed, [])
            appeal = await asyncio.wait_for(asyncio.to_thread(
                self.store.record_turn, msisdn="9000000002", user_text="Какой баланс?", events=[]), 1)
            self.assertIsNotNone(appeal)
        finally:
            release.set()
            await pending

    async def test_concurrent_writes_same_subscriber_preserve_all_turns_and_release_locks(self):
        def write(i):
            return self.store.record_turn(msisdn="9000000001", user_text=f"Вопрос по тарифу {i}", events=[])

        def parallel():
            with ThreadPoolExecutor(max_workers=8) as pool:
                return list(pool.map(write, range(16)))

        turns = await asyncio.to_thread(parallel)
        self.assertEqual(len({turn.id for turn in turns}), 1)
        detail = self.store.get_for("9000000001", turns[0].id)
        self.assertEqual(len(detail["messages"]), 16)
        self.assertEqual(self.store._writers, {})

    async def test_writer_lock_releases_after_database_failure(self):
        with patch.object(self.store, "session", side_effect=RuntimeError("simulated failure")):
            with self.assertRaises(RuntimeError):
                self.store.record_turn(msisdn="9000000001", user_text="Баланс?", events=[])
        self.assertEqual(self.store._writers, {})
