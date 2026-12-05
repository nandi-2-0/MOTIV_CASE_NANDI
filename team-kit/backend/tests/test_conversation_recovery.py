import unittest

import httpx

from backend.main import create_app
from backend.models import direct_profile_route
from evaluate import decode_events, login


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_human_requests_bypass_models_without_matching_negation_or_conditions(self):
        class NoModels:
            async def route(self, *args):
                raise AssertionError("Явная просьба оператора не должна зависеть от модели")

        app = create_app(demo=True)
        app.state.router = NoModels()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            headers = await login(client, "9000000008")
            for prompt in ("Позовите оператора", "Соедините с человеком, пожалуйста", "Нужен живой человек", "Переключите на специалиста"):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertTrue(any(event["type"] == "handoff" for event in events), prompt)
                self.assertFalse(any("followups" in event for event in events))
        for prompt in ("Оператор не нужен", "Не соединяйте с человеком", "Если не получится, позовите оператора"):
            route = direct_profile_route(prompt)
            self.assertTrue(route is None or "operator" not in route.intents, prompt)

    async def test_short_noisy_requests_resolve_locally_without_model_calls(self):
        app = create_app(demo=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            headers = await login(client, "9000000006")
            for prompt in ("не робит инет", "инет не роб", "интернте не работает"):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertIn("не подключена", events[1]["text"])
                self.assertEqual(app.state.metrics[-1]["calls"], [])
        self.assertIsNone(direct_profile_route("инет не роб, а за что вчера сняли деньги?"))
        self.assertIsNone(direct_profile_route("баланс и интернет"))

    async def test_three_unresolved_turns_escalate_and_success_resets_the_counter(self):
        app = create_app(demo=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local") as client:
            headers = await login(client, "9000000008")
            for turn, prompt in enumerate(("Там что-то странное", "Я не знаю как объяснить", "Так и не понял"), 1):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertEqual(any(event["type"] == "handoff" for event in events), turn == 3)
            session = app.state.stand.session(headers["Authorization"])
            self.assertEqual(session.unresolved_turns, 0)
            await client.post("/chat", headers=headers, json={"message": "Что-то непонятное"})
            await client.post("/chat", headers=headers, json={"message": "Какой у меня баланс?"})
            self.assertEqual(session.unresolved_turns, 0)
