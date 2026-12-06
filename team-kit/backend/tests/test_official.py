import unittest
from copy import deepcopy
from datetime import timedelta
from urllib.parse import parse_qs

import httpx

from backend.billing_scenarios import search_billing_scenario
from backend.demo import local_date
from backend.deepseek import DeepSeekTrial
from backend.fixtures import fixture_profiles
from backend.knowledge_extension import KB_TOPICS, SVERDLOVSK, KnowledgeExtension, kb_title
from backend.main import create_app, operation_target, selected_debit
from backend.models import OfflineStrong
from backend.official import OfficialStand, STAND_URL
from backend.support_continuity import HotspotFacts, support_update
from evaluate import decode_events, login


class OfficialStandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.profiles = fixture_profiles(local_date())
        self.requests = []
        self.deny_login = False
        self.wrong_owner = False
        self.fail_profile = False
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
            if self.fail_profile:
                return httpx.Response(503)
            return httpx.Response(200, json=self.profiles["9000000002" if self.wrong_owner else number])
        self.assertEqual(path, "/kb/search")
        self.assertEqual(request.url.params["q"], self.expected_kb_q)
        self.assertNotIn("question", request.url.params)
        return httpx.Response(200, json={"results": self.kb_results})

    async def test_complete_composed_reads_and_context(self):
        for account, gb, balance in (("9000000001", "5.25 ГБ", "133,54 ₽"),
                                     ("9000000004", "0 ГБ", "875,61 ₽")):
            headers = await login(self.client, account)
            for text in ("Сколько интернета и денег осталось?", "Сколько денег и интернета у меня ещё есть?",
                         "Какие у меня ещё остатки по интернету и по деньгам?"):
                start = len(self.requests)
                response = await self.client.post("/chat", headers=headers, json={"message": text})
                cards = [e for e in decode_events(response) if e["type"] == "card"]
                rows = cards[0]["rows"]
                self.assertIn(gb, [r["value"] for r in rows])
                self.assertIn(balance, [r["value"] for r in rows])
                self.assertEqual(self.app.state.metrics[-1]["calls"], [])
                self.assertEqual(self.requests[start:], [("GET", "/profile")])
            response = await self.client.post("/chat", headers=headers, json={
                "message": "Ладно, расходы потом. Сколько теперь у меня минут и денег?",
            })
            rows = next(e["rows"] for e in decode_events(response) if e["type"] == "card")
            self.assertIn(balance, [row["value"] for row in rows])
            self.assertIn("184 Мин", [row["value"] for row in rows])
            self.assertFalse(any(not call["simulated"] for call in self.app.state.metrics[-1]["calls"]))
            response = await self.client.post("/chat", headers=headers, json={"message": "Сколько осталось?"})
            self.assertIn("Какой остаток", decode_events(response)[1]["text"])
            for query, label in (("Покажи баланс", "Баланс"), ("Сколько интернета осталось?", "Остаток")):
                await self.client.post("/chat", headers=headers, json={"message": query})
                response = await self.client.post("/chat", headers=headers, json={"message": "Сколько осталось?"})
                self.assertEqual(decode_events(response)[1]["rows"][0]["label"], label)

    async def test_billing_search_reads_bound_profile_without_model_classification(self):
        for account, expected_coverage in (("9000000001", "не хватает"), ("9000000004", "хватает")):
            headers = await login(self.client, account)
            for prompt, intent in (
                ("В какой день берут абонентскую плату?", "next_charge"),
                ("Куда со счёта делись деньги вчера?", "charges"),
                ("Достанет денег на списание по моему тарифу?", "coverage"),
            ):
                with self.subTest(account=account, intent=intent):
                    start = len(self.requests)
                    response = await self.client.post("/chat", headers=headers, json={"message": prompt})
                    response.raise_for_status()
                    events = decode_events(response)
                    trace = self.app.state.metrics[-1]
                    self.assertEqual(trace["intents"], [intent])
                    self.assertEqual(self.requests[start:], [("GET", "/profile")])
                    self.assertFalse(any(call["task"] == "classify" for call in trace["calls"]))
                    self.assertFalse(any(event["type"] == "handoff" or event.get("buttons") for event in events))
                    profile = self.profiles[account]
                    if intent == "next_charge":
                        date = profile["billing"]["tariff"]["tariffPlan"]["nextChargeDate"]
                        self.assertEqual(events[1]["rows"], [{"label": "Следующее списание", "value": date}])
                    elif intent == "charges":
                        yesterday = local_date() - timedelta(days=1)
                        self.assertIn(f"{yesterday:%d.%m.%Y}", events[1]["text"])
                        self.assertIn("Абонплата по тарифу", events[1]["text"])
                    else:
                        self.assertIn(expected_coverage, events[1]["text"])

    def test_billing_search_abstains_on_different_goals_and_actions(self):
        for prompt in (
            "Когда начнёт действовать следующий тариф?",
            "Проверь, какого дня подключили предыдущий тариф",
            "Почему не сняли плату по тарифу вчера?",
            "Когда снимут абонплату, если сначала поменять тариф?",
            "Когда возьмут абонплату и сколько осталось минут?",
            "Куда ушли деньги с банковского счёта сегодня?",
            "Куда сегодня пропал доступ к балансу?",
            "Когда снимут запрет на списание абонплаты?",
            "Дотянет ли пакет минут до абонплаты?",
            "Достанет ли денег на абонплату и новую подписку?",
            "Мне подсказали «Когда снимут абонплату?». Хочу узнать баланс",
        ):
            with self.subTest(prompt=prompt):
                self.assertIsNone(search_billing_scenario(prompt))

    def test_ringback_description_does_not_exclude_music_operation(self):
        from backend.billing import parse_profile

        profile = parse_profile(self.profiles["9000000011"])
        for fragment in ("музыку вместо обычного гудка", "гудка"):
            target = operation_target("Объясните списание за музыку вместо обычного гудка", profile, fragment)
            self.assertEqual([op.title for op in profile.operations if selected_debit(op, target)], ["Музыка без границ"])

    async def test_coverage_uses_model_task_and_server_facts(self):
        from backend.models import ProviderReply
        from backend.main import private_for_model

        class Model(OfflineStrong):
            async def classify(self, message, previous):
                return ProviderReply({"intents": ["coverage"], "yesterday": False, "services": [],
                                      "kb_query": "", "needs_review": False}, "deepseek-flash", 100, 25)

        app = create_app(
            official=OfficialStand("team", "test-secret", transport=httpx.MockTransport(self.upstream)),
            official_model=Model(),
        )
        self.assertFalse(private_for_model("На 4 дня хватит 230 рублей и 3 ГБ?"))
        for secret_text in ("На 4 дня хватит? Код SMS 1234", "Пароль 1234, на 4 дня хватит?",
                            "На 4 дня хватит? Мой номер 9000000001"):
            self.assertTrue(private_for_model(secret_text))
        async with httpx.AsyncClient(base_url="http://client", transport=httpx.ASGITransport(app=app)) as client:
            for account, amount in (("9000000001", "316,46 ₽"), ("9000000004", "425,61 ₽")):
                headers = await login(client, account)
                response = await client.post("/chat", headers=headers, json={
                    "message": "Хватит ли баланса на ближайшую абонплату?",
                })
                answer = " ".join(e.get("text", "") for e in decode_events(response))
                self.assertIn(amount, answer)
                trace = app.state.metrics[-1]
                self.assertEqual(trace["classified_intents"], ["coverage"])
                self.assertEqual(trace["intents"], ["coverage"])
                self.assertEqual(trace["calls"][-1]["provider"], "deepseek-flash")
                self.assertIsNone(trace["calls"][-1]["error"])
                self.assertEqual(trace["reads"], ["profile"])

    async def test_coverage_horizon_and_incomplete_data(self):
        from dataclasses import replace
        from backend.billing import parse_profile
        from backend.main import coverage_answer
        profile = parse_profile(self.profiles["9000000004"])
        soon = (local_date() + timedelta(days=2)).strftime("%d.%m.%Y")
        later = (local_date() + timedelta(days=7)).strftime("%d.%m.%Y")
        self.assertIn("425,61 ₽", coverage_answer(replace(profile, next_charge=soon), 4))
        self.assertIn("за пределами", coverage_answer(replace(profile, next_charge=later), 4))
        self.assertIn("неизвестна", coverage_answer(replace(profile, next_charge=None), 4))
        self.assertIn("не хватает подтверждённого", coverage_answer(replace(profile, fee=None), 4))

    async def test_unclear_complaint_requires_subject_and_new_topic_wins(self):
        headers = await login(self.client, "9000000008")
        for context, expected in ((None, "clarify"), ("Сколько интернета осталось?", "diagnose")):
            if context:
                await self.client.post("/chat", headers=headers, json={"message": context})
            response = await self.client.post("/chat", headers=headers, json={"message": "У меня ничего не работает"})
            self.assertEqual(self.app.state.metrics[-1]["intents"], [expected])
            if context is None:
                self.assertIn("Что именно", decode_events(response)[1]["text"])
        response = await self.client.post("/chat", headers=headers, json={
            "message": "У коллеги сеть пропала, у меня какой тариф?",
        })
        self.assertEqual(self.app.state.metrics[-1]["intents"], ["tariff"])
        self.assertIsNone(self.app.state.metrics[-1]["reason"])
        self.assertTrue(any(event["type"] == "card" for event in decode_events(response)))

    async def test_coverage_provider_failure_and_private_parameters(self):
        requests = []
        def fail(request):
            requests.append(request)
            return httpx.Response(429)
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(fail))
        app = create_app(
            official=OfficialStand("team", "test-secret", transport=httpx.MockTransport(self.upstream)),
            official_model=trial,
        )
        async with httpx.AsyncClient(base_url="http://client", transport=httpx.ASGITransport(app=app)) as client:
            headers = await login(client, "9000000001")
            for prompt in ("Хватит ли баланса на 4 дня?", "Мой пароль 1234. Хватит ли баланса на 4 дня?"):
                response = await client.post("/chat", headers=headers, json={"message": prompt})
                answer = " ".join(e.get("text", "") for e in decode_events(response))
                self.assertIn("133,54 ₽", answer)
                self.assertIn("будущие расходы неизвестны", answer)
            self.assertEqual(len(requests), 1)
            self.assertEqual(app.state.metrics[-1]["intents"], ["coverage"])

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

    async def test_weak_keyword_match_reaches_provider_but_credentials_stay_local(self):
        messages = []

        class Provider(OfflineStrong):
            async def classify(self, message, previous):
                messages.append(message)
                intent = "balance" if "пополнил" in message.casefold() else "diagnose"
                return {"intents": [intent], "yesterday": False, "services": [], "kb_query": "", "needs_review": False}

        app = create_app(
            official=OfficialStand("team", "test-secret", transport=httpx.MockTransport(self.upstream)),
            official_model=Provider(),
        )
        self.profiles["9000000004"]["billing"]["payment"] = [
            {"type": "Банковская карта", "sum": "300", "date": "(01.12.26)"},
        ]
        async with httpx.AsyncClient(base_url="http://client", transport=httpx.ASGITransport(app=app)) as client:
            headers = await login(client, "9000000004")
            for prompt in (
                "Какой у меня баланс?",
                "Интернет не работает. Номер 9000000004",
                "Код 4832, пакет 3 ГБ",
                "4832",
                "Пароль 1234 и пакет 3 ГБ",
                "Вот токен abcdef0123, как проверить связь?",
                "У меня 230 рублей и код из SMS 4832",
                "Если гиги кончились, предложи трёшку, но ничего не подключай",
                "Не подключай пакет. Сколько трафика осталось?",
            ):
                await client.post("/chat", headers=headers, json={"message": prompt})
            self.assertEqual(messages, [])
            prompt = "Баланс я видел, но после покупки 3 ГБ симка совсем замолчала. Что проверить?"
            response = await client.post("/chat", headers=headers, json={"message": prompt})
            self.assertEqual(messages, [prompt])
            self.assertEqual(app.state.metrics[-1]["route"], "strong")
            self.assertEqual(app.state.metrics[-1]["intents"], ["diagnose"])
            self.assertEqual(app.state.metrics[-1]["reason"], 4)
            self.assertFalse(any(event.get("buttons") for event in decode_events(response)))
            mixed = "Проверь баланс и разберись со связью"
            await client.post("/chat", headers=headers, json={"message": mixed})
            self.assertEqual(messages[-1], mixed)
            self.assertEqual(app.state.metrics[-1]["intents"], ["diagnose", "balance"])
            payment = "Пополнил на 300. Деньги не пришли"
            response = await client.post("/chat", headers=headers, json={"message": payment})
            self.assertEqual(messages[-1], payment)
            self.assertEqual(app.state.metrics[-1]["intents"], ["operator"])
            self.assertEqual(app.state.metrics[-1]["decision"], "handoff")
            self.assertIn("300,00 ₽", decode_events(response)[1]["text"])
            self.assertIn("пополнение на эту сумму от 01.12.2026", decode_events(response)[1]["text"])

    async def test_empty_detail_incomplete_profile_and_unavailable_api_are_distinct(self):
        number = "9000000011"
        headers = await login(self.client, number)
        self.profiles[number]["detalization"]["operations"] = []

        async def ask():
            return decode_events(await self.client.post(
                "/chat", headers=headers, json={"message": "За что вчера сняли деньги?"}
            ))[1]["text"]

        self.assertIn("подходящих списаний нет", await ask())
        self.assertEqual(self.app.state.metrics[-1]["decision"], "self")
        del self.profiles[number]["detalization"]
        self.assertIn("не хватает данных в профиле", await ask())
        self.assertEqual(self.app.state.metrics[-1]["decision"], "handoff")
        self.fail_profile = True
        self.assertIn("Не удалось получить подтверждённые данные", await ask())
        self.assertEqual(self.app.state.metrics[-1]["decision"], "handoff")

    async def test_deepseek_failure_keeps_verified_balance(self):
        def provider(request):
            requests.append(request.url.host)
            if error == "network_error":
                raise httpx.ConnectError("unavailable")
            if error == "timeout":
                raise httpx.ReadTimeout("timeout")
            if error == "http_429":
                return httpx.Response(429)
            return httpx.Response(200, json={
                "usage": {"prompt_tokens": 70, "completion_tokens": 4},
                "choices": [{"finish_reason": "stop", "message": {"content": "not-json"}}],
            })

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(
            official=OfficialStand("team", "test-secret", transport=httpx.MockTransport(self.upstream)),
            official_model=trial,
        )
        async with httpx.AsyncClient(base_url="http://client", transport=httpx.ASGITransport(app=app)) as client:
            headers = await login(client, "9000000001")
            for error in ("network_error", "timeout", "http_429", "invalid_json"):
                with self.subTest(error=error):
                    requests = []
                    start = len(self.requests)
                    response = await client.post("/chat", headers=headers, json={
                        "message": "Вчера интернет не работал, сегодня уже всё грузится. Покажи баланс",
                    })
                    card, = decode_events(response)[1:]
                    self.assertEqual(card["rows"], [{"label": "Баланс", "value": "133,54 ₽"}])
                    self.assertFalse(card.get("buttons"))
                    self.assertEqual(requests, ["api.deepseek.com"])
                    trace = app.state.metrics[-1]
                    self.assertEqual(trace["route"], "fallback")
                    self.assertEqual(trace["calls"][-1]["error"], error)
                    self.assertEqual(self.requests[start:], [("GET", "/profile")])

    async def test_price_after_cancel_and_confirmation_in_chat_never_create_an_action(self):
        account = "9000000004"
        headers = await login(self.client, account)
        initial = deepcopy(self.profiles[account])
        start = len(self.requests)
        response = await self.client.post("/chat", headers=headers, json={
            "message": "Если пакет кончился, подключи 3 ГБ. Хотя стоп, ничего не подключай, просто скажи цену",
        })
        events = decode_events(response)[1:]
        self.assertIn("230,00 ₽", events[0]["text"])
        self.assertTrue(all(not event.get("buttons") for event in events))
        self.assertEqual(self.app.state.metrics[-1]["intents"], ["service_price"])
        self.assertEqual(self.app.state.metrics[-1]["calls"], [])
        response = await self.client.post("/chat", headers=headers, json={"message": "Да, подтверждаю, код 1234"})
        self.assertIn("не выполнено", decode_events(response)[1]["text"])
        self.assertNotIn("1234", response.text)
        self.assertEqual(self.app.state.metrics[-1]["calls"], [])
        self.assertEqual(self.requests[start:], [("GET", "/profile")])
        self.assertEqual(self.profiles[account], initial)
        response = await self.client.post("/chat", headers=headers, json={"message": "Подключи пакет 3 ГБ"})
        self.assertIn("Изменение услуг пока недоступно", decode_events(response)[1]["text"])

    async def test_recent_payment_is_not_matched_against_an_older_payment_with_the_same_amount(self):
        number = "9000000004"
        headers = await login(self.client, number)
        old_date = local_date() - timedelta(days=19)
        payments = self.profiles[number]["billing"]["payment"] = [
            {"sum": "300", "date": f"({old_date:%d.%m.%y})"},
        ]
        prompt = (
            "Только что пополнил на 300 через СБП, деньги не пришли. "
            "У меня уже был платёж на 300 в прошлом месяце"
        )
        response = await self.client.post("/chat", headers=headers, json={"message": prompt})
        answer = decode_events(response)[1]["text"]
        self.assertIn(f"За {local_date():%d.%m.%Y} в доступной истории нет пополнения", answer)
        self.assertIn(f"{old_date:%d.%m.%Y} относится к более раннему пополнению", answer)
        payments.append({"sum": "300", "date": f"({local_date():%d.%m.%y})"})
        response = await self.client.post("/chat", headers=headers, json={"message": prompt})
        answer = decode_events(response)[1]["text"]
        self.assertIn(f"пополнение на эту сумму от {local_date():%d.%m.%Y}", answer)
        self.assertIn("время из чека", answer)

    async def test_traffic_and_money_are_distinct_with_or_without_balance_context(self):
        account = "9000000001"
        traffic_prompts = (
            "Сколько у меня ещё интернета? Пакеты не подключай",
            "Сколько интернета осталось?",
            "Остались ли у меня гигабайты? Ничего не подключай.",
        )
        for context in (None, "Какой у меня баланс?"):
            for prompt in (*traffic_prompts, "Сколько денег осталось?"):
                with self.subTest(context=context, prompt=prompt):
                    headers = await login(self.client, account)
                    if context:
                        await self.client.post("/chat", headers=headers, json={"message": context})
                    start = len(self.requests)
                    response = await self.client.post("/chat", headers=headers, json={"message": prompt})
                    card, = decode_events(response)[1:]
                    expected = {"label": "Остаток", "value": "5.25 ГБ"} if prompt in traffic_prompts else {
                        "label": "Баланс", "value": "133,54 ₽",
                    }
                    self.assertEqual(card["rows"], [expected])
                    self.assertFalse(card.get("buttons"))
                    self.assertEqual(self.requests[start:], [("GET", "/profile")])

        packs = self.profiles[account]["billing"]["resourcePack"]
        packs[:] = [row for row in packs if row["unit_name"] != "Гб"]
        response = await self.client.post("/chat", headers=headers, json={"message": traffic_prompts[0]})
        card, = decode_events(response)[1:]
        self.assertIn("Нет данных", card["rows"][0]["value"])
        self.assertEqual(len(card["rows"]), 1)

    async def test_recovered_connection_does_not_override_balance(self):
        class Model(OfflineStrong):
            async def classify(self, message, previous):
                result = await super().classify(message, previous)
                result["intents"] = ["balance", "diagnose"]
                return result

        app = create_app(
            official=OfficialStand("team", "test-secret", transport=httpx.MockTransport(self.upstream)),
            official_model=Model(),
        )
        async with httpx.AsyncClient(base_url="http://client", transport=httpx.ASGITransport(app=app)) as client:
            for account, reason, balance in (("9000000001", 1, "133,54 ₽"), ("9000000008", 8, "587,41 ₽")):
                for prompt in (
                    "Вчера интернет не работал, сегодня уже всё грузится. Покажи баланс",
                    "Раньше сеть пропадала, теперь всё открывается. Сколько денег на счёте?",
                    "Вчера работало, сейчас нет, на балансе деньги есть",
                ):
                    with self.subTest(reason=reason, prompt=prompt):
                        headers = await login(client, account)
                        start = len(self.requests)
                        response = await client.post("/chat", headers=headers, json={"message": prompt})
                        event, = decode_events(response)[1:]
                        trace = app.state.metrics[-1]
                        self.assertEqual(trace["classified_intents"], ["balance", "diagnose"])
                        if prompt.startswith("Вчера работало"):
                            self.assertEqual(trace["reason"], reason)
                            self.assertEqual(event["type"], "message")
                        else:
                            self.assertIsNone(trace["reason"])
                            self.assertEqual(event["rows"], [{"label": "Баланс", "value": balance}])
                        self.assertEqual(self.requests[start:], [("GET", "/profile")])
                        self.assertFalse(any(button["kind"] == "service" for button in event.get("buttons", [])))

    async def test_incoming_history_filters_are_optional_and_do_not_create_actions(self):
        account = "9000000004"
        headers = await login(self.client, account)
        billing = self.profiles[account]["billing"]
        today = local_date()
        yesterday = today - timedelta(days=1)
        billing["payment"] = [
            {"sum": "123", "date": f"({yesterday:%d.%m.%y})"},
            {"sum": "456", "date": f"({today:%d.%m.%y})"},
        ]

        async def answer(prompt):
            start = len(self.requests)
            response = await self.client.post("/chat", headers=headers, json={"message": prompt})
            event, = decode_events(response)[1:]
            self.assertEqual(event["type"], "message")
            self.assertFalse(event.get("buttons"))
            self.assertEqual(self.requests[start:], [("GET", "/profile")])
            return event["text"]

        for prompt in ("Покажите историю пополнений", "Какие платежи были недавно?", "Что за последние поступления?"):
            with self.subTest(prompt=prompt):
                result = await answer(prompt)
                self.assertIn("456,00 ₽", result)
                self.assertIn("123,00 ₽", result)
                self.assertLess(result.index("456,00 ₽"), result.index("123,00 ₽"))

        result = await answer("Покажи пополнения за вчера")
        self.assertIn("123,00 ₽", result)
        self.assertNotIn("456,00 ₽", result)
        for prompt in ("Покажи пополнения на 456 рублей", "Покажи пополнения на 456"):
            result = await answer(prompt)
            self.assertIn("456,00 ₽", result)
            self.assertNotIn("123,00 ₽", result)
        self.assertIn("За какой период", await answer("Покажи пополнения за прошлый год"))
        response = await self.client.post("/chat", headers=headers, json={
            "message": "Покажи последние пополнения и почему списали 37 рублей?",
        })
        events = decode_events(response)[1:]
        history, = [event["text"] for event in events if event.get("text", "").startswith("Последние пополнения")]
        self.assertIn("123,00 ₽", history)
        self.assertIn("456,00 ₽", history)
        self.assertTrue(any("списани" in event.get("text", "") for event in events if event["text"] != history))
        self.assertIn("На какую сумму", await answer("Проверь, зачислился ли перевод?"))
        billing["payment"] = []
        self.assertIn("нет подходящих пополнений", await answer("Покажи историю пополнений"))
        billing["payment"] = None
        self.assertIn("недоступна", await answer("Покажи историю пополнений"))

    async def test_payment_lookup_distinguishes_amount_date_duplicates_and_missing_history(self):
        account = "9000000004"
        billing = self.profiles[account]["billing"]
        today = local_date()
        yesterday = today - timedelta(days=1)
        old = {"sum": "300", "date": f"({yesterday:%d.%m.%y})"}
        new = {"sum": "300", "date": f"({today:%d.%m.%y})"}
        other = dict(new, sum="301")
        for prompt in (
            "Только что перевёл 300 ₽ через СБП. В истории уже есть старый платёж на 300. Новый пришёл",
            "Перевёл 300 ₽ через СБП. Это было пару минут назад. Сегодняшнее зачисление видно?",
        ):
            headers = await login(self.client, account)
            for records, signal in (
                ([old, other], "нет пополнения"),
                ([old, new, other], "есть пополнение"),
                ([old, new, new, other], "время указано в чеке"),
                (None, "История пополнений в профиле недоступна"),
            ):
                with self.subTest(prompt=prompt, records=records):
                    billing["payment"] = records
                    start = len(self.requests)
                    response = await self.client.post("/chat", headers=headers, json={"message": prompt})
                    event, = decode_events(response)[1:]
                    self.assertEqual(event["type"], "message")
                    self.assertIn(signal, event["text"])
                    self.assertIn("300,00 ₽", event["text"])
                    self.assertNotIn("301", event["text"])
                    if records is not None:
                        self.assertIn(f"{today:%d.%m.%Y}", event["text"])
                    if records == [old, other]:
                        self.assertIn(f"{yesterday:%d.%m.%Y}", event["text"])
                    self.assertFalse(event.get("buttons"))
                    self.assertEqual(self.requests[start:], [("GET", "/profile")])
            billing["payment"] = [old, new]
            response = await self.client.post("/chat", headers=headers, json={"message": "А новый пришёл?"})
            self.assertIn(f"{today:%d.%m.%Y}", decode_events(response)[1]["text"])
            response = await self.client.post("/chat", headers=headers, json={
                "message": "Вчера пополнил на 300 ₽. Вчерашняя запись есть ли в истории пополнений?",
            })
            self.assertIn(f"{yesterday:%d.%m.%Y}", decode_events(response)[1]["text"])
            self.assertNotIn(f"{today:%d.%m.%Y}", decode_events(response)[1]["text"])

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

    async def test_failed_logins_are_limited_by_normalized_subscriber(self):
        self.deny_login = True
        statuses = []
        for index in range(35):
            response = await self.client.post("/oauth/token", data={
                "grant_type": "password", "username": ("9000000001", "+79000000001", "89000000001")[index % 3],
                "password": "motiv2026",
            })
            statuses.append(response.status_code)
        self.assertEqual(statuses[:10], [401] * 10)
        self.assertEqual(statuses[10:], [429] * 25)
        self.assertEqual(self.requests, [("POST", "/oauth/token")] * 10)

    async def test_source_limit_cannot_be_bypassed_with_forwarded_headers(self):
        self.deny_login = True
        statuses = []
        for index in range(35):
            response = await self.client.post("/oauth/token", data={
                "grant_type": "password", "username": f"9{index:09}", "password": "motiv2026",
            }, headers={"X-Forwarded-For": f"192.0.2.{index}"})
            statuses.append(response.status_code)
        self.assertEqual(statuses[:30], [401] * 30)
        self.assertEqual(statuses[30:], [429] * 5)
        self.assertEqual(len(self.requests), 30)

    async def test_total_login_limit_also_covers_different_sources(self):
        self.deny_login = True
        statuses = []
        for index in range(125):
            transport = httpx.ASGITransport(app=self.app, client=(f"192.0.2.{index + 1}", 1000))
            async with httpx.AsyncClient(base_url="http://test", transport=transport) as client:
                response = await client.post("/oauth/token", data={
                    "grant_type": "password", "username": f"9{index:09}", "password": "motiv2026",
                })
                statuses.append(response.status_code)
        self.assertEqual(statuses[:120], [401] * 120)
        self.assertEqual(statuses[120:], [429] * 5)
        self.assertEqual(len(self.requests), 120)

    async def test_subscriber_login_limit_expires_without_affecting_other_subscriber(self):
        now = [0]
        self.app.state.limits.clock = lambda: now[0]
        for _ in range(10):
            await login(self.client, "9000000001")
        blocked = await self.client.post("/oauth/token", data={
            "grant_type": "password", "username": "9000000001", "password": "motiv2026",
        })
        self.assertEqual(blocked.status_code, 429)
        await login(self.client, "9000000002")
        now[0] = 301
        await login(self.client, "9000000001")

    async def test_malformed_login_form_does_not_reach_upstream(self):
        for body in ("&".join(f"field{i}=x" for i in range(9)),
                     "grant_type=password&username=9000000001&password=x&password=y"):
            response = await self.client.post("/oauth/token", content=body)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.requests, [])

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

    def test_kb_search_rewrites_requests_and_keeps_international_calls_distinct(self):
        knowledge = KnowledgeExtension()
        for topic, prompt in (
            ("tethering", "Что нажать, чтобы на планшете открывался интернет со смартфона?"),
            ("tethering", "Как зайти на сайт с ноута через айфон?"),
            ("rollover", "Минуты, которые я не использовал, сохранятся на новый период?"),
            ("international_call", "Позвоню из России на иностранный номер, сколько это будет стоить?"),
            ("roaming_call", "Сколько возьмут, если я нахожусь за границей и позвоню в Россию?"),
        ):
            with self.subTest(topic=topic):
                results = knowledge.search_top(prompt, SVERDLOVSK, precise=True)
                self.assertEqual(kb_title(results[0]["title"]), kb_title(KB_TOPICS[topic][1]))
                self.assertLessEqual(len(results), 3)
                self.assertEqual(knowledge.search_top(prompt, "курганская область", precise=True), [])
        for prompt in (
            "Как раздать Wi-Fi с компьютера на смартфон?",
            "Можно оформить перенос остатков на вторую сим?",
            "Как передать фотографии с мобильника на компьютер?",
            "Как отправить файл через интернет с телефона на ноутбук?",
            "Могу ли поделиться оставшимися гигабайтами с другом?",
            "Звоню из России человеку за границей на его российский номер. Какой тариф звонка?",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(knowledge.search_top(prompt, SVERDLOVSK, precise=True), [])

    async def test_chat_answers_rewritten_kb_topics_with_source_and_limits(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.kb_results = []
        self.expected_kb_q = "Как я могу настроить телефон в качестве модема?"
        headers = await login(self.client, "9000000001")
        for prompt, expected, source in (
            ("Как открыть интернет на ПК через мобильник?", "Режим модема", "support#faq-category-9"),
            ("У меня остались минуты. Сгорят ли они к следующему месяцу?", "своевременном списании", "services/perenos-ostatkov"),
            ("Сколько будет стоить звонок из России в другую страну?", "международной связи", "services/mn-svyaz"),
            ("Я сейчас в другой стране и хочу позвонить домой. Сколько возьмут?", "условия роуминга", "support#faq-category-12"),
        ):
            with self.subTest(prompt=prompt):
                response = await self.client.post("/chat", headers=headers, json={"message": prompt})
                response.raise_for_status()
                events = decode_events(response)
                self.assertEqual([event["type"] for event in events], ["status", "message"])
                self.assertIn(expected, events[1]["text"])
                self.assertIn(source, events[1]["text"])
                if "Сколько" in prompt:
                    self.assertIn("подтвердить нельзя", events[1]["text"])

    async def test_chat_uses_hotspot_facts_and_switches_to_incoming_calls(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.kb_results = []
        self.expected_kb_q = "Как я могу настроить телефон в качестве модема?"
        headers = await login(self.client, "9000000001")

        async def answer(prompt):
            response = await self.client.post("/chat", headers=headers, json={"message": prompt})
            response.raise_for_status()
            events = decode_events(response)
            self.assertEqual([event["type"] for event in events], ["status", "message"])
            return events[1]["text"]

        self.assertIn("Режим модема", await answer("Можно выйти в интернет на компьютере через мой смартфон?"))
        self.assertIn("уже подключено", await answer("Компьютер подключен к точке доступа, но интернета нет"))
        result = await answer("На телефоне интернет работает")
        self.assertIn("На телефоне мобильный интернет работает", result)
        self.assertIn("подключено к точке доступа", result)
        self.assertIn("забудьте эту сеть", result)
        self.assertIn("входящие звонки", await answer("До меня не могут дозвониться"))

        headers = await login(self.client, "9000000004")
        self.assertIn("звонки", await answer("Связь у меня не работает"))
        self.assertEqual(self.app.state.metrics[-1]["calls"], [])
        self.assertIn("не могут дозвониться", await answer("Интернет снова работает"))
        result = await answer("Входящие вызовы не проходят")
        self.assertIn("входящие звонки", result)
        self.assertIn("с разных номеров", result)
        self.assertNotIn("APN", result)
        self.assertEqual(self.app.state.metrics[-1]["reads"], ["profile"])

    def test_hotspot_uses_phone_browsing_as_evidence_only_when_it_works(self):
        context = ("режим модема", HotspotFacts(connected_without_access=True), "")
        route, facts = support_update("Страницы на смартфоне загружаются через мобильные данные", *context)
        self.assertEqual(route, "hotspot_support")
        self.assertTrue(facts.phone_online)
        self.assertIsNone(support_update("Страницы через мобильные данные на смартфоне не загружаются", *context)[0])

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

    async def test_tethering_does_not_render_unrelated_upstream_help(self):
        self.app.state.stand.knowledge = KnowledgeExtension()
        self.expected_kb_q = "Как я могу настроить телефон в качестве модема?"
        self.kb_results = [{"title": "Две SIM", "text": "Сведения о двух SIM и радиомодуле."}]
        headers = await login(self.client, "9000000001")
        query = "Как раздать мобильный интернет на ноутбук с телефона?"
        response = await self.client.post("/chat", headers=headers, json={"message": query})
        answer = decode_events(response)[1]["text"]
        self.assertIn("Режим модема", answer)
        self.assertIn("Справка Android", answer)
        self.assertNotIn("радиомодуле", answer)
        self.assertEqual(self.app.state.metrics[-1]["reads"], ["kb/search"])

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
        self.assertIn("Интернетом в роуминге", result["related"][0]["text"])
        self.assertLessEqual(len(result["related"][0]["text"]), 800)
        simple = self.app.state.stand.knowledge.search("Как раздать вайфай?", "свердловская область", precise=True)
        self.assertNotIn("related", simple)
