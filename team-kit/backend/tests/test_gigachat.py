import json
import unittest
from time import time
from urllib.parse import parse_qs
from uuid import UUID

import httpx

from backend.gigachat import CHAT_URL, MODEL, OAUTH_URL, GigaChatTrial
from backend.main import create_app
from evaluate import decode_events, login


class GigaChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_token_reuse_and_actual_usage_through_chat(self):
        requests = []

        def provider(request):
            requests.append(request)
            if str(request.url) == OAUTH_URL:
                self.assertEqual(request.headers["Authorization"], "Basic synthetic-key")
                self.assertEqual(UUID(request.headers["RqUID"]).version, 4)
                self.assertEqual(parse_qs(request.content.decode()), {"scope": ["GIGACHAT_API_PERS"]})
                return httpx.Response(200, json={
                    "access_token": "temporary-token", "expires_at": int((time() + 1800) * 1000),
                })
            self.assertEqual(str(request.url), CHAT_URL)
            self.assertEqual(request.headers["Authorization"], "Bearer temporary-token")
            sent = json.loads(request.content)
            self.assertEqual(sent["model"], MODEL)
            self.assertNotIn("functions", sent)
            self.assertFalse(sent["stream"])
            self.assertIn("yesterday", sent["response_format"]["schema"]["required"])
            self.assertTrue(sent["response_format"]["strict"])
            user = json.loads(sent["messages"][1]["content"])
            self.assertEqual(user["message"], "Сколько у меня кэша?")
            payload = {"intents": ["balance"], "yesterday": False, "services": [], "kb_query": "", "needs_review": False}
            return httpx.Response(200, json={
                "usage": {"prompt_tokens": 301, "precached_prompt_tokens": 80, "completion_tokens": 31},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
            })

        trial = GigaChatTrial("synthetic-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(base_url="http://demo", transport=httpx.ASGITransport(app=app)) as client:
            headers = await login(client, "9000000001")
            for prompt in ("Какой у меня баланс?", "Сколько у меня кэша?", "Сколько у меня кэша?"):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertEqual(events[1]["rows"][0]["value"], "133,54 ₽")
            self.assertEqual([str(req.url) for req in requests], [OAUTH_URL, CHAT_URL, CHAT_URL])
            health = (await client.get("/health")).json()
            self.assertNotIn("gigachat_trial", health)
            self.assertNotIn("last_chat", health)
            self.assertEqual(trial.status()["input_tokens"], 602)
            self.assertEqual(trial.status()["cached_input_tokens"], 160)
            self.assertEqual(trial.status()["output_tokens"], 62)
            self.assertEqual(app.state.metrics[-1]["route"], "strong")

    async def test_oauth_failure_does_not_send_completion_or_retry(self):
        requests = []

        def provider(request):
            requests.append(request)
            return httpx.Response(401)

        trial = GigaChatTrial("synthetic-key", transport=httpx.MockTransport(provider))
        result = await trial.classify("Сколько у меня кэша?", ())
        self.assertEqual(result.error, "oauth_http_401")
        self.assertEqual([str(req.url) for req in requests], [OAUTH_URL])
        self.assertEqual(trial.status()["attempted"], 1)
        self.assertEqual(trial.status()["completed"], 0)
