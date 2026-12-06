import asyncio
import unittest
from time import monotonic

import httpx

from backend.agent_core.contracts import Entity
from backend.billing import parse_profile
from backend.demo import local_date
from backend.fixtures import fixture_profiles
from backend.main import create_app
from backend.official import OfficialConfirmation, OfficialSession, OfficialStand
from evaluate import decode_events


class OfficialActionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_service_check_cannot_restore_confirmation(self):
        requests = []
        check_started, release_check = asyncio.Event(), asyncio.Event()
        profile = fixture_profiles(local_date())["9000000004"]

        async def upstream(request):
            requests.append(request.url.path)
            if request.url.path == "/profile":
                return httpx.Response(200, json=profile)
            if request.url.path == "/services/check":
                check_started.set()
                await release_check.wait()
                return httpx.Response(200, json={"query_id": "pending", "code_expired_time": 300})
            raise AssertionError(request.url.path)

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        session = OfficialSession("9000000004", monotonic() + 300, stand_access_token="upstream-first")
        stand.tokens["first"] = session
        service = parse_profile(profile).services[1740]
        proposal_id = stand.proposal(session, service, "activate")
        session.previous = ("activate",)
        app = create_app(official=stand)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            headers = {"Authorization": "Bearer first"}
            check = asyncio.create_task(client.post("/services/check", headers=headers, json={
                "service_id": service.id, "action": "activate", "proposal_id": proposal_id,
            }))
            try:
                await asyncio.wait_for(check_started.wait(), 2)
                response = await client.post("/chat", headers=headers, json={"message": "Я передумал"})
                self.assertIn("Предложение отменено", decode_events(response)[1]["text"])
            finally:
                release_check.set()
                checked = await check
            self.assertEqual(checked.status_code, 403)
            self.assertFalse(session.queries)
            response = await client.post("/services/confirm", headers=headers, json={
                "query_id": "pending", "verify_code": "123456",
            })
            self.assertEqual(response.status_code, 404)
        self.assertEqual(requests, ["/profile", "/services/check"])

    async def test_reset_discards_clean_dialogue_and_pending_actions_for_subscriber(self):
        def upstream(request):
            self.assertEqual((request.method, request.url.path), ("POST", "/reset"))
            return httpx.Response(200, json={"ok": True})

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        for token, number in (("current", "9000000004"), ("same", "9000000004"), ("other", "9000000008")):
            session = OfficialSession(number, monotonic() + 300, stand_access_token=f"upstream-{token}")
            session.dialogue.turns.append({"user": "Данные прежнего разговора"})
            session.dialogue.references["s1"] = Entity("s", 1740, "Пакет интернета")
            session.queries["pending"] = (1740, "activate", monotonic() + 300)
            stand.tokens[token] = session
        app = create_app(official=stand)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            response = await client.post("/reset", headers={"Authorization": "Bearer current"})
            self.assertEqual(response.status_code, 200)
        for token in ("current", "same"):
            updated = stand.tokens[token]
            self.assertFalse(updated.dialogue.turns)
            self.assertFalse(updated.dialogue.references)
            self.assertFalse(updated.queries)
            self.assertEqual(updated.revision, 1)
        self.assertTrue(stand.tokens["other"].dialogue.turns)
        self.assertTrue(stand.tokens["other"].queries)
        self.assertEqual(stand.tokens["other"].revision, 0)

    async def test_confirmation_is_bound_to_the_session_that_requested_it(self):
        requests = []
        profile = fixture_profiles(local_date())["9000000004"]

        def upstream(request):
            requests.append(request.url.path)
            if request.url.path == "/profile":
                return httpx.Response(200, json=profile)
            if request.url.path == "/services/check":
                return httpx.Response(200, json={"query_id": "test-query", "code_expired_time": 300})
            if request.url.path == "/services/confirm":
                return httpx.Response(200, json={"ok": True})
            raise AssertionError(request.url.path)

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        stand.tokens["first"] = OfficialSession("9000000004", monotonic() + 300, stand_access_token="upstream-first")
        stand.tokens["second"] = OfficialSession("9000000008", monotonic() + 300, stand_access_token="upstream-second")
        app = create_app(official=stand)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            first = {"Authorization": "Bearer first"}
            events = decode_events(await client.post("/chat", headers=first, json={
                "message": "Подключите пакет 3 ГБ",
            }))
            button = next(item for event in events for item in event.get("buttons", []) if item["kind"] == "service")
            details = {key: button[key] for key in ("service_id", "action", "proposal_id")}
            result = await client.post("/services/check", headers=first, json=details)
            self.assertEqual(result.status_code, 200)
            repeated_proposal = await client.post("/services/check", headers=first, json=details)
            self.assertEqual(repeated_proposal.status_code, 403)
            confirmation = {"query_id": "test-query", "verify_code": "123456"}
            denied = await client.post("/services/confirm", headers={"Authorization": "Bearer second"}, json=confirmation)
            self.assertEqual(denied.status_code, 404)
            result = await client.post("/services/confirm", headers=first, json=confirmation)
            self.assertEqual(result.status_code, 200)
            repeated = await client.post("/services/confirm", headers=first, json=confirmation)
            self.assertEqual(repeated.status_code, 404)
        self.assertEqual(requests, ["/profile", "/profile", "/services/check", "/profile", "/services/confirm"])

    async def test_confirmation_rejects_changed_terms_and_legacy_queries_locally(self):
        requests = []
        profile = fixture_profiles(local_date())["9000000004"]

        def upstream(request):
            requests.append(request.url.path)
            if request.url.path == "/profile":
                return httpx.Response(200, json=profile)
            if request.url.path == "/services/check":
                return httpx.Response(200, json={"query_id": "pending", "code_expired_time": 300})
            raise AssertionError(request.url.path)

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        session = OfficialSession("9000000004", monotonic() + 300, stand_access_token="upstream-first")
        stand.tokens["first"] = session
        service = parse_profile(profile).services[1740]
        proposal_id = stand.proposal(session, service, "activate")
        app = create_app(official=stand)
        headers = {"Authorization": "Bearer first"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            response = await client.post("/services/check", headers=headers, json={
                "service_id": service.id, "action": "activate", "proposal_id": proposal_id,
            })
            self.assertEqual(response.status_code, 200)
            stored = session.queries["pending"]
            self.assertEqual(stored.service, service)

            changed = next(item for item in profile["available_services"] if item["id"] == service.id)
            changed["conditions"] = "Новые проверочные условия"
            self.assertNotEqual(parse_profile(profile).services[service.id], service)
            response = await client.post("/services/confirm", headers=headers, json={
                "query_id": "pending", "verify_code": "123456",
            })
            self.assertEqual(response.status_code, 409)
            self.assertNotIn("pending", session.queries)

            session.queries["legacy"] = (service.id, "activate", monotonic() + 300)
            response = await client.post("/services/confirm", headers=headers, json={
                "query_id": "legacy", "verify_code": "123456",
            })
            self.assertEqual(response.status_code, 404)
            self.assertNotIn("legacy", session.queries)
        self.assertEqual(requests, ["/profile", "/services/check", "/profile"])

    async def test_cancellation_during_confirmation_read_stops_dispatch(self):
        requests = []
        read_started, release_read = asyncio.Event(), asyncio.Event()
        profile = fixture_profiles(local_date())["9000000004"]

        async def upstream(request):
            requests.append(request.url.path)
            self.assertEqual(request.url.path, "/profile")
            read_started.set()
            await release_read.wait()
            return httpx.Response(200, json=profile)

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        session = OfficialSession("9000000004", monotonic() + 300, stand_access_token="upstream-first")
        stand.tokens["first"] = session
        service = parse_profile(profile).services[1740]
        session.queries["pending"] = OfficialConfirmation(service, "activate", monotonic() + 300)
        app = create_app(official=stand)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            headers = {"Authorization": "Bearer first"}
            confirming = asyncio.create_task(client.post("/services/confirm", headers=headers, json={
                "query_id": "pending", "verify_code": "123456",
            }))
            try:
                await asyncio.wait_for(read_started.wait(), 2)
                response = await client.post("/chat", headers=headers, json={"message": "Я передумал"})
                self.assertIn("Предложение отменено", decode_events(response)[1]["text"])
            finally:
                release_read.set()
                confirmed = await confirming
            self.assertEqual(confirmed.status_code, 404)
        self.assertEqual(requests, ["/profile"])

    async def test_payment_status_uses_read_and_human_links_only_allow_official_pages(self):
        def upstream(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/payment/test-payment")
            return httpx.Response(200, json={"status": "paid"})

        stand = OfficialStand("test-client", "test-secret", transport=httpx.MockTransport(upstream), read_only=False)
        session = OfficialSession("9000000004", monotonic() + 300, stand_access_token="upstream-token")
        stand.tokens["local"] = session
        app = create_app(official=stand)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            response = await client.get("/payment/status/test-payment", headers={"Authorization": "Bearer local"})
            self.assertEqual(response.json(), {"paid": True})
            self.assertEqual((await client.get("/human/phone")).status_code, 401)
        with self.assertRaises(Exception):
            stand.human_url(session, "https://example.com/pay/test")
        self.assertIn("/phone#token=", stand.human_url(session, "/phone"))

    async def test_official_diagnostic_buttons_do_not_point_to_demo_only_guides(self):
        from backend.fixtures import fixture_profiles
        from backend.demo import local_date
        from backend.billing import parse_profile
        from backend.main import diagnostic
        stand = OfficialStand("test-client", "test-secret", read_only=False)
        profiles = fixture_profiles(local_date())
        for number in ("9000000001", "9000000002"):
            session = OfficialSession(number, monotonic() + 300)
            event, _ = diagnostic(stand, session, parse_profile(profiles[number]))
            self.assertFalse(any(button.get("url", "").startswith("./guide/") for button in event["buttons"]))
            if number.endswith("1"):
                self.assertEqual(event["buttons"][0]["kind"], "link")
                self.assertEqual(event["buttons"][0]["url"], "https://motivtelecom.ru/sverdlovsk_oblast/support")
