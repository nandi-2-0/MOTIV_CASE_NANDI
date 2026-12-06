import unittest
from datetime import datetime

from backend.models import ModelRouter
from backend.offices_skill import answer_nearest_office, location_followup, office_requested


class NearestOfficeSkillTests(unittest.IsolatedAsyncioTestCase):
    async def test_question_without_place_asks_for_geo_or_address(self):
        called = False

        async def geocode(_query):
            nonlocal called
            called = True
            return None

        events = await answer_nearest_office("Какой ближайший ко мне офис?", geocode=geocode)
        self.assertFalse(called)
        self.assertIn("Разрешите геопозицию", events[0]["text"])
        self.assertEqual(events[0]["buttons"][0]["kind"], "location")

    async def test_coordinates_pick_the_nearest_salon(self):
        events = await answer_nearest_office(
            "Мои координаты 56.83890, 60.60570",
            now=datetime(2026, 12, 7, 12, 0),
        )
        self.assertIn("Екатеринбург", events[0]["text"])
        self.assertTrue(events[0]["buttons"][0]["url"].startswith("https://yandex.ru/maps/?rtext=56.8389,60.6057~"))

    async def test_named_street_uses_geocode_then_known_salon(self):
        async def geocode(_query):
            return None

        events = await answer_nearest_office(
            "Я на Репина, Екатеринбург",
            geocode=geocode,
            now=datetime(2026, 12, 7, 12, 0),
        )
        self.assertIn("Репина", events[0]["text"])
        self.assertIn("Екатеринбург", events[0]["text"])
        self.assertNotIn("около", events[0]["text"])

    async def test_address_in_first_message_geocodes_clean_query(self):
        seen = []

        async def geocode(query):
            seen.append(query)
            return 56.8370, 60.5970

        events = await answer_nearest_office(
            "Где ближайший офис мотив? Я нахожусь в Екатеринбург по адресу Фонвизина 2",
            geocode=geocode,
            now=datetime(2026, 12, 7, 12, 0),
        )
        self.assertEqual(seen, ["Фонвизина 2, Екатеринбург"])
        self.assertIn("салон", events[0]["text"].casefold())
        self.assertEqual(events[0]["buttons"][0]["kind"], "route")
        self.assertTrue(events[0]["buttons"][0]["url"].startswith("https://yandex.ru/maps/?rtext="))

    async def test_router_keeps_the_office_task(self):
        route = await ModelRouter().route("Какой ближайший ко мне офис?", ())
        self.assertIn("nearest_office", route.intents)

    def test_followup_accepts_coordinates_or_address(self):
        self.assertTrue(office_requested("где ближайший салон"))
        self.assertTrue(location_followup("Мои координаты 56.83890, 60.60570", ("nearest_office",)))
        self.assertTrue(location_followup("Репина, Екатеринбург", ("nearest_office",)))
        self.assertFalse(location_followup("Какой у меня баланс?", ("nearest_office",)))
        self.assertFalse(location_followup("Репина, Екатеринбург", ()))
