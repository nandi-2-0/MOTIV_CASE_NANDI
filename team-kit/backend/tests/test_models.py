import asyncio
import unittest
from datetime import date

from backend.models import ModelRouter, OfflineStrong


class InvalidProvider(OfflineStrong):
    async def classify(self, message, previous):
        return "Отключена услуга и списано 733,95 ₽"

    async def synthesize(self, message, facts):
        return {"fact_order": [0], "answer": "Абонплата 999 ₽"}


class TimedOutProvider(OfflineStrong):
    async def classify(self, message, previous):
        await asyncio.sleep(10)

    async def synthesize(self, message, facts):
        await asyncio.sleep(10)


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_incoming_only_history_ignores_excluded_debits(self):
        router = ModelRouter()
        route = await router.route("Покажи за вчера только поступления на счёт, без списаний.")
        self.assertEqual(route.intents, ("payments",))

    async def test_connection_cause_and_remaining_data_are_grounded_locally(self):
        router = ModelRouter()
        outage = await router.route("Что блокирует мобильные данные на моём телефоне?")
        allowance = await router.route("Я уже починил браузер. Теперь интересуют оставшиеся гигабайты.")
        self.assertIn("diagnose", outage.intents)
        self.assertEqual(allowance.intents, ("packs",))

    async def test_diagnosis_keeps_only_explicit_balance_requests(self):
        cases = {
            "Блять какого хуя у всех интернет работает а у меня нет, бабки на балансе вроде есть": ("diagnose",),
            "У коллег инет вроде работает, а у меня вообще не грузит. Баланс пополнил утром": ("diagnose",),
            "У всех связь есть, но у меня всё ещё нет. Проверь баланс": ("diagnose", "balance"),
            "Не работает интернет, сколько у меня денег на счёте?": ("diagnose", "balance"),
            "Сколько денег на балансе?": ("balance",),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                result = await ModelRouter().route(text)
                self.assertEqual(result.intents, expected)

    async def test_preserves_multiple_requests_and_service_fragments(self):
        result = await ModelRouter().route(
            "Какой у меня тариф и сколько осталось гигабайт, "
            "отключи 3 ГБ и подключи роуминг. Проверь баланс!"
        )
        self.assertEqual(
            result.intents, ("tariff", "packs", "deactivate", "activate", "balance"),
        )
        self.assertEqual(
            result.service_queries, (("deactivate", "отключи 3 ГБ"), ("activate", "подключи роуминг")),
        )

    async def test_charges_refund_and_off_topic(self):
        model = ModelRouter()
        charges = await model.route("Сколько денег и за что вчера сняли?")
        self.assertEqual(charges.intents, ("charges",))
        self.assertTrue(charges.yesterday)
        refund = await model.route("Верните то, что вчера сняли", charges.intents)
        self.assertEqual(refund.intents, ("refund",))
        self.assertTrue(refund.yesterday)
        mixed = await model.route("Какая завтра погода и почему у меня списали деньги?")
        self.assertEqual(mixed.intents, ("off_topic", "charges"))
        self.assertEqual((await model.route("Посоветуй фильм")).intents, ("off_topic",))
        for phrase in ("скажи хуй", "аргентина манит негра"):
            self.assertEqual((await model.route(phrase, ("charges",))).intents, ("clarify",))
        self.assertEqual((await model.route("Блять, не работает интернет")).intents, ("diagnose",))
        self.assertEqual((await model.route("Почему списали деньги?")).intents, ("charges",))
        self.assertEqual((await model.route("Помогите, пожалуйста")).intents, ("clarify",))

    async def test_follow_up_depends_on_trusted_context(self):
        model = ModelRouter()
        for context, expected in (
            (("tariff",), "next_charge"), (("charges",), "clarify"),
            (("balance",), "clarify"), ((), "clarify"),
        ):
            result = await model.route("А когда следующее?", context)
            self.assertEqual(result.intents, (expected,))
        roaming = await model.route("А в Турции?", ("kb",))
        self.assertEqual(roaming.intents, ("kb",))
        self.assertEqual(roaming.kb_query, "роуминг")
        self.assertEqual((await model.route("Не помогло", ("diagnose",))).intents, ("operator",))

    async def test_cascade_and_strong_produce_comparable_routes(self):
        simple = "Посмотрите мой баланс"
        cascade = await ModelRouter().route(simple)
        strong = await ModelRouter(mode="strong").route(simple)
        self.assertEqual(cascade.intents, strong.intents)
        self.assertEqual([call.provider for call in cascade.calls], ["light"])
        self.assertEqual([call.provider for call in strong.calls], ["strong"])
        complex_request = await ModelRouter().route("Нужна новая сим-карта Мотива")
        self.assertEqual(complex_request.intents, ("operator",))
        self.assertEqual([call.provider for call in complex_request.calls], ["light", "strong"])
        self.assertEqual(complex_request.retries, 0)
        self.assertTrue(all(call.simulated and call.price is None for call in complex_request.calls))

    async def test_malformed_provider_results_fall_back_to_rules(self):
        model = ModelRouter(light=InvalidProvider(), strong=InvalidProvider())
        result = await model.route("Почему списали деньги? Покажите баланс")
        self.assertEqual(result.intents, ("charges", "balance"))
        self.assertEqual(result.source, "fallback")
        self.assertEqual(result.retries, 1)
        self.assertEqual([call.error for call in result.calls], ["invalid_output", "invalid_output"])
        facts = ("Абонплата 237,87 ₽", "Баланс 40,01 ₽")
        synthesis = await model.synthesize("Почему списали деньги? Покажите баланс", facts)
        self.assertEqual(synthesis.facts, facts)
        self.assertEqual(synthesis.source, "fallback")
        self.assertEqual(synthesis.calls[0].error, "invalid_output")

    async def test_provider_timeout_does_not_lose_requests(self):
        model = ModelRouter(light=TimedOutProvider(), timeout=0.01)
        result = await model.route("Не работает интернет и какой у меня тариф?")
        self.assertEqual(result.intents, ("diagnose", "tariff"))
        self.assertEqual([call.error for call in result.calls], ["timeout", None])
        self.assertEqual(result.retries, 1)
        slow_strong = ModelRouter(strong=TimedOutProvider(), timeout=0.01)
        result = await slow_strong.synthesize("Мой баланс", ("Баланс 15,53 ₽",))
        self.assertEqual(result.facts, ("Баланс 15,53 ₽",))
        self.assertEqual(result.calls[0].error, "timeout")

    async def test_negated_service_action_is_ignored(self):
        result = await ModelRouter().route("Не отключайте роуминг, проверьте баланс")
        self.assertNotIn("deactivate", result.intents)
        self.assertIn("balance", result.intents)

    async def test_operation_filters_are_literal_and_local_to_the_intent(self):
        result = await ModelRouter().route("Почему сняли 81,02 ₽ 14.11.2026? И сколько осталось минут?")
        self.assertEqual(result.intents, ("charges", "packs"))
        self.assertEqual(result.date_mentioned, date(2026, 11, 14))
        self.assertEqual(result.amount_mentioned, 8102)
        invalid = await ModelRouter().route("Почему списали деньги 30.02.2026?")
        self.assertIsNone(invalid.date_mentioned)

    async def test_diagnostics_recognizes_loss_of_access_without_exact_button_text(self):
        for utterance in (
            "С утра недоступен мобильный интернет",
            "У меня на телефоне пропала передача данных",
            "Со вчерашнего вечера не загружаются любые страницы",
        ):
            result = await ModelRouter().route(utterance)
            self.assertEqual(result.intents, ("diagnose",), utterance)
