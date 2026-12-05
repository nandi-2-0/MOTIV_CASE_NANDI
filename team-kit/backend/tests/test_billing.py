from copy import deepcopy
from datetime import date
from decimal import Decimal
import unittest

from backend.billing import (
    EXTRA_DATA, MOBILE_DATA, RESTRICTED_DATA,
    Diagnosis, IncompleteBilling, diagnose, kopecks, parse_profile, rub,
)
from backend.fixtures import MUSIC, fixture_profiles


class BillingTests(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 5)
        self.profiles = fixture_profiles(self.today)

    def raw(self, scenario):
        return deepcopy(self.profiles[f"90000000{scenario:02d}"])

    def test_eight_regulation_reasons_and_overlaps(self):
        expected = {
            1: Diagnosis(1), 2: Diagnosis(2), 3: Diagnosis(3, 19302), 4: Diagnosis(4),
            5: Diagnosis(5, 4525), 6: Diagnosis(6), 7: Diagnosis(7), 8: Diagnosis(8),
            9: Diagnosis(5, 2905), 10: Diagnosis(2),
        }
        for scenario, result in expected.items():
            with self.subTest(scenario=scenario):
                self.assertEqual(diagnose(parse_profile(self.raw(scenario))), result)

    def test_combined_conditions_use_first_confirmed_reason(self):
        raw = self.raw(10)
        raw["roaming"]["status_id"] = 3
        raw["billing"]["balance"] = [{"sum": "-23.45"}]
        raw["billing"]["services"]["service"].append({"id": RESTRICTED_DATA, "is_blocked": False})
        raw["regional_restriction"] = True
        self.assertEqual(diagnose(parse_profile(raw)), Diagnosis(1))
        raw["regional_restriction"] = False
        self.assertEqual(diagnose(parse_profile(raw)), Diagnosis(2))
        raw["billing"]["services"]["service"] = [
            row for row in raw["billing"]["services"]["service"] if row["id"] != 2208
        ]
        self.assertEqual(diagnose(parse_profile(raw)), Diagnosis(3, 47346))
        del raw["roaming"]["status_id"]
        self.assertEqual(diagnose(parse_profile(raw)), Diagnosis(4))

    def test_missing_earlier_check_blocks_later_diagnosis(self):
        raw = self.raw(10)
        del raw["regional_restriction"]
        with self.assertRaises(IncompleteBilling):
            diagnose(parse_profile(raw))
        raw = self.raw(5)
        del raw["billing"]["resourcePack"]
        with self.assertRaises(IncompleteBilling):
            diagnose(parse_profile(raw))
        raw = self.raw(3)
        raw["roaming"]["tariff"]["constructor"].clear()
        with self.assertRaises(IncompleteBilling):
            diagnose(parse_profile(raw))

    def test_missing_roaming_status_has_documented_default(self):
        raw = self.raw(4)
        self.assertNotIn("status_id", raw["roaming"])
        self.assertEqual(diagnose(parse_profile(raw)), Diagnosis(4))
        raw["roaming"]["status_id"] = None
        with self.assertRaises(IncompleteBilling):
            diagnose(parse_profile(raw))

    def test_precise_money_and_new_subscriber(self):
        raw = self.raw(3)
        raw["owner"]["msisdn"] = "79998887766"
        raw["billing"]["balance"] = [{"sum": "200.01"}, {"sum": "56.99"}]
        profile = parse_profile(raw)
        self.assertEqual(profile.owner_number, "79998887766")
        self.assertEqual(profile.balance, 25700)
        self.assertEqual(diagnose(profile), Diagnosis(3, 19301))
        self.assertEqual(rub(19301), "193,01 ₽")
        self.assertEqual(kopecks(Decimal("0.29")), 29)
        self.assertIsNone(kopecks("1.001"))
        raw["billing"]["balance"].append({})
        self.assertIsNone(parse_profile(raw).balance)

    def test_availability_is_verified_and_ambiguous_offers_are_rejected(self):
        raw = self.raw(11)
        raw["available_services"].append(deepcopy(raw["available_services"][0]))
        raw["available_services"].append({
            "id": 2207, "name": "Период охлаждения SIM", "price_rub": 0, "conditions": "Условия",
            "is_active": True, "can_activate": True, "can_deactivate": True,
        })
        services = parse_profile(raw).services
        self.assertNotIn(MOBILE_DATA, services)
        self.assertNotIn(2207, services)
        self.assertTrue(services[EXTRA_DATA].allows("activate"))
        self.assertTrue(services[MUSIC].allows("deactivate"))
        self.assertFalse(services[MUSIC].allows("activate"))

    def test_detail_and_tariff_date_preserve_values(self):
        raw = self.raw(11)
        del raw["billing"]["tariff"]["tariffPlan"]["nextChargeDate"]
        profile = parse_profile(raw)
        self.assertEqual(profile.next_charge, "12.12.2026")
        self.assertEqual(profile.packs["ГБ"], Decimal("5.25"))
        self.assertEqual([operation.amount for operation in profile.operations], [4990, 225])
        self.assertEqual(profile.operations[0].service_id, MUSIC)
        self.assertEqual(profile.operations[0].date, date(2026, 12, 4))


if __name__ == "__main__":
    unittest.main()
