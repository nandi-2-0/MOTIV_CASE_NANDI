import unittest

import httpx

from backend.demo import local_date
from backend.fixtures import fixture_profiles
from backend.main import create_app
from backend.official import OfficialSession, OfficialStand
from evaluate import decode_events
from time import monotonic


class OfficialActionsTests(unittest.IsolatedAsyncioTestCase):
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
        self.assertEqual(requests, ["/profile", "/profile", "/services/check", "/services/confirm"])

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
