import unittest
from decimal import Decimal

from evaluation.datasets import LABELS, load
from evaluation.metrics import classification, cost, percentiles
from evaluation.validators import numeric_facts, observed_route


class MetricsTests(unittest.TestCase):
    def test_multi_label_absent_classes_and_technical_error(self):
        samples = [({"a", "b"}, {"a"}), ({"a"}, None), ({"b"}, {"b"}), (set(), set())]
        result = classification(samples, ("a", "b", "c"))
        self.assertAlmostEqual(result["macro_f1"], 4 / 9)
        self.assertEqual(result["exact"], .5)
        self.assertEqual(result["compound_exact"], 0)
        self.assertEqual(result["classes"]["c"]["f1"], 0)
        self.assertIsNone(classification([], ("a",))["macro_f1"])

    def test_latency_includes_missing_count(self):
        self.assertEqual(percentiles([1, 3, None, 2, 4]), {"p50": 2.5, "p95": 4, "n": 4, "missing": 1})
        self.assertIsNone(percentiles([None])["p95"])

    def test_prices_do_not_double_count_cached_or_reasoning_tokens(self):
        usage = {"prompt_tokens": 100, "prompt_cache_hit_tokens": 30, "completion_tokens": 10,
                 "completion_tokens_details": {"reasoning_tokens": 5}, "additional_billable_tokens": 4}
        prices = {"input": 1, "cached": ".5", "output": 2, "additional": 3, "unit_tokens": 100}
        self.assertEqual(cost(usage, prices), Decimal("1.17"))
        self.assertIsNone(cost(None, prices))
        invalid_usage = {**usage, "prompt_cache_hit_tokens": 101}
        self.assertIsNone(cost(invalid_usage, prices))

    def test_balance_is_not_validated_against_fee(self):
        refs = {"balance": {Decimal(350)}, "fee": {Decimal(450)}}
        event = {"type": "card", "rows": [{"label": "Баланс", "value": "450,00 ₽"},
                                          {"label": "Абонентская плата", "value": "450,00 ₽"}]}
        self.assertEqual([row["status"] for row in numeric_facts([event], refs, {}, {})], ["FAIL", "PASS"])
        self.assertEqual(numeric_facts([{"type": "message", "text": "Нет данных"}], refs, {}, {}), [])

    def test_handoff_requires_visible_summary(self):
        self.assertEqual(observed_route("handoff", [{"type": "message", "text": "Поддержка"}],
                                        {"decision": "handoff"}), "REVIEW")
        self.assertEqual(observed_route("handoff", [{"type": "handoff", "summary": "Проверено"}],
                                        {"decision": "handoff"}), "FAIL")

    def test_dataset_keeps_source_order_and_covers_all_fifteen_intents(self):
        cases, digest = load()
        self.assertEqual(len(digest), 64)
        ordinal = next(case for case in cases if case.id == "ordinal-debit")
        self.assertEqual([turn["id"] for turn in ordinal.turns], ["en2x13", "en2x14"])
        self.assertEqual(sum(len(case.turns) for case in cases if case.source == "enigma_routing_cases.csv"), 24)
        self.assertEqual(set(LABELS), {label for case in cases if case.partition == "holdout"
                                       for turn in case.turns for label in turn["labels"]})
