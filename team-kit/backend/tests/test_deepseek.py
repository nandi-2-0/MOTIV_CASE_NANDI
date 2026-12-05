import json
import os
import unittest
from unittest.mock import patch

import httpx

from backend.deepseek import CALL_LIMIT, DeepSeekTrial
from backend.main import create_app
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

    async def test_vague_request_does_not_trigger_model_guessed_diagnosis(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("diagnose"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            response = await client.post("/chat", headers=headers, json={"message": "С утра ещё было, а теперь нет. Что мне делать?"})
            events = decode_events(response)
            self.assertIn("Что именно не работает", events[1]["text"])
            self.assertEqual(app.state.metrics[-1]["reads"], [])

    async def test_human_handoff_does_not_repeat_confirmation_from_an_ungrounded_refund(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("refund", "operator"))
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
                             {"message": "Сколько у меня кэша?", "previous_intents": ["balance"]})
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

    async def test_provider_mistaking_purchase_for_balance_cannot_erase_the_request(self):
        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(
            lambda request: mocked_response(classification("packs"))
        ))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000004")
            for prompt, expected in (
                ("Накинь трёшку гигов, я уже согласен на 230 рублей", True),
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
            events = decode_events(await client.post("/chat", headers=headers, json={"message": "Где мои деньги?"}))
            self.assertEqual(trial.attempted, 1)
            self.assertFalse(any(event["type"] == "handoff" for event in events))
            events = decode_events(await client.post("/chat", headers=headers, json={
                "message": "Оператор не нужен. Сам разберусь.",
            }))
            self.assertFalse(any(event["type"] == "handoff" for event in events))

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

    async def test_paid_output_can_miss_diagnosis_and_roaming_followup_stays_grounded(self):
        def provider(request):
            user = json.loads(json.loads(request.content)["messages"][1]["content"])
            if user["message"] == "Как работает роуминг?":
                return mocked_response({**classification("kb"), "kb_query": "роуминг"})
            return mocked_response(classification("packs"))

        trial = DeepSeekTrial("synthetic-test-key", transport=httpx.MockTransport(provider))
        app = create_app(demo=True, trial=trial)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000008")
            prompt = "Мобила перестала грузить. Если гигов ноль — докинь 3 ГБ, а если они есть — скажи сколько"
            events = decode_events(await client.post("/chat", headers=headers, json={"message": prompt}))
            self.assertEqual(app.state.metrics[-1]["reason"], 8)
            self.assertTrue(any("Осталось 5,25 ГБ" in event.get("text", "") for event in events))
            self.assertFalse(any(b["kind"] == "service" for e in events for b in e.get("buttons", [])))
            await client.post("/chat", headers=headers, json={"message": "Как работает роуминг?"})
            events = decode_events(await client.post("/chat", headers=headers, json={
                "message": "А в Турции? И сколько с меня возьмут там за гиг?",
            }))
            self.assertIn("нет подтверждённой стоимости", events[1]["text"])
            self.assertEqual(trial.attempted, 2)
