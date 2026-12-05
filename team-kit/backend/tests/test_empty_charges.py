import unittest
from dataclasses import replace
from datetime import timedelta

from backend.billing import parse_profile
from backend.demo import DemoStand, local_date
from backend.main import charge_facts


class EmptyChargesTests(unittest.TestCase):
    def test_missing_operations_explain_filters_and_request_details(self):
        stand = DemoStand()
        profile = replace(parse_profile(stand.profiles["9000000011"]), operations=())
        day = local_date() - timedelta(days=3)
        facts, buttons, operations = charge_facts(stand, None, profile, day, 12345)
        self.assertIn(day.strftime("%d.%m.%Y"), facts[0])
        self.assertIn("123,45 ₽", facts[0])
        self.assertIn("другой день", facts[0])
        self.assertIn("дату и примерную сумму", facts[0])
        self.assertEqual(buttons, [])
        self.assertEqual(operations, [])
