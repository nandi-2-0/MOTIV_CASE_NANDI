import unittest
from urllib.parse import parse_qs

import httpx

from backend.demo import local_date
from backend.fixtures import fixture_profiles
from backend.knowledge_extension import KnowledgeExtension
from backend.main import create_app
from backend.official import OfficialStand, STAND_URL
from evaluate import decode_events, login


class OfficialStandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.profiles = fixture_profiles(local_date())
        self.requests = []
        self.deny_login = False
        self.wrong_owner = False
        self.expected_kb_q = "роуминг"
        self.kb_results = [{"title": "Статья стенда", "text": "Тестовая статья официального API."}]
        transport = httpx.MockTransport(self.upstream)
        self.app = create_app(official=OfficialStand("team", "test-secret", transport=transport))
        self.client = httpx.AsyncClient(
            base_url="http://client", transport=httpx.ASGITransport(app=self.app),
        )
        self.addAsyncCleanup(self.client.aclose)

    def upstream(self, request):
        self.assertEqual(str(request.url.copy_with(path="/", query=None)).rstrip("/"), STAND_URL)
        path = request.url.path
        self.requests.append((request.method, path))
        if path == "/oauth/token":
            self.assertEqual(request.headers["Authorization"], "Basic dGVhbTp0ZXN0LXNlY3JldA==")
            form = parse_qs(request.content.decode())
            self.assertEqual(form["grant_type"], ["password"])
            self.assertEqual(form["password"], ["motiv2026"])
            if self.deny_login:
                return httpx.Response(401, json={"code": 10111, "message": "Описание ошибки стенда"})
            return httpx.Response(200, json={
                "access_token": "remote-" + form["username"][0], "refresh_token": "remote-refresh",
                "expires_in": 4999,
            })
        self.assertEqual(request.method, "GET")
        number = request.headers["Authorization"].removeprefix("Bearer remote-")
        if path == "/profile":
            return httpx.Response(200, json=self.profiles["9000000002" if self.wrong_owner else number])
        self.assertEqual(path, "/kb/search")
        self.assertEqual(request.url.params["q"], self.expected_kb_q)
        self.assertNotIn("question", request.url.params)
        return httpx.Response(200, json={"results": self.kb_results})

    async def test_login_balances_and_knowledge_follow_bound_sessions(self):
        first = await login(self.client, "9000000001")
        second = await login(self.client, "9000000002")
        self.assertNotIn("remote-", str(first))
        self.assertNotIn("remote-", str(second))
        for headers, amount in ((first, "133,54 ₽"), (second, "244,65 ₽")):
            response = await self.client.post("/chat", headers=headers, json={"message": "Какой у меня баланс?"})
            events = decode_events(response)
            self.assertEqual(events[1]["rows"][0]["value"], amount)
        response = await self.client.post("/chat", headers=second, json={"message": "Как работает роуминг?"})
        self.assertIn("Тестовая статья официального API.", decode_events(response)[1]["text"])
        await self.client.post("/session/logout", headers=first)
        self.assertEqual((await self.client.get("/profile", headers=first)).status_code, 401)
        self.assertEqual((await self.client.get("/profile", headers=second)).status_code, 200)

    async def test_official_mode_cannot_change_subscriber_data(self):
        headers = await login(self.client, "9000000004")
        for path in ("/services/check", "/services/confirm", "/payment/link", "/reset", "/handoff"):
            self.assertEqual((await self.client.post(path, headers=headers, json={})).status_code, 404)
        self.assertEqual((await self.client.get("/sms", headers=headers)).status_code, 404)
        response = await self.client.post("/chat", headers=headers, json={"message": "Подключи пакет 3 ГБ"})
        self.assertIn("Изменение услуг пока недоступно", decode_events(response)[1]["text"])
        self.assertFalse(any(path.startswith(("/services/", "/payment/")) for _, path in self.requests))

    async def test_team_rejection_and_wrong_owner_fail_closed(self):
        self.deny_login = True
        response = await self.client.post("/oauth/token", data={
            "grant_type": "password", "username": "9000000001", "password": "motiv2026",
        })
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], 10111)
        self.assertNotIn("access_token", response.json())
        self.deny_login = False
        first = await login(self.client, "9000000001")
        self.wrong_owner = True
        self.assertEqual((await self.client.get("/profile", headers=first)).status_code, 502)
        response = await self.client.post("/chat", headers=first, json={"message": "Какой у меня баланс?"})
        self.assertFalse(any(event["type"] == "card" for event in decode_events(response)))

    async def test_site_extends_stand_without_replacing_its_answer(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.expected_kb_q = "Настройка Модема TS-UM6605"
        headers = await login(self.client, "9000000001")
        prompt = {"message": "Как настроить модем TS-UM6605?"}
        response = await self.client.post("/chat", headers=headers, json=prompt)
        text = decode_events(response)[1]["text"]
        self.assertTrue(text.startswith("Тестовая статья официального API."))
        self.assertIn("Дополнение с сайта МОТИВ", text)
        self.assertIn("TS-UM6605", text)
        self.assertIn("Дополнительно: справка на сайте МОТИВ", text)
        self.assertIn("https://motivtelecom.ru/sverdlovsk_oblast/support", text)

        self.kb_results = []
        response = await self.client.get("/kb/search", params={"q": self.expected_kb_q}, headers=headers)
        response.raise_for_status()
        self.assertEqual(response.json()["results"][0]["source"], "website")
        response = await self.client.post("/chat", headers=headers, json=prompt)
        self.assertIn("Источник: сайт МОТИВ", decode_events(response)[1]["text"])

    async def test_site_topic_not_in_original_router_and_region_boundary(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.expected_kb_q = "Как зарегистрироваться в Личном кабинете"
        self.kb_results = []
        headers = await login(self.client, "9000000001")
        response = await self.client.post("/chat", headers=headers, json={
            "message": "Как зарегистрироваться в личном кабинете?",
        })
        self.assertIn("Источник: сайт МОТИВ", decode_events(response)[1]["text"])
        self.profiles["9000000002"]["owner"]["region"]["name"] = "Курганская область"
        second = await login(self.client, "9000000002")
        response = await self.client.get("/kb/search", params={"q": self.expected_kb_q}, headers=second)
        self.assertEqual(response.json()["results"], [])
        self.assertIsNone(self.app.state.stand.knowledge.search("настройка модема TS-UM9999", "свердловская область"))

    async def test_graph_alias_and_related_source_reach_chat(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.expected_kb_q = "Как я могу настроить телефон в качестве модема?"
        self.kb_results = []
        headers = await login(self.client, "9000000001")
        query = "Как раздать вайфай в роуминге?"

        # У запроса нет общих значимых слов с заголовком главной статьи.
        response = await self.client.post("/chat", headers=headers, json={"message": query})
        response.raise_for_status()
        answer = decode_events(response)[1]["text"]
        self.assertIn("[Источник: сайт МОТИВ]", answer)
        self.assertIn("[Связанная справка: сайт МОТИВ]", answer)

        result = self.app.state.stand.knowledge.search(query, "свердловская область", precise=True)
        self.assertEqual(result["title"], self.expected_kb_q)
        self.assertEqual(result["related"][0]["title"], "Как пользоваться интернетом в роуминге?")
        self.assertEqual(result["related"][0]["text"], "")
        simple = self.app.state.stand.knowledge.search("Как раздать вайфай?", "свердловская область", precise=True)
        self.assertNotIn("related", simple)
