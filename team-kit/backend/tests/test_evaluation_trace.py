import asyncio
import unittest
from unittest.mock import patch

import httpx

from backend.main import create_app
from evaluate import login


class EvaluationTraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_observations_require_separate_token_and_correlate_concurrent_requests(self):
        with patch.dict("os.environ", {"MOTIV_EVALUATION": "1", "MOTIV_DIAGNOSTICS_TOKEN": "fixture-observer"}):
            app = create_app(demo=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            owner, second = await asyncio.gather(login(client, "9000000014"), login(client, "9000000006"))
            responses = await asyncio.gather(
                client.post("/chat", headers=owner, json={"message": "Какой у меня баланс?"}),
                client.post("/chat", headers=second, json={"message": "Не работает мобильный интернет"}),
            )
            a, b = [response.headers["X-Motiv-Request-ID"] for response in responses]
            self.assertNotEqual(a, b)
            path = "/internal/evaluation/"
            self.assertEqual((await client.get(path + a, headers=owner)).status_code, 401)
            observer = {"Authorization": "Bearer fixture-observer"}
            first, next_ = [(await client.get(path + id_, headers=observer)).json() for id_ in (a, b)]
            self.assertEqual(first["intents"], ["balance"])
            self.assertEqual(next_["diagnosis"], 6)
            self.assertEqual(first["model_requests"], 0)
            self.assertIn({"method": "GET", "path": "/profile", "same_account": True}, next_["stand_calls"])
            self.assertNotIn("9000000014", str(first))

    async def test_dedicated_observation_stays_off_for_normal_demo_and_cors_works(self):
        with patch.dict("os.environ", {"MOTIV_EVALUATION": "0", "MOTIV_CORS_ORIGINS": "http://localhost:3000"}):
            app = create_app(demo=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            self.assertEqual((await client.get("/internal/evaluation")).status_code, 404)
            response = await client.options("/chat", headers={"Origin": "http://localhost:3000",
                                                             "Access-Control-Request-Method": "POST"})
            self.assertEqual(response.headers.get("access-control-allow-origin"), "http://localhost:3000")
