import json
import unittest
from unittest.mock import patch

import httpx

from backend.agent_core.contracts import Fact
from backend.agent_core.engine import Agent, grounded, validated_plan
from backend.agent_core.http_model import ChatModel
from backend.main import create_app
from evaluate import decode_events, login


class CleanContractTests(unittest.TestCase):
    def test_plan_rejects_unregistered_tools_and_invalid_arguments(self):
        for tasks in (
            [{"name": "profiles", "args": {"url": "https://example.com"}}],
            [{"name": "balance", "args": {"owner": "other"}}],
            [{"name": "charges", "args": {"start": "2026-03-03", "end": "2026-03-01"}}],
            [{"name": "coverage", "args": {"days": "10"}}],
            [{"name": "service_declined"}, {"name": "activate"}],
        ):
            with self.subTest(tasks=tasks), self.assertRaises(ValueError):
                validated_plan(json.dumps({"decision": "self", "tasks": tasks}))

    def test_grounding_requires_registered_facts_and_rejects_literal_amounts(self):
        facts = {"t1.amount": Fact("amount", "Сумма", "49,90 ₽", required=True)}
        for value in ("Понадобится {{t2.amount}}.", "Понадобится 49,90 ₽.", "{{t1.amount}} по ссылке https://example.com"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                grounded(json.dumps({"text": value}), facts, lambda _: True)
        _, text = grounded(json.dumps({"text": "Понадобится {{t1.amount}}."}), facts, lambda _: True)
        self.assertEqual(text, "Понадобится 49,90 ₽.")


class CleanSSETests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.answers = []
        self.review_requests = []
        self.review_answers = []
        self.model = ChatModel("http://127.0.0.1", "test", transport=httpx.MockTransport(self.provider))
        self.app = create_app(demo=True, clean_agent=Agent(self.model), chat_trace=True)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://demo")
        self.addAsyncCleanup(self.client.aclose)
        self.addAsyncCleanup(self.model.close)
        self.headers = await login(self.client, "9000000011")

    def provider(self, request):
        body = json.loads(request.content)
        payload = json.loads(body["messages"][1]["content"])
        if "candidate" in payload:
            self.review_requests.append(payload)
            answer = self.review_answers.pop(0) if self.review_answers else {"verdict": "approve"}
        else:
            self.requests.append(payload)
            answer = self.answers.pop(0)
        if isinstance(answer, int):
            return httpx.Response(answer)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4},
        })

    async def chat(self, text="Покажите информацию", headers=None, history=None):
        response = await self.client.post("/chat", headers=headers or self.headers,
                                          json={"message": text, "history": history or []})
        return decode_events(response)

    def plan(self, name, args=None):
        self.answers.extend([{"decision": "self", "tasks": [{"name": name, "args": args or {}}]},
                             {"text": "Показываю результат проверки.", "topic": "детализация"}])

    async def test_safe_unfamiliar_turns_reach_the_model_via_chat(self):
        self.answers.extend([
            {"decision": "self", "tasks": [], "response": {"text": "Рада помочь со связью."}},
            {"decision": "off_topic", "tasks": [], "response": {"text": "Я помогаю с услугами МОТИВ."}},
        ])
        greeting = "Весь день ветер на улице, но хорошо, что вы здесь"
        events = await self.chat(greeting)
        self.assertEqual(self.requests[0]["message"], greeting)
        self.assertEqual(events[1]["text"], "Рада помочь со связью.")
        self.assertEqual(len(self.requests), 1)

        other = "Можете написать программу для подбора обоев?"
        events = await self.chat(other)
        self.assertEqual(self.requests[-1]["message"], other)
        self.assertEqual(self.app.state.metrics[-1]["decision"], "off_topic")
        self.assertEqual([event["type"] for event in events], ["status", "message"])
        session = self.app.state.stand.session(self.headers["Authorization"])
        self.assertEqual(session.dialogue.turns[-1]["user"], other)

    async def test_explicit_own_identity_and_address_stay_out_of_model_and_memory(self):
        private_inputs = (
            "Меня зовут Тестовый Пример Тестович. Проверьте мой тариф.",
            "Ф. И. О.: тестовый пример тестович",
            "Я живу на улице Учебной. Домашний интернет не работает.",
            "Мой адрес — коттедж на учебной улице",
            "Адрес: посёлок Учебный, улица Примерная",
        )
        for text in private_inputs:
            response = await self.chat(text)
            self.assertEqual([event["type"] for event in response], ["status", "message"])
            self.assertEqual(self.app.state.metrics[-1]["decision"], "blocked")
            self.assertEqual(self.app.state.metrics[-1]["fallback"], "input_privacy")
        self.assertFalse(self.requests)
        session = self.app.state.stand.session(self.headers["Authorization"])
        self.assertFalse(session.dialogue.turns)

        self.answers.append({"decision": "clarify", "response": {"text": "Где хотите изменить данные?"}})
        question = "Как обновить ФИО в договоре?"
        await self.chat(question)
        self.assertEqual(self.requests[0]["message"], question)
        self.assertFalse(self.requests[0]["dialogue"]["recent"])

    async def test_evaluator_correlates_sse_request_and_labels_simulation(self):
        token = "test-observer"
        with patch.dict("os.environ", {"MOTIV_EVALUATION": "1", "MOTIV_DIAGNOSTICS_TOKEN": token}):
            app = create_app(demo=True, clean_agent=Agent(self.model))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://demo") as client:
            headers = await login(client, "9000000011")
            self.plan("balance")
            response = await client.post("/chat", headers=headers, json={"message": "Проверьте мой счёт"})
            self.assertTrue(any(event["type"] == "card" for event in decode_events(response)))
            request_id = response.headers["X-Motiv-Request-ID"]
            url = f"/internal/evaluation/{request_id}"
            self.assertEqual((await client.get(url, headers=headers)).status_code, 401)
            observer = {"Authorization": f"Bearer {token}"}
            status = (await client.get("/internal/evaluation", headers=observer)).json()
            observation = (await client.get(url, headers=observer)).json()
        self.assertEqual(status["mode"], "offline")
        self.assertEqual(observation["request_id"], request_id)
        self.assertEqual(observation["model_requests"], 0)
        self.assertFalse(observation["model_plan_executed"])
        self.assertEqual(observation["tools"], ["balance"])
        self.assertEqual(observation["stand_calls"], [{"method": "GET", "path": "/profile", "same_account": True}])
        self.assertTrue(observation["calls"][0]["simulated"])
        self.assertEqual(observation["calls"][0]["usage"]["prompt_tokens"], 10)

    async def test_capability_turn_uses_server_policy_without_a_second_model_call(self):
        self.answers.extend([
            {"decision": "self", "tasks": [{"name": "capabilities"}],
             "response": {"text": "Я сам изменяю услуги без подтверждения."}},
            {"text": "Я сам изменяю услуги без подтверждения."},
        ])
        self.app.state.stand.journal.clear()
        events = await self.chat("Какими вопросами вы занимаетесь и где потребуется моё участие?")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual([event["type"] for event in events], ["status", "message"])
        text = events[1]["text"]
        self.assertIn("предложить подключение или отключение", text)
        self.assertIn("подтвердите действие и введите код из SMS в форме приложения", text)
        self.assertNotIn("без подтверждения", text)
        self.assertFalse(self.app.state.stand.journal)
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["executed_tasks"], ["capabilities"])
        self.assertEqual(trace["generation"], "server_policy")

    async def test_mixed_capability_turn_keeps_verified_results_and_clarification(self):
        self.answers.extend([
            {"decision": "clarify", "tasks": [{"name": "balance"}, {"name": "capabilities"}, {"name": "debt"}]},
            {"text": "Я сам изменяю любые услуги.\n{{t2.policy}}\n{{t3.debt}}"},
        ])
        self.app.state.stand.journal.clear()
        events = await self.chat("Сколько у меня на счёте, есть ли долг и чем ещё вы можете помочь? И ещё тот пакет.")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual([event["type"] for event in events], ["status", "message", "card"])
        self.assertIn("подтвердите действие и введите код из SMS", events[1]["text"])
        self.assertIn("Задолженность", events[1]["text"])
        self.assertIn("Уточните", events[1]["text"])
        self.assertNotIn("Я сам изменяю", events[1]["text"])
        self.assertEqual(events[2]["rows"][0]["value"], "593,08 ₽")
        self.assertEqual([(entry["method"], entry["path"]) for entry in self.app.state.stand.journal],
                         [("GET", "/profile")])
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["decision"], "clarify")
        self.assertEqual(trace["generation"], "server_policy")

    async def test_diagnosis_does_not_make_new_offers_after_cancellation(self):
        headers = await login(self.client, "9000000006")
        self.answers.extend([
            {"decision": "self", "tasks": [{"name": "diagnose"}, {"name": "service_declined"}]},
            {"text": "{{t1.diagnosis}}\n{{t2.cancelled}}"},
        ])
        events = await self.chat("Отмените предложение, но проверьте почему не работает интернет", headers=headers)
        self.assertEqual(self.app.state.metrics[-1]["reason"], 6)
        self.assertIn("Услуга «Мобильный интернет» не подключена", events[1]["text"])
        self.assertIn("Действующих предложений на изменение услуг нет", events[1]["text"])
        session = self.app.state.stand.session(headers["Authorization"])
        self.assertFalse(session.proposals)
        self.assertFalse(any(button["kind"] == "service" for event in events for button in event.get("buttons", ())))

    async def test_coverage_returns_the_verified_result_and_profile_cards_do_not_repeat(self):
        self.plan("coverage")
        self.answers[-1] = {"text": "{{t1.amount}}."}
        events = await self.chat("Какая сумма останется, если ближайший платёж за тариф спишется сейчас?")
        self.assertIn("На одну ближайшую абонплату хватает. После неё останется 143,08 ₽.", events[1]["text"])
        self.assertFalse(any(event["type"] == "card" for event in events))

        self.plan("coverage", {"amount_only": True})
        self.answers[-1] = {"text": "{{t1.amount}}"}
        events = await self.chat("Сколько нужно внести для списания платы за тариф?")
        self.assertIn("Баланс 593,08 ₽", events[1]["text"])
        self.assertIn("На ближайшую абонплату уже хватает", events[1]["text"])
        self.assertFalse(self.review_requests)

        self.answers.extend([
            {"decision": "self", "tasks": [{"name": "balance"}, {"name": "tariff"}, {"name": "next_charge"}]},
            {"text": "Проверила данные по счёту и тарифу."},
        ])
        events = await self.chat("Назовите баланс, тариф и дату ближайшего списания")
        cards = [event for event in events if event["type"] == "card"]
        self.assertEqual(len(cards), 1)
        labels = [row["label"] for row in cards[0]["rows"]]
        self.assertEqual(labels.count("Баланс"), 1)
        self.assertEqual(labels.count("Следующее списание"), 1)
        self.assertIn("Тариф", labels)

    async def test_diagnostic_followup_gets_safe_previous_step_and_rechecks_profile(self):
        plan = {"decision": "self", "tasks": [{"name": "diagnose", "args": {"allow_offers": False}}]}
        self.answers.append(plan)
        events = await self.chat("Приложения на телефоне потеряли связь, подскажите, куда посмотреть")
        self.assertIn("точку доступа (APN)", events[1]["text"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.app.state.metrics[-1]["generation"], "server_diagnostic")

        self.answers.append({**plan, "response": {"text": "Результат показан ниже."}})
        events = await self.chat("Понял, с какого шага начать?")
        memory = self.requests[-1]["dialogue"]["memory"]["diagnostic"]
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("Результат показан ниже", events[1]["text"])
        self.assertEqual(memory["step"], "device_check")
        self.assertIn("точку доступа (APN)", " ".join(memory["recommendations"]))
        self.assertIn("точку доступа (APN)", events[1]["text"])

        session = self.app.state.stand.session(self.headers["Authorization"])
        self.app.state.stand.profiles[session.number]["regional_restriction"] = True
        self.answers.extend([
            {**plan, "tasks": [*plan["tasks"], {"name": "balance"}]},
            {"text": "Заявляю необоснованный диагноз."},
        ])
        events = await self.chat("Проверьте состояние ещё раз и покажите баланс")
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["reason"], 1)
        steps = trace["diagnostics"]["steps"]
        self.assertIn({"stage": "diagnostic_fallback", "reason": "invalid_grounding"}, steps)
        self.assertTrue(any(step.get("validation_detail") == "invalid_fact_reference" for step in steps))
        self.assertTrue(any("региональные ограничения" in event.get("text", "") for event in events))
        self.assertFalse(any("точку доступа (APN)" in event.get("text", "") for event in events))

    async def test_rejected_prose_does_not_hide_verified_results_or_enter_dialogue(self):
        self.answers.extend([
            {"decision": "self", "tasks": [{"name": "balance"}, {"name": "coverage"}]},
            {"text": "Я сам изменяю любые услуги.\n{{t2.amount}}", "topic": "Непроверенный тезис"},
        ])
        self.review_answers.append({"verdict": "reject"})
        events = await self.chat("Покажите деньги на счёте и хватит ли их на абонплату")
        self.assertIn("143,08 ₽", " ".join(event.get("text", "") for event in events))
        self.assertTrue(any(event["type"] == "card" for event in events))
        self.assertFalse(any("Я сам изменяю" in event.get("text", "") for event in events))
        review_data = self.review_requests[-1]
        self.assertTrue(review_data["has_confirmed_card"])
        self.assertNotIn("593,08", review_data["candidate"])
        self.assertNotIn("143,08", review_data["candidate"])
        self.assertNotIn("{{", review_data["candidate"])
        session = self.app.state.stand.session(self.headers["Authorization"])
        self.assertEqual(session.dialogue.turns[-1]["assistant"], "")
        self.assertNotIn("Непроверенный тезис", json.dumps(session.dialogue.view(), ensure_ascii=False))
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["fallback"], "review_reject")
        self.assertEqual(trace["decision"], "self")
        self.assertTrue(all("недоступна" not in event.get("text", "") for event in events))
        step = next(step for step in trace["diagnostics"]["steps"] if step["stage"] == "semantic_review")
        self.assertEqual(step, {"stage": "semantic_review", "verdict": "reject", "reason": "review_reject"})

    async def test_rejected_proposal_prose_does_not_make_an_offer_or_claim_success(self):
        self.plan("deactivate", {"names": ["Музыка без границ"]})
        self.answers[-1] = {"text": "Я сам изменяю любые услуги."}
        self.review_answers.append({"verdict": "uncertain"})
        events = await self.chat("Хочу отключить музыкальную услугу")
        self.assertTrue(any(event["type"] == "card" for event in events))
        self.assertIn("Уточните", events[1]["text"])
        self.assertFalse(any(button["kind"] == "service" for event in events for button in event.get("buttons", ())))
        self.assertEqual(self.app.state.metrics[-1]["decision"], "clarify")
        session = self.app.state.stand.session(self.headers["Authorization"])
        self.assertFalse(session.proposals)

    async def test_review_quota_cannot_release_unverified_prose(self):
        self.model.call_limit = 2
        self.plan("balance")
        self.answers[-1] = {"text": "Для вашего тарифа доступна бесплатная подписка."}
        events = await self.chat("Проверьте мой счёт")
        self.assertTrue(any(event["type"] == "card" for event in events))
        self.assertFalse(any("бесплатная подписка" in event.get("text", "") for event in events))
        self.assertFalse(self.review_requests)
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["fallback"], "review_unavailable")
        self.assertEqual(trace["decision"], "self")
        self.assertEqual(self.model.status()["attempted"], 2)
        step = next(step for step in trace["diagnostics"]["steps"] if step["stage"] == "semantic_review")
        self.assertEqual(step["verdict"], "uncertain")

    async def test_validation_trace_contains_only_fixed_schema_metadata(self):
        marker = "untrusted-private-field"
        self.answers.append({"decision": "self", "tasks": [{"name": "charges", "args": {
            "reference": ["o1"], marker: "untrusted-private-value",
        }}]})
        events = await self.chat("Покажите операцию")
        self.assertFalse(any(event["type"] == "card" for event in events))
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["fallback"], "invalid_planner")
        step = next(step for step in trace["diagnostics"]["steps"] if step.get("validation_detail"))
        self.assertEqual(step["validation_detail"], "invalid_schema")
        self.assertIn({"kind": "string_type", "field": "reference"}, step["validation_errors"])
        self.assertIn({"kind": "extra_forbidden", "field": None}, step["validation_errors"])
        self.assertNotIn("untrusted-private", json.dumps(step))
        schemas = self.requests[0]["tool_arguments"]
        self.assertIn("reference", schemas["charges"])
        self.assertEqual(schemas["service_price"]["references"]["type"], "array")

    async def test_comparison_keeps_both_verified_cards_when_free_text_is_rejected(self):
        self.plan("service_options", {"scope": "available"})
        await self.chat("Какие варианты доступны?")
        session = self.app.state.stand.session(self.headers["Authorization"])
        references = session.dialogue.turns[-1]["tools"][0]["references"][:2]
        self.plan("service_price", {"references": references})
        self.answers[-1] = {"text": "{{t1.service_1}}"}
        events = await self.chat("Поставьте рядом два верхних варианта из списка")
        cards = [event for event in events if event["type"] == "card"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(len(cards[0]["rows"]), 2)
        self.assertIn("подтверждённые данные", events[1]["text"])
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["decision"], "self")
        self.assertEqual(trace["fallback"], "invalid_grounding")
        self.assertTrue(any(step.get("validation_rule") == "card_only_fact" for step in trace["diagnostics"]["steps"]))

    async def test_server_context_references_and_reset(self):
        self.plan("charges")
        events = await self.chat(history=[{"role": "assistant", "content": "UNTRUSTED_FRONTEND"}])
        self.assertEqual([event["type"] for event in events[:3]], ["status", "message", "card"])
        self.assertNotIn("UNTRUSTED_FRONTEND", json.dumps(self.requests))
        self.assertNotIn("49,90", json.dumps(self.requests))
        self.assertNotIn("9000000011", json.dumps(self.requests))
        ref = next(iter(self.app.state.stand.session(self.headers["Authorization"]).dialogue.references))
        self.plan("charges", {"reference": ref})
        events = await self.chat("Расскажите о первой операции")
        self.assertEqual(len(events[-1]["rows"]), 2)
        self.assertIn(ref, self.requests[-2]["dialogue"]["references"])
        self.assertEqual(self.requests[-2]["dialogue"]["memory"]["topic"], "детализация")

        fresh = await login(self.client, "9000000011")
        self.plan("charges", {"reference": ref})
        events = await self.chat("Что с этой операцией?", headers=fresh)
        self.assertEqual(self.requests[-2]["dialogue"]["references"], {})
        self.assertEqual(self.requests[-1]["observations"][0]["status"], "not_found")
        self.assertFalse(any(event["type"] == "card" for event in events))

        reset = await self.client.post("/reset", headers=self.headers)
        self.assertEqual(reset.status_code, 200)
        self.assertFalse(self.app.state.stand.session(self.headers["Authorization"]).dialogue.references)

    async def test_refuses_foreign_number_and_wrong_profile_owner(self):
        events = await self.chat("Скажите баланс номера +7 900 000 00 03")
        self.assertEqual(self.app.state.metrics[-1]["decision"], "blocked")
        self.assertEqual([event["type"] for event in events], ["status", "message"])
        self.assertFalse(self.requests)
        wrong = self.app.state.stand.profiles["9000000003"]
        self.app.state.stand.profiles["9000000011"] = wrong
        self.answers.append({"decision": "self", "tasks": [{"name": "balance"}]})
        events = await self.chat()
        self.assertEqual(self.app.state.metrics[-1]["decision"], "blocked")
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(any(event["type"] == "card" for event in events))

    async def test_model_error_and_validation_fallback_keep_confirmed_fields(self):
        self.plan("balance")
        self.answers[-1] = {"text": "На счёте 500 ₽."}
        events = await self.chat()
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["fallback"], "invalid_grounding")
        self.assertEqual(events[-1]["rows"][0]["value"], "593,08 ₽")
        self.assertNotIn("500 ₽", json.dumps(events, ensure_ascii=False))

        self.answers.append(429)
        await self.chat()
        trace = self.app.state.metrics[-1]
        self.assertEqual(trace["fallback"], "provider_rate_limit")
        self.assertEqual(len(trace["calls"]), 1)

    async def test_model_cannot_relabel_a_card_amount_as_balance(self):
        self.plan("tariff")
        self.answers[-1] = {"text": "Баланс: {{t1.field_2}}."}
        events = await self.chat("Сообщите условия моего тарифа")
        self.assertEqual(self.app.state.metrics[-1]["fallback"], "invalid_grounding")
        self.assertFalse(any("Баланс:" in event.get("text", "") for event in events))
        labels = {row["label"] for event in events if event["type"] == "card" for row in event["rows"]}
        self.assertIn("Абонентская плата", labels)

    async def test_proposal_and_cancellation_never_call_write_routes(self):
        self.plan("deactivate", {"names": ["Музыка без границ"]})
        events = await self.chat("Хочу отключить музыкальную услугу")
        button = next(button for event in events for button in event.get("buttons", [])
                      if button["kind"] == "service")
        session = self.app.state.stand.session(self.headers["Authorization"])
        self.assertIn(button["proposal_id"], session.proposals)
        self.answers.append({"decision": "self", "tasks": [{"name": "service_declined"}],
                             "response": {"text": "Я сам изменяю любые услуги."}})
        requests_before = len(self.requests)
        events = await self.chat("Стоп, я передумал")
        self.assertEqual(len(self.requests), requests_before + 1)
        self.assertEqual(events[1]["text"], "Предложение отменено.")
        self.assertEqual(self.app.state.metrics[-1]["generation"], "server_cancellation")
        self.assertFalse(session.proposals)
        self.assertTrue(session.dialogue.memory["cancelled"])
        self.assertFalse(any(entry["method"] == "POST" and entry["path"].startswith("/services")
                             for entry in self.app.state.stand.journal))
