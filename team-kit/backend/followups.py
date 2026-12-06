"""Вопросы для продолжения по подтверждённым темам завершённого ответа."""

import re
from itertools import zip_longest

from .models import ROAMING_SETUP_TOPIC

BALANCE = ("balance", "Какой у меня баланс?")
NEXT_CHARGE = ("next_charge", "Когда следующее списание?")
COVERAGE = ("coverage", "Хватит ли денег на абонплату?")
PACKS = ("packs", "Сколько у меня осталось ГБ?")
CHARGES = ("charges", "За что списались деньги?")
PAYMENTS = ("payments", "Какие были последние пополнения?")
OPTIONS = ("service_options", "Какие услуги мне доступны?")
DIAGNOSE = ("diagnose", "Почему не работает мобильный интернет?")

QUESTIONS = {
    "balance": (NEXT_CHARGE, COVERAGE, CHARGES),
    "next_charge": (COVERAGE, BALANCE, CHARGES),
    "tariff": (COVERAGE, OPTIONS, CHARGES),
    "packs": (DIAGNOSE, OPTIONS, NEXT_CHARGE),
    "charges": (PAYMENTS, BALANCE, NEXT_CHARGE),
    "payments": (BALANCE, CHARGES, COVERAGE),
    "coverage": (BALANCE, NEXT_CHARGE, PAYMENTS),
    "debt": (PAYMENTS, NEXT_CHARGE, COVERAGE),
    "diagnose": (PACKS, BALANCE, ("apn", "Как настроить точку доступа APN?")),
    "connection_blockers": (DIAGNOSE, PACKS, BALANCE),
    "service_price": (OPTIONS, COVERAGE),
    "service_options": (PACKS, COVERAGE),
}
KB_QUESTIONS = (
    (ROAMING_SETUP_TOPIC, (PACKS, BALANCE)),
    ("роуминг", (("roaming_settings", "Как настроить интернет в роуминге?"), PACKS, BALANCE)),
    ("apn", (DIAGNOSE, PACKS, ("tethering", "Как настроить режим модема?"))),
    ("модем", (("apn", "Как настроить точку доступа APN?"), PACKS, DIAGNOSE)),
    ("белые списки", (DIAGNOSE, ("tethering", "Как настроить режим модема?"))),
)
CARD_TOPICS = {
    "Тариф": "tariff",
    "Баланс": "balance",
    "Следующее списание": "next_charge",
    "Остаток": "packs",
    "Остатки пакетов": "packs",
}


def select_followups(intents, outcomes, events, *, kb_topic=""):
    """Возвращает до трёх новых вопросов, чередуя темы составного ответа."""
    if set(outcomes) != {"self"} or not events or events[-1]["type"] not in {"message", "card"}:
        return []
    if any(event["type"] in {"error", "handoff"} for event in events):
        return []

    shown = set(intents)
    shown.update(
        CARD_TOPICS.get(row["label"])
        for event in events if event["type"] == "card"
        for row in event["rows"]
    )
    existing = {
        str(button.get("text") or button.get("label") or "").strip().casefold().rstrip("?")
        for event in events for button in (event.get("buttons") or ())
    }
    groups = []
    for intent in dict.fromkeys(intents):
        if intent == "kb":
            questions = next(
                (items for fragment, items in KB_QUESTIONS if fragment in kb_topic.casefold()),
                (),
            )
        else:
            questions = QUESTIONS.get(intent, ())
        groups.append([
            (topic, question) for topic, question in questions
            if topic not in shown and question.casefold().rstrip("?") not in existing
        ])

    suggestions = []
    for row in zip_longest(*groups):
        for item in row:
            if item is None:
                continue
            topic, question = item
            if topic not in shown:
                suggestions.append(question)
                shown.add(topic)
                if len(suggestions) == 3:
                    return suggestions
    return suggestions



def service_clarification_followups(services, action, query):
    """Предлагает вопросы о конкретных услугах из профиля абонента."""
    asks_connected = re.search(r"\bподключен(?:а|о|ы)\b", query.casefold().replace("ё", "е"))
    names = dict.fromkeys(
        service.name for service in services
        if (service.is_active if asks_connected else service.allows(action))
    )
    return ([f"Сколько стоит услуга «{name}»?" for name in list(names)[:3]]
            or ["Какой у меня тариф?", "За что списались деньги?"])
