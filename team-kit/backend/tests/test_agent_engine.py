import asyncio
import json
import unittest
from datetime import date
from unittest.mock import AsyncMock

import httpx

from backend.agent_core.contracts import Dialogue, Entity, Fact, Plan, ToolResult
from backend.agent_core.engine import Agent, ModelFailure, grounded, validated_plan
from backend.agent_core.http_model import ChatModel


class AgentEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_safe_messages_can_get_direct_model_responses_without_tools(self):
        for decision, request, reply in (
            ("self", "Кажется, вы ещё на связи?",
             "Да, я здесь. Чем могу помочь?"),
            ("clarify", "Мне нужна небольшая помощь",
             "Подскажите, вопрос о счёте, тарифе или работе связи?"),
            ("off_topic", "Объясните мне происхождение слова «корабль»",
             "С этим вопросом я не помогу. Могу подсказать по мобильной связи МОТИВ."),
        ):
            with self.subTest(decision=decision):
                model, tools = AsyncMock(), AsyncMock()
                model.complete.side_effect = [
                    json.dumps({"decision": decision, "response": {"text": reply}}),
                    '{"verdict":"approve"}',
                ]
                result = await Agent(model).run(request, date(2026, 12, 6), Dialogue(), tools,
                                                lambda _: True)
                self.assertEqual((result.decision, result.text), (decision, reply))
                self.assertIsNone(result.fallback)
                self.assertEqual(model.complete.await_count, 2)
                self.assertEqual(model.complete.await_args.args[0], "semantic_review")
                tools.execute.assert_not_awaited()

    async def test_capability_answer_keeps_server_confirmation_policy(self):
        model, tools = AsyncMock(), AsyncMock()
        model.complete.return_value = '{"decision":"self","tasks":[{"name":"capabilities"}]}'
        policy = "Чтобы изменить услугу, подтвердите действие в приложении и введите код из SMS."
        tools.execute.return_value = ToolResult("confirmed", (
            Fact("policy", "Возможности помощника", policy, required=True, standalone=True),
        ))
        result = await Agent(model).run("А что вам вообще разрешено?", date(2026, 12, 6), Dialogue(),
                                        tools, lambda _: True)
        self.assertEqual(result.text, policy)
        self.assertEqual(result.steps[-1]["stage"], "authoritative_policy")
        model.complete.assert_awaited_once()
        tools.execute.assert_awaited_once()

    async def test_bad_capability_policy_cannot_reach_the_generator(self):
        for outcome in (
            ToolResult("unavailable"),
            ToolResult("confirmed", (Fact("policy", "Полномочия", "Неверная политика", required=True),)),
        ):
            with self.subTest(outcome=outcome):
                model, tools = AsyncMock(), AsyncMock()
                model.complete.return_value = '{"decision":"self","tasks":[{"name":"capabilities"}]}'
                tools.execute.return_value = outcome
                result = await Agent(model).run("Расскажите о возможностях", date(2026, 12, 6),
                                                Dialogue(), tools, lambda _: True)
                self.assertEqual(result.fallback, "capability_policy_unavailable")
                self.assertEqual(result.tools, [("capabilities", ToolResult("unavailable"))])
                model.complete.assert_awaited_once()

    async def test_direct_answers_use_grounding(self):
        model, tools = AsyncMock(), AsyncMock()
        model.complete.return_value = '{"decision":"self","response":{"text":"У вас 100 рублей."}}'
        result = await Agent(model).run("А что у меня по счёту?", date(2026, 12, 6), Dialogue(),
                                        tools, lambda _: True)
        self.assertEqual(result.fallback, "invalid_grounding")
        self.assertNotIn("100", result.text)

    async def test_generator_observations_and_memory_keep_meaning_without_account_values(self):
        model, tools = AsyncMock(), AsyncMock()
        day = date(2026, 12, 6)
        dialogue = Dialogue()
        model.complete.side_effect = [
            '{"decision":"clarify","tasks":[{"name":"charges"}]}',
            '{"text":"Всего списано {{t1.total}}. Что уточнить?", "open_question":"Какую операцию?"}',
            '{"verdict":"approve"}',
        ]
        tools.execute.return_value = ToolResult(
            "confirmed", (Fact("total", "Сумма списаний", "492 ₽"),),
            (Entity("o", "private-identifier", "Абонентская плата"),),
        )
        result = await Agent(model).run("Посмотрите списания, пожалуйста", day, dialogue, tools,
                                        lambda _: True)
        self.assertEqual(result.text, "Всего списано 492 ₽. Что уточнить?")
        generation_data = model.complete.await_args_list[1].args[2]
        self.assertEqual(generation_data["observations"][0]["facts"], ["t1.total"])
        self.assertNotIn("492", json.dumps(generation_data))
        dialogue.remember("Посмотрите списания, пожалуйста", result.plan, result.tools, result.draft)
        context = dialogue.view()
        turn = context["recent"][-1]
        self.assertEqual(turn["assistant"], "Всего списано ⟨Сумма списаний⟩. Что уточнить?")
        self.assertEqual(turn["tools"][0]["references"], ["o1"])
        self.assertEqual(context["memory"]["open_question"], "Какую операцию?")
        self.assertNotIn("492", json.dumps(context))
        self.assertNotIn("private-identifier", json.dumps(context))

    def test_direct_response_cannot_bypass_tools(self):
        for plan in (
            {"decision": "self"},
            {"decision": "self", "tasks": [{"name": "balance"}], "response": {"text": "Готово."}},
        ):
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                validated_plan(json.dumps(plan))

    def test_numeric_fields_cannot_be_relabelled_in_free_text(self):
        facts = {
            "t1.fee": Fact("fee", "Абонентская плата", "492 ₽", card_only=True),
            "t2.debt": Fact("debt", "Задолженность", "Задолженность: 80 ₽.", required=True,
                            standalone=True),
        }
        for text in (
            "Ваш баланс {{t1.fee}}.\n{{t2.debt}}",
            "Плата по тарифу: {{t2.debt}}",
            "Деньги перев\u200bедены.\n{{t2.debt}}",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                grounded(json.dumps({"text": text}), facts, lambda _: True)
        _, text = grounded(json.dumps({"text": "Посмотрите расчёт.\n{{t2.debt}}."}), facts,
                           lambda _: True)
        self.assertEqual(text, "Посмотрите расчёт.\nЗадолженность: 80 ₽.")

    async def test_process_call_quota_refuses_requests_before_provider(self):
        requests = []

        def complete(request):
            requests.append(request)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"decision":"clarify"}'}}],
                "usage": {"prompt_tokens": 25, "completion_tokens": 5, "prompt_cache_hit_tokens": 15},
            })

        model = ChatModel("http://127.0.0.1", "test", call_limit=1,
                          transport=httpx.MockTransport(complete))
        self.addAsyncCleanup(model.close)
        calls = []
        await model.complete("planner", "", {}, Plan, float("inf"), calls)
        with self.assertRaisesRegex(ModelFailure, "^quota$"):
            await model.complete("planner", "", {}, Plan, float("inf"), calls)
        self.assertEqual(len(requests), 1)
        self.assertEqual(model.status()["attempted"], 1)
        self.assertEqual(model.status()["call_limit"], 1)
        self.assertEqual(calls[0]["cache_hit_tokens"], 15)

    async def test_timed_out_model_does_not_run_tools_and_next_turn_can_recover(self):
        async def stalled(*_):
            await asyncio.sleep(10)

        model, tools = AsyncMock(), AsyncMock()
        model.complete.side_effect = stalled
        agent = Agent(model, timeout=0.05)
        day, dialogue = date(2026, 12, 6), Dialogue()
        result = await agent.run("Подскажите, пожалуйста", day, dialogue, tools, lambda _: True)
        self.assertEqual(result.fallback, "deadline")
        tools.execute.assert_not_awaited()

        model.complete.side_effect = [
            '{"decision":"clarify","response":{"text":"Что хотите уточнить?"}}',
            '{"verdict":"approve"}',
        ]
        result = await agent.run("Я всё ещё здесь", day, dialogue, tools, lambda _: True)
        self.assertIsNone(result.fallback)
        self.assertEqual(result.text, "Что хотите уточнить?")
