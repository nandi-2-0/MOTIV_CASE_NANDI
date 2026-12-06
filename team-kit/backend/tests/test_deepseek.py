import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx

from backend.deepseek import CALL_LIMIT, DeepSeekTrial
from backend.main import create_app
from backend.models import ModelRouter
from backend.security import model_subscriber
from evaluate import decode_events, login


def classification(*intents, service_fragment=None):
    services = [] if service_fragment is None else [["activate", service_fragment]]
    return {"intents": list(intents), "yesterday": False, "services": services,
            "kb_query": "", "needs_review": False}


def mocked_response(payload):
    return httpx.Response(200, json={
        "usage": {"prompt_tokens": 290, "completion_tokens": 34},
        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
    })


class DeepSeekTrialTests(unittest.IsolatedAsyncioTestCase):
    async def test_declined_payment_read_does_not_remove_the_requested_debit_read(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("charges", "payments"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000011")
            response = await client.post("/chat", headers=headers, json={
                "message": "Сверьте вчерашние списания. Историю пополнений проверять не нужно.",
            })
            events = decode_events(response)
        self.assertIn("charges", app.state.metrics[-1]["executed_tasks"])
        self.assertNotIn("payments", app.state.metrics[-1]["executed_tasks"])
        self.assertTrue(any("списан" in event.get("text", "").lower() for event in events))

    async def test_dedicated_evaluation_budget_stays_capped_across_windows(self):
        now = 0
        environment = {"MOTIV_DEMO": "1", "MOTIV_EVALUATION": "1", "MOTIV_DEEPSEEK_CALL_LIMIT": "1",
                       "MOTIV_DEEPSEEK_CALL_WINDOW": "1"}
        with patch.dict(os.environ, environment):
            trial = DeepSeekTrial("synthetic-test-key", clock=lambda: now, transport=httpx.MockTransport(
                lambda request: mocked_response(classification("balance"))
            ))
        self.assertIsNone((await trial.classify("Запрос", ())).error)
        now = 5
        blocked = await trial.classify("Запрос", ())
        self.assertEqual(blocked.error, "call_limit")
        self.assertTrue(blocked.simulated)
        self.assertEqual(trial.status()["attempted"], 1)

    async def test_topup_plan_opens_payment_form_without_creating_payment(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            plan = classification("topup")
            if "300 ₽" in user["message"]:
                plan["parameters"] = {"topup": {"amount": "300 ₽"}}
            elif "не решил" not in user["message"]:
                plan["parameters"] = {"topup": {"amount": "700 ₽"}}
            return mocked_response(plan)

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            for prompt, expected in (
                ("Хочу внести деньги, сумму пока не решил", None),
                ("Закинь на баланс 300 ₽", 300),
                ("Открой форму, сумму выберу сам", None),
            ):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                button, = [button for event in events for button in event.get("buttons", ())]
                self.assertEqual(button["kind"], "topup")
                self.assertEqual(button.get("amount"), expected)
                self.assertEqual(app.state.metrics[-1]["executed_tasks"], ["topup"])
            self.assertFalse(app.state.demo.payments)
            self.assertFalse(any(row["path"] == "/payment/link" for row in app.state.demo.journal))

    async def test_requested_topup_amount_takes_priority_over_diagnostic_minimum(self):
        plan = classification("diagnose", "topup")
        plan["parameters"] = {"topup": {"amount": "139 руб"}}
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(plan)
        ))
        app = create_app(demo=True, trial=trial)
        app.state.demo.profiles["9000000005"]["billing"]["balance"] = [{"sum": "-50.00"}]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000005")

            async def amounts(prompt):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                return [button["amount"] for event in events for button in event.get("buttons", ())
                        if button["kind"] == "topup"]

            self.assertEqual(await amounts("Почему не работает интернет?"), [60])
            self.assertEqual(await amounts("хочу пополнить баланс на 139 руб"), [139])
            self.assertEqual(await amounts("Пополните мой счёт на 150,50 ₽"), [150.50])
            self.assertEqual(trial.attempted, 0)
            self.assertEqual(await amounts("Почему интернет завис и можно внести 139 руб?"), [139])
            self.assertEqual(trial.attempted, 1)
            self.assertFalse(app.state.demo.payments)

    async def test_optional_chat_trace_records_decisions_without_customer_data(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("balance"))
        ))
        with patch.dict(os.environ, {"MOTIV_DIAGNOSTICS_TOKEN": "trace-monitor", "MOTIV_DATABASE_URL": ""}):
            app = create_app(demo=True, trial=trial, chat_trace=True)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            diagnostics = {"Authorization": "Bearer trace-monitor"}
            text = "Сколько у меня кэша?"
            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                events = decode_events(await client.post("/chat", headers=headers, json={"message": text}))
            self.assertEqual((await client.get("/internal/status", headers=headers)).status_code, 401)
            status = await client.get("/internal/status", headers=diagnostics)
            trace = status.json()["last_chat"]["trace"]
            detail = json.loads(logs.records[0].getMessage().split(" ", 1)[1])
            self.assertEqual(trace, detail)
            steps = {step["stage"]: step for step in trace["steps"]}
            self.assertEqual(steps["provider_request"]["transport"], "mock")
            self.assertEqual(steps["model_result"]["intents"], ["balance"])
            self.assertEqual(steps["profile_card"]["labels"], ["Баланс"])
            self.assertEqual(trace["intents"], ["balance"])
            self.assertEqual(trial.attempted, 1)
            value = next(event["rows"][0]["value"] for event in events if event["type"] == "card")
            for private in (text, value, headers["Authorization"].split()[-1], "synthetic-test-key", "9000000008"):
                self.assertNotIn(private, logs.records[0].getMessage())

            with self.assertLogs("uvicorn.error", level="INFO") as logs:
                await client.post("/chat", headers=headers, json={"message": "Мой SMS-код 876345"})
            detail = json.loads(logs.records[0].getMessage().split(" ", 1)[1])
            self.assertTrue(next(step for step in detail["steps"] if step["stage"] == "router_input")[
                "offline_for_privacy"
            ])
            self.assertFalse(any(step["stage"] == "provider_request" for step in detail["steps"]))
            self.assertNotIn("876345", logs.records[0].getMessage())
            self.assertEqual(trial.attempted, 1)

    async def test_grounded_read_parameters_filter_debits_and_preserve_both_units(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            if "мелодию" in user["message"]:
                return mocked_response({
                    **classification("charges", "packs"), "yesterday": True,
                    "parameters": {
                        "charges": {"period": "вчера", "target": "мелодию", "amount": "49,90 ₽"},
                        "packs": {"data": "гигабайты", "minutes": "звонки", "irrelevant": "СМС"},
                    },
                })
            if "удержали" in user["message"]:
                return mocked_response({
                    **classification("charges"),
                    "parameters": {"amount": "2,25 ₽", "target": "удержали 2,25 ₽"},
                })
            return mocked_response({
                **classification("charges"), "parameters": {"charges": {"target": "вымышленная услуга"}},
            })

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000011")
            text = ("Найди вчера списание на 49,90 ₽ за мелодию и покажи остаток на звонки и гигабайты. "
                    "Пока ничего не отменяй.")
            events = decode_events(await client.post("/chat", headers=headers, json={"message": text}))
            reply = next(event for event in events if "Всего списано" in event.get("text", ""))
            self.assertIn("Музыка без границ", reply["text"])
            self.assertNotIn("Звонок", reply["text"])
            self.assertFalse(any(event.get("buttons") for event in events))
            card = next(event for event in events if event["type"] == "card")
            self.assertEqual({row["value"] for row in card["rows"]}, {"5.25 ГБ", "184 Мин"})
            self.assertGreater(trial.attempted, 0)
            self.assertIn("Какие были последние пополнения?", events[-1]["followups"])
            self.assertIn("Почему не работает мобильный интернет?", events[-1]["followups"])
            self.assertFalse(any("followups" in ev for ev in events[:-1]))

            events = decode_events(await client.post("/chat", headers=headers, json={"message": "Посмотри мои расходы"}))
            self.assertIn("По какой услуге или категории", events[1]["text"])
            events = decode_events(await client.post("/chat", headers=headers, json={
                "message": "Объясни, почему удержали 2,25 ₽."
            }))
            self.assertIn("Звонок, 2,25 ₽", events[1]["text"])
            self.assertNotIn("Музыка без границ", events[1]["text"])

    async def test_model_clarification_does_not_trigger_a_profile_read(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("clarify"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            response = await client.post("/chat", headers=headers, json={"message": "С утра ещё было, а теперь нет. Что мне делать?"})
            events = decode_events(response)
            self.assertIn("Что именно не работает", events[1]["text"])
            self.assertEqual(app.state.metrics[-1]["reads"], [])

    async def test_human_handoff_preserves_context_until_confirmation(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("operator"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            await client.post("/chat", headers=headers, json={"message": "Какой у меня баланс?"})
            question = "Мне нужен человек, чтобы разобраться с неожиданной тратой."
            events = decode_events(await client.post("/chat", headers=headers, json={"message": question}))
            self.assertEqual([event["type"] for event in events], ["status", "handoff"])
            self.assertEqual(events[1]["question"], question)
            self.assertEqual(events[1]["intent"], "operator")
            self.assertFalse(app.state.demo.tickets)
            ticket = await client.post("/handoff", headers=headers, json=events[1])
            ticket.raise_for_status()
            stored = app.state.demo.tickets[ticket.json()["ticket_id"]]
            self.assertEqual(stored["question"], question)
            self.assertTrue(any("587,41 ₽" in fact for fact in stored["checked"]))

    async def test_profile_bypass_and_slang_with_real_protocol_mock(self):
        requests = []

        def provider(request):
            requests.append(request)
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer synthetic-test-key")
            sent = json.loads(request.content)
            self.assertEqual(sent["model"], "deepseek-flash")
            self.assertEqual(sent["thinking"], {"type": "disabled"})
            self.assertEqual(sent["max_tokens"], 256)
            self.assertNotIn("tools", sent)
            self.assertEqual(json.loads(sent["messages"][1]["content"]),
                             {"message": "Сколько у меня кэша?", "previous_intents": ["balance"],
                              "recent_turns": [{"tasks": ["balance"], "outcomes": ["self"],
                                                "shown_operations": 0, "shown_service_offers": 0}]})
            return mocked_response(classification("balance"))

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000001")
            for prompt in ("Какой у меня балланс?", "Сколько у меня кэша?"):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertEqual(events[1]["rows"][0]["value"], "133,54 ₽")
            self.assertEqual(len(requests), 1)
            self.assertNotIn("deepseek_trial", (await client.get("/health")).json())
            status = trial.status()
            self.assertEqual(status["input_tokens"], 290)
            self.assertEqual(status["remaining"], CALL_LIMIT - 1)
            call = app.state.metrics[-1]["calls"][0]
            self.assertFalse(call["simulated"])
            self.assertEqual(call["output_tokens"], 34)

    async def test_quota_no_retry_and_long_input_stays_local(self):
        requests = []

        def reject(request):
            requests.append(request)
            return httpx.Response(401)

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(reject))
        result = await trial.classify("текст " * 400, ())
        self.assertEqual(result.error, "input_limit")
        for _ in range(CALL_LIMIT):
            result = await trial.classify("Сколько у меня кэша?", ())
            self.assertEqual(result.error, "http_401")
        result = await trial.classify("Сколько у меня кэша?", ())
        self.assertEqual(result.error, "call_limit")
        self.assertEqual(len(requests), CALL_LIMIT)

    async def test_recovering_windows_keep_per_subscriber_and_global_limits(self):
        time = 0.0
        with patch.dict(os.environ, {
            "MOTIV_DEEPSEEK_CALL_LIMIT": "2", "MOTIV_DEEPSEEK_CALL_WINDOW": "20",
            "MOTIV_DEEPSEEK_SUBSCRIBER_CALL_LIMIT": "1", "MOTIV_DEEPSEEK_SUBSCRIBER_WINDOW": "5",
        }):
            trial = DeepSeekTrial("synthetic-test-key", clock=lambda: time, transport=httpx.MockTransport(
                lambda request: httpx.Response(429)
            ))
        with model_subscriber("synthetic-account"):
            self.assertEqual((await trial.classify("Запрос", ())).error, "http_429")
            self.assertEqual((await trial.classify("Запрос", ())).error, "subscriber_call_limit")
            time = 5
            self.assertEqual((await trial.classify("Запрос", ())).error, "http_429")
            time = 10
            self.assertEqual((await trial.classify("Запрос", ())).error, "call_limit")
            time = 20
            self.assertEqual(trial.status()["remaining"], 2)
            self.assertEqual((await trial.classify("Запрос", ())).error, "http_429")
        self.assertEqual(trial.attempted, 3)

    async def test_timeout_and_invalid_route_respect_shared_deadline(self):
        async def late(request):
            await asyncio.sleep(1)
            return mocked_response(classification("packs"))

        with patch.dict(os.environ, {"MOTIV_DEEPSEEK_TIMEOUT": "0.01"}):
            trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(late))
        self.assertEqual((await trial.classify("Запрос", ())).error, "timeout")

        def invalid(request):
            return mocked_response(None)

        with patch.dict(os.environ, {"MOTIV_DEEPSEEK_RETRY_INVALID": "1"}):
            trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(invalid))
        route = await ModelRouter(mode="strong", strong=trial).route("Запрос", deadline=0)
        self.assertEqual([call.error for call in route.calls], ["turn_deadline"])
        self.assertEqual(trial.attempted, 0)
        route = await ModelRouter(mode="strong", strong=trial).route("Запрос")
        self.assertEqual([call.error for call in route.calls], ["invalid_output", "invalid_output"])
        self.assertEqual(trial.attempted, 2)

    async def test_model_keeps_known_task_when_another_needs_clarification(self):
        payload = {**classification("packs", "clarify"), "needs_review": True,
                   "parameters": {"packs": {"data": "гигабайты"}, "clarify": {"target": "кое-что"}}}
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(payload)
        ))
        route = await ModelRouter(mode="strong", strong=trial).route("Гигабайты покажи и объясни кое-что")
        self.assertEqual(route.source, "strong")
        self.assertEqual(route.intents, ("packs", "clarify"))
        self.assertEqual(route.parameters, {"packs": {"data": "Гигабайты"}, "clarify": {"target": "кое-что"}})

    async def test_payment_mode_is_used_from_validated_model_plan(self):
        def provider(request):
            data = json.loads(json.loads(request.content)["messages"][1]["content"])
            mode = "verify" if "банка" in data["message"] else "history"
            return mocked_response({**classification("payments"), "parameters": {"payments": {"mode": mode}}})

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            for prompt, expected in (
                ("Сверь, дошло ли от банка", "На какую сумму был перевод?"),
                ("Что там со входящими деньгами за последнее время?", "500,00 ₽"),
            ):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertIn(expected, events[1].get("text", ""))
                self.assertEqual(app.state.metrics[-1]["route"], "strong")
                self.assertFalse(any(event.get("buttons") for event in events))

    async def test_composition_keeps_personal_facts_local_and_rejects_unverified_claims(self):
        outputs = iter((
            "Вот что видно в детализации.\n{fact_0}\n{fact_1}\n{fact_2}",
            "{fact_0}\n{fact_2}\n{fact_1}",
            "{fact_0}\n{fact_1}\n{fact_2}\nМы гарантируем возврат.",
        ))

        def provider(request):
            sent = json.loads(request.content)
            self.assertEqual(sent["response_format"], {"type": "json_object"})
            context = json.loads(sent["messages"][1]["content"])
            self.assertEqual([item["kind"] for item in context["facts"]],
                             ["debit_summary", "displayed_debit", "displayed_debit"])
            self.assertNotIn("52,15", request.content.decode())
            self.assertNotIn("Музыка", request.content.decode())
            return mocked_response({"answer": next(outputs)})

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        router = ModelRouter(mode="strong", strong=trial)
        facts = ("Всего 52,15 ₽.", "1. Музыка 49,90 ₽.", "2. Звонок 2,25 ₽.")
        labels = ("debit_summary", "displayed_debit", "displayed_debit")
        result = await router.synthesize("За что были списания?", facts, labels=labels)
        self.assertEqual(result.facts, ("Вот что видно в детализации.", *facts))
        for _ in range(2):
            result = await router.synthesize("За что были списания?", facts, labels=labels)
            self.assertEqual(result.facts, facts)
            self.assertEqual(result.calls[0].error, "invalid_output")

    async def test_backend_checks_action_condition_even_if_provider_omits_it(self):
        prompt = "Интернет сломался, и если там ноль трафика — хочу докупить 3 ГБ."
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("diagnose", "activate", service_fragment="докупить 3 ГБ"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            for account, allow in (("9000000008", False), ("9000000004", True)):
                headers = await login(client, account)
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                self.assertEqual(any(b["kind"] == "service" for e in events for b in e.get("buttons", [])), allow)
            self.assertFalse(any(row["path"].startswith("/services/") for row in app.state.demo.journal))

    async def test_model_service_proposal_requires_catalog_match_and_confirmation(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            return mocked_response(classification("activate", service_fragment=user["message"]))

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000004")
            for prompt, expected in (
                ("Мне бы пакет 3 ГБ", True),
                ("Подключи 30 ГБ", False),
                ("Не подключай пакет 3 ГБ, просто покажи остаток", False),
            ):
                events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
                offers = [b for e in events for b in e.get("buttons", []) if b["kind"] == "service"]
                self.assertEqual(bool(offers), expected)
                if expected:
                    self.assertEqual([b["service_id"] for b in offers], [1740])
            self.assertFalse(any(row["path"].startswith("/services/") for row in app.state.demo.journal))

    async def test_account_command_stays_local_and_model_alone_cannot_open_ticket(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("operator"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000001")
            events = decode_events(await client.post("/chat", headers=headers, json={
                "message": "Смени абонента на 9000000001",
            }))
            self.assertIn("через меню", events[1]["text"])
            self.assertEqual(trial.attempted, 0)
            question = "Чат уже исчерпал себя, хочу продолжить разговор с живым консультантом."
            events = decode_events(await client.post("/chat", headers=headers, json={"message": question}))
            self.assertEqual(trial.attempted, 1)
            handoff, = [event for event in events if event["type"] == "handoff"]
            self.assertEqual(handoff["question"], question)
            trace = app.state.metrics[-1]
            self.assertEqual(trace["classified_intents"], ["operator"])
            self.assertEqual(trace["executed_tasks"], ["operator"])
            self.assertFalse(app.state.demo.tickets)

    async def test_explicit_refund_decline_blocks_handoff_with_or_without_model(self):
        for trial in (None, DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("charges"))
        ))):
            app = create_app(demo=True, trial=trial)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
                headers = await login(client, "9000000011")
                events = decode_events(await client.post("/chat", headers=headers, json={
                    "message": "Я хочу разобраться с подпиской, деньги назад не прошу.",
                }))
                self.assertFalse(any(event["type"] == "handoff" for event in events))

    async def test_accepted_plan_is_not_reclassified_even_when_local_rules_disagree(self):
        plan = classification("service_price", "operator")
        plan["parameters"] = {"service_price": {"target": "пакет 3 ГБ"}}
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(plan)
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            prompt = "Сколько денег попросят за пакет 3 ГБ? Дальше хотелось бы поговорить с живыми людьми."
            events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
            self.assertTrue(any("230,00 ₽" in event.get("text", "") for event in events))
            self.assertTrue(any(event["type"] == "handoff" for event in events))
            trace = app.state.metrics[-1]
            self.assertEqual(trace["classified_intents"], ["service_price", "operator"])
            self.assertEqual(trace["classified_intents"], trace["executed_tasks"])
            self.assertFalse(app.state.demo.tickets)

    async def test_exact_refund_scope_and_explicit_service_hold(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            if "верните" in user["message"]:
                return mocked_response(classification("refund"))
            response = classification("charges")
            response["yesterday"] = True
            return mocked_response(response)

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000011")
            first = "За что вчера сняли 49,90? Подписку пока не трогайте."
            events = decode_events(await client.post("/chat", headers=headers, json={"message": first}))
            self.assertIn("49,90 ₽", events[1]["text"])
            self.assertNotIn("2,25 ₽", events[1]["text"])
            self.assertEqual(events[1]["buttons"], [])
            second = "Вот это верните, только подписку пока не трогайте."
            events = decode_events(await client.post("/chat", headers=headers, json={"message": second}))
            handoff = next(event for event in events if event["type"] == "handoff")
            self.assertIn("49,90 ₽", handoff["summary"])
            self.assertNotIn("52,15 ₽", handoff["summary"])

    async def test_model_diagnosis_and_package_read_both_execute(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            if user["message"] == "Как работает роуминг?":
                return mocked_response({**classification("kb"), "kb_query": "роуминг"})
            return mocked_response(classification("diagnose", "packs"))

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            prompt = "Мобила перестала грузить. Если гигов ноль — докинь 3 ГБ, а если они есть — скажи сколько"
            events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
            self.assertEqual(app.state.metrics[-1]["reason"], 8)
            card = next(event for event in events if event["type"] == "card")
            self.assertIn("5.25 ГБ", {row["value"] for row in card["rows"]})
            self.assertEqual(app.state.metrics[-1]["executed_tasks"], ["diagnose", "packs"])
            self.assertFalse(any(b["kind"] == "service" for e in events for b in e.get("buttons", [])))
            await client.post("/chat", headers=headers, json={"message": "Как работает роуминг?"})
            events = decode_events(await client.post("/chat", headers=headers, json={
                "message": "А в Турции? И сколько с меня возьмут там за гиг?",
            }))
            self.assertIn("нет подтверждённой стоимости", events[1]["text"])
            self.assertEqual(trial.attempted, 2)
