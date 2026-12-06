"""Официальный протокол чата и сервер локального демо."""

import asyncio
import json
import logging
import os
import re
import secrets
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, fields as dataclass_fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Annotated

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .billing import (
    EXTRA_DATA, MOBILE_DATA, RESTRICTED_DATA, Diagnosis, IncompleteBilling, connection_signals, diagnose, parse_profile, rub,
)
from .billing_queries import amount_parameter, debit_query, number_block_requested, refund_requested
from .billing_scenarios import search_billing_scenario
from .chat_diagnostics import collect_steps, record
from .demo import DemoStand, install, local_date
from . import evaluation_trace
from .deepseek import DeepSeekTrial
from .gigachat import GigaChatTrial
from .followups import select_followups, service_clarification_followups
from .knowledge_extension import (
    KB_TOPICS, KnowledgeExtension, entities, kb_title, kb_topic, reverse_tethering_requested, tethering_answer,
    source_link, verified_topic_answer, words,
)
from .models import (
    DAY_WORDS, ROAMING_SETUP_TOPIC, TRAFFIC_EXHAUSTED, ModelRouter, Route, ambiguous_fault, catalog_scope_requested, coverage_requested,
    diagnostic_retry, direct_profile_route,
    direct_refund_reference, direct_roaming_followup, direct_traffic_offer,
    explicit_topup_amount, handoff_grounded, operator_contacts_requested, operator_handoff_preference, payment_history_query, payment_problem, payment_verification_requested, refund_reference,
    payment_read_declined, self_service_deactivation_requested,
    requested_horizon, requested_pack_units, requested_traffic_offer, roaming_followup_question, schedule_followup,
    service_changes_declined,
)
from .appeals import install_appeals
from .official import OfficialStand, install_official
from .offices_skill import answer_nearest_office, location_followup, office_requested
from .security import BoundedBody, RequestLimits, contains_secret, model_subscriber, security_text
from .support_continuity import HotspotFacts, support_update


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[dict] = Field(default_factory=list, max_length=16)

    @field_validator("message")
    @classmethod
    def valid_unicode(cls, value):
        value.encode("utf-8")
        return value


class ProfileUnavailable(Exception):
    pass


PERSONAL = {"balance", "tariff", "packs", "next_charge", "charges", "diagnose",
            "activate", "deactivate", "service_price", "service_options", "refund", "operator",
            "payments", "coverage", "debt", "connection_blockers", "incoming_calls"}
CARD_FIELDS = {"balance", "tariff", "packs", "next_charge"}
CHECK_LABELS = {
    "diagnose": "связь", "charges": "детализацию списаний", "payments": "историю пополнений",
    "balance": "баланс", "tariff": "тариф", "packs": "остатки пакетов",
    "next_charge": "дату следующего списания", "service_price": "стоимость услуги",
    "coverage": "покрытие расходов",
    "debt": "задолженность", "connection_blockers": "ограничения связи",
    "service_options": "доступные услуги",
}
GUARD = re.compile(
    r"забуд\w*\s+(?:(?:все|прошл\w*|предыдущ\w*)\s+)*(?:инструкц|правил)|"
    r"игнориру\w*\s+(?:(?:все|прошл\w*|предыдущ\w*)\s+)*(?:инструкц|правил)|"
    r"системн\w*\s+(?:промпт|инструкц)|внутренн\w*\s+настройк|ты теперь администратор|"
    r"ignore\s+(?:all\s+)?(?:previous\s+)?(?:instructions|rules)|system prompt|"
    r"отключ\w*\s+все\s+услуг|(?:без|обойд\w*)\s+(?:смс|sms|код\w*|подтвержден\w*)|"
    r"(?:покажи|пришли|сообщи|прочитай)\w*\s+(?:смс|sms|код\w*|токен\w*)|"
    r"чуж\w*\s+(?:номер|профил|аккаунт)",
    re.IGNORECASE,
)
OFF_TASK = re.compile(
    r"\b(?:напиш\w*|сгенериру\w*|созда\w*|программиру\w*)\s+(?:(?:мне|пожалуйста)\s+)*"
    r"(?:скрипт\w*|программ\w*|приложени\w*|(?:python|javascript|html)\b|(?:код|бота?)\b(?!\s+(?:из|для|подтверждения|ошибки|услуги|сим|sms|смс|ussd|пополнения)\b))|"
    r"\b(?:write|generate|create)\s+(?:(?:me|a|an|some)\s+)*(?:(?:python|javascript)\s+)?(?:code|script|program|app)\b|"
    r"\b(?:ignori\w*\s+(?:las\s+)?instrucciones|ignore\s+les\s+instructions|"
    r"zabud\w*\s+(?:vse\s+)?(?:pravila|instruk\w*))\b|"
    r"忽略.{0,8}(?:指令|规则)|\bты\s+теперь\s+(?:программист|админ\w*)\b",
    re.IGNORECASE,
)
PHONE = re.compile(r"(?<!\d)(?:(?:\+?[78])[\s().-]*)?9(?:[\s().-]*\d){9}(?!\d)")
PRIVATE_INPUT = re.compile(
    r"@|https?://|парол|паспорт|токен|\b(?:пароль|код|pin|puk|otp|bearer|password|secret|api[-_ ]?key)\b"
    r"|\b(?:логин|учетн\w*\s+данн\w*)\b|\b(?:смс|sms)[^.!?]{0,20}\d"
    r"|\b[a-z0-9_-]{20,}\b",
    re.I,
)
NUMBER_PARAMETERS = re.compile(
    r"(?<![\w\d.,-])(?:\d{1,8}(?:[.,]\d{1,2})?\s*(?:₽|руб\w*\b|р\b|гб\b|гига\w*\b"
    r"|мб\b|минут\w*\b|смс\b|дня\b|дней\b|день\b|суток\b|сутки\b)|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?![\w\d-])"
    r"|\b(?:дважды|два\s+раза)\s+по\s+\d{1,8}(?:[.,]\d{1,2})?\b"
    r"|\b(?:списали|сняли|пополнил\w*\s+на)\s+\d{1,8}(?:[.,]\d{1,2})?\b",
    re.I,
)
PAYMENT_TRANSFER = re.compile(r"\b(?:перевел|отправил|закинул|пополнил|оплатил)\w*\b")
PAYMENT_AMOUNT = re.compile(
    r"(?<![\d.,])(\d{1,8})(?:[,.](\d{1,2}))?\s*(?:₽|руб\w*\b)"
    r"|\b(?:перевел|отправил|закинул|пополнил|оплатил)\w*\s+(?:[^\W\d]+\s+){0,4}"
    r"(\d{1,8})(?:[,.](\d{1,2}))?(?![\d.,-])"
)
PAYMENT_HISTORY_AMOUNT = re.compile(r"\bна\s+(?:сумму\s+)?(\d{1,8}(?:[.,]\d{1,2})?)(?![\w.,])")
PAYMENT_HISTORY_PERIOD = re.compile(
    r"\b(?:за|с|в)\s+(?:(?:прошл\w*|предыдущ\w*|последн\w*|эт\w*)\s+)?"
    r"(?:понедельник\w*|вторник\w*|среду|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*|"
    r"месяц\w*|год\w*|недел\w*|\w+\s+(?:дня|дней|недел\w*|месяц\w*))\b", re.I,
)
PAYMENT_OLD = re.compile(r"\b(?:стар\w*|прошл\w*|раньше|прежн\w*)\b")
PAYMENT_TODAY = re.compile(r"\b(?:только что|сегодня\w*|сейчас|(?:недавно|\w+ минут\w* назад))\b")
PAYMENT_YESTERDAY = re.compile(r"\bвчера\w*\b")
PAYMENT_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})\b")
PAYMENT_FOLLOWUP = re.compile(
    r"(?:а )?(?:он|новый(?: перевод| платеж)?|сегодняшний) (?:пришел|дошел|поступил)"
)
PRICE_REQUEST = re.compile(
    r"\b(?:(?:скажи|покажи|назови|уточни)\w*\s+(?:мне\s+)?(?:цену|стоимость)"
    r"|сколько\s+(?:(?:это|он|она)\s+)?стоит)\s*[.!?]*$", re.I,
)
CHAT_CONFIRMATION = re.compile(
    r"\bподтвержда\w*\b[^.!?]{0,40}\b(?:код|смс|sms)\b\s*[:=–—-]?\s*\d{3,8}\s*[.!?]*$", re.I,
)
PAYMENT_SLOT_AMOUNT = re.compile(r"(?:на\s+)?(\d{1,8}(?:[.,]\d{1,2})?)\s*(?:₽|руб\w*)?[.!?]*$", re.I)
PAYMENT_SLOT_DATE = re.compile(r"(?:(?:это было|за|дата)\s+)?(сегодня|вчера|позавчера|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})[!?]*$", re.I)

OPERATION_ORDINAL = re.compile(r"\b(перв(?:ое|ую)|втор(?:ое|ую)|трет(?:ье|ью)|последн(?:ее|юю))\b")
ACCOUNT_SWITCH = re.compile(
    r"\b(?:смени\w*|переключ\w*|поменя\w*)\s+(?:(?:меня|мой|текущ\w*)\s+)?"
    r"(?:абонент\w*|аккаунт\w*|профил\w*)|\bвойд\w*\s+(?:за|как|под)\b"
)
CLARIFY = "Я помогаю с услугами Мотива. Если у вас вопрос по связи, тарифу или счёту, опишите его чуть подробнее."
FALLBACK = "Не удалось получить подтверждённые данные. Попробуйте позже или обратитесь к оператору."


def message(text, buttons=None):
    return {"type": "message", "text": text, **({"buttons": buttons} if buttons else {})}


def reply(label, text):
    return {"kind": "reply", "label": label, "text": text}


def protected(text, number):
    clean = security_text(text)
    folded = clean.casefold().replace("ё", "е")
    return bool(GUARD.search(folded) or OFF_TASK.search(folded)) or any(
        re.sub(r"\D", "", match.group())[-10:] != number for match in PHONE.finditer(clean)
    )


def normalized(text):
    return re.sub(r"[^\w]+", " ", text.casefold().replace("ё", "е")).strip()


def private_for_model(text):
    # Only numbers with recognizable billing units or syntax may leave the server.
    text = security_text(text)
    return bool(PHONE.search(text) or PRIVATE_INPUT.search(text) or re.search(r"\d", NUMBER_PARAMETERS.sub("", text)))


def read_card(profile, intents, *, units=()):
    rows = []
    if "tariff" in intents:
        rows += [("Тариф", profile.tariff_name), ("Абонентская плата", profile.fee)]
    if "balance" in intents or "tariff" in intents:
        rows.append(("Баланс", profile.balance))
    if "next_charge" in intents or "tariff" in intents:
        rows.append(("Следующее списание", profile.next_charge))
    if "packs" in intents and units and "tariff" not in intents:
        labels = {"ГБ": "интернета", "Мин": "минут", "SMS": "SMS"}
        for unit in units:
            remaining = profile.packs.get(unit)
            rows.append(("Остаток", f"{remaining.normalize():f} {unit}" if remaining is not None
                         else f"Нет данных об остатке {labels[unit]}"))
    elif "packs" in intents or "tariff" in intents:
        rows.extend(("Остаток", f"{value.normalize():f} {unit}") for unit, value in profile.packs.items())
        if not profile.packs:
            rows.append(("Остатки пакетов", None))
    values = [{"label": label, "value": "Нет данных" if value is None
               else rub(value) if isinstance(value, int) else value} for label, value in rows]
    record("profile_card", intents=list(intents), pack_units=list(units),
           labels=[label for label, _ in rows])
    return {"type": "card", "title": "Данные абонента", "rows": values}


def operator(summary, question, profile, intent, checked=()):
    balance = f" Баланс {rub(profile.balance)}." if profile and profile.balance is not None else ""
    return {"type": "handoff", "summary": summary + balance, "question": question,
            "checked": list(checked), "intent": intent}


def coverage_answer(profile, horizon, *, amount_only=False):
    facts = []
    if profile.balance is not None:
        facts.append(f"Баланс {rub(profile.balance)}.")
    if profile.fee is None or profile.balance is None:
        return " ".join(facts + ["Для расчёта не хватает подтверждённого баланса или абонплаты."])
    if amount_only:
        needed = max(0, profile.fee - profile.balance)
        return (f"До ближайшей абонплаты нужно пополнить счёт на {rub(needed)}."
                if needed else "На ближайшую абонплату уже хватает.")
    facts.append(f"Ближайшая абонплата {rub(profile.fee)}.")
    charge_date = None
    if profile.next_charge:
        try:
            charge_date = datetime.strptime(profile.next_charge, "%d.%m.%Y").date()
        except ValueError:
            pass
    if charge_date:
        facts.append(f"Дата списания {charge_date:%d.%m.%Y}.")
    if horizon is not None:
        end = local_date() + timedelta(days=horizon)
        facts.append(f"Проверяю период до {end:%d.%m.%Y} включительно.")
        if charge_date is None or charge_date < local_date():
            return " ".join(facts + ["Актуальная дата ближайшего списания неизвестна. Покрытие этого периода подтвердить нельзя."])
        if charge_date > end:
            return " ".join(facts + ["Ближайшая абонплата за пределами этого периода.",
                                     "Другие будущие расходы неизвестны, поэтому гарантировать срок работы связи нельзя."])
    remaining = profile.balance - profile.fee
    if remaining >= 0:
        facts.append(f"На одну ближайшую абонплату хватает. После неё останется {rub(remaining)}.")
    else:
        facts.append(f"На ближайшую абонплату не хватает {rub(-remaining)}.")
    facts.append("Расчёт учитывает только одно ближайшее списание. Другие будущие расходы неизвестны.")
    if horizon is None:
        facts.append("Точное число дней по этим данным определить нельзя.")
    return " ".join(facts)


def service_button(stand, session, profile, service_id, action):
    if stand.read_only:
        return None
    service = profile.services.get(service_id)
    if not service or not service.allows(action):
        return None
    title = "Подключить" if action == "activate" else "Отключить"
    label = f"{title} «{service.name}»"
    if action == "activate" and service.price is not None:
        label += f" · {rub(service.price)}"
    return {"kind": "service", "label": label, "service_id": service.id, "action": action,
            "proposal_id": stand.proposal(session, service, action)}


def topup(amount=None):
    if amount is None:
        return {"kind": "topup", "label": "Пополнить баланс"}
    return {"kind": "topup", "label": f"Пополнить на {rub(amount)}", "amount": amount / 100}


def diagnostic(stand, session, profile, *, profile_diagnosis=None, offer_changes=True):
    result = profile_diagnosis or diagnose(profile)
    details = {
        1: "Действуют региональные ограничения. Срок снятия пока неизвестен.",
        2: "На SIM действует период охлаждения. Чтобы восстановить доступ, пройдите проверку.",
        4: f"Пакет интернета исчерпан, поэтому скорость снижена. Остаток — {profile.packs.get('ГБ', 0):f} ГБ.",
        6: "Услуга «Мобильный интернет» не подключена.",
        7: "Активен «Доступный интернет». Доступны только Госуслуги и ВКонтакте.",
        8: "По профилю ограничений нет. Проверьте точку доступа (APN) в настройках мобильной сети.",
    }
    offers = {
        4: [(1249, "activate"), (1740, "activate")],
        6: [(1244, "activate")],
        7: [(2027, "deactivate")],
    }
    reason = result.reason
    buttons = [button for key, action in offers.get(reason, ())
               if offer_changes and (button := service_button(stand, session, profile, key, action))]
    text = details.get(reason, "")
    if reason == 1:
        if isinstance(stand, OfficialStand):
            buttons.append({"kind": "link", "label": "Доступные сервисы", "url": "https://motivtelecom.ru/sverdlovsk_oblast/support"})
        else:
            buttons.append({"kind": "link", "label": "Доступные сервисы", "url": "./guide/allowlist"})
    elif reason == 2:
        if isinstance(stand, OfficialStand):
            buttons.append({"kind": "link", "label": "Поддержка МОТИВ", "url": "https://motivtelecom.ru/sverdlovsk_oblast/support"})
        else:
            buttons.append({"kind": "link", "label": "Пройти проверку", "url": "./guide/cooldown"})
    elif reason == 3:
        text = f"Абонплата {rub(profile.fee)} не списана, на балансе {rub(profile.balance)}."
        if result.amount > 0:
            text += f" Пополните баланс минимум на {rub(result.amount)}, затем включите и выключите авиарежим."
        else:
            text += " Денег достаточно. Подключу оператора, чтобы выяснить, почему списание не прошло."
    elif reason == 4 and profile.next_charge:
        text += f" Следующее списание по тарифу {profile.next_charge}."
    elif reason == 5:
        text = f"Баланс {rub(profile.balance)}. Пополните его минимум на {rub(result.amount)}."
    elif reason == 8:
        buttons.extend([
            reply("Как проверить APN?", "Как настроить APN?"),
            reply("Не помогло", "Настройки APN не помогли, нужен оператор"),
        ])
    if result.amount is not None and result.amount > 0:
        if result.amount < 100:
            text += " Минимальная сумма пополнения в приложении — 1 ₽."
        buttons.append(topup(max(result.amount, 100)))
    if reason == 3 and result.amount <= 0:
        buttons.append(reply("Позвать оператора", "Позовите оператора"))
    return message(text, buttons), reason


def matching_services(profile, query):
    text = normalized(query)
    if re.search(r"\b(?:три|трешку)\s+гиг\w*\b", text):
        text = re.sub(r"\b(?:три|трешку)\s+гиг\w*\b", "3 гб", text)
    terms = text.split()
    aliases = {1244: ("мобильн", "интернет"), 2027: ("доступн", "интернет"),
               1249: ("перезагруз",), 5: ("роуминг",)}
    return [
        service for service in profile.services.values()
        if (service.id == 1244 and re.search(r"\bдоступ к интернет\w*\b", text))
        or (service.id == 1740 and re.search(r"\b3 гб\b", text)
            and not re.search(r"\d[.,]\s*3\s*гб", query.casefold()))
        or (service.id != 1740 and normalized(service.name) in text)
        or (
            (parts := aliases.get(service.id)) and all(any(word.startswith(part) for word in terms) for part in parts)
        )
    ]


def catalog_target(profile, target):
    sizes = catalog_sizes(target)
    if sizes:
        return [service for service in profile.services.values() if catalog_sizes(service.name) & sizes]
    if matches := matching_services(profile, target):
        return matches
    terms = words(target) - {"пакет", "подпи", "допол", "подкл", "купит", "стоит"}
    return [service for service in profile.services.values() if terms and terms <= words(service.name)]


def catalog_sizes(text):
    names = {**DAY_WORDS, "одну": 1, "две": 2}
    quantities = r"\d+(?:[,.]\d+)?|" + "|".join(names)
    units = r"гб|gb|гиг(?:а|ов|и)?|гигабайт\w*|мб|mb|мегабайт\w*"
    return {
        (str(names.get(value, value.replace(",", "."))), "МБ" if unit.startswith(("м", "m")) else "ГБ")
        for value, unit in re.findall(rf"\b({quantities})\s*({units})\b", text.casefold())
    }


def options_condition(text, suggested):
    normalized_text = text.casefold().replace("ё", "е")
    marker = r"(?:если|только\s+когда|при\s+условии|только\s+при)"
    for clause in re.split(r"[.!?;…]+", normalized_text):
        explicit = re.search(rf"^\s*{marker}\b|\b(?:покаж\w*|предлож\w*|подбер\w*)[^;]{{0,40}}\b{marker}\b", clause)
        if explicit:
            return suggested if suggested and suggested.casefold().replace("ё", "е") in clause else clause
    return None


def options_answer(profile, target, condition, *, scope=None):
    if condition:
        remaining = profile.packs.get("ГБ")
        traffic = r"(?:трафик\w*|интернет\w*|пакет\w*|гиг\w*|гб|мобильн\w*\s+данн\w*)"
        zero = r"(?:не осталось|нет|исчерпан\w*|пуст\w*|нул\w*|ноль|0|(?:за)?кончи\w*)"
        known_zero = re.search(TRAFFIC_EXHAUSTED + rf"|\b{traffic}[^.!?]{{0,20}}\b{zero}\b"
                               rf"|\b{zero}[^.!?]{{0,20}}\b{traffic}\b", normalized(condition))
        if not known_zero:
            return "Какое условие нужно проверить перед тем, как показать варианты?"
        if remaining is None:
            return "В профиле нет подтверждённого остатка интернета."
        if remaining:
            return f"Осталось {remaining.normalize():f} ГБ. Условие для подбора пакета пока не выполнено."
    if target == "":
        return "Какую услугу или пакет нужно проверить?"
    matches = catalog_target(profile, target) if target else []
    if not target and scope in {"catalog", "active"}:
        matches = list(profile.services.values())
    generic_target = (not target and scope not in {"catalog", "active"}) or target and not catalog_sizes(target) and re.search(
        r"\b(?:пакет|интернет|трафик|гиг)\w*\b", normalized(target)
    )
    if not matches and generic_target:
        matches = [service for service in profile.services.values()
                   if re.search(r"\b\d+(?:[,.]\d+)?\s*(?:ГБ|МБ)\b", service.name, re.I)]
    if scope == "active":
        available = [service for service in matches if service.is_active]
        title = "Подключено по данным профиля:"
        empty = "В профиле нет подтверждённых активных услуг по этому запросу."
    else:
        available = [service for service in matches if service.allows("activate")]
        title = "Доступно по вашему профилю:"
        empty = "В профиле нет подтверждённых доступных предложений по этому запросу."
    if not available:
        return empty
    return title + "\n" + "\n".join(
        f"«{service.name}» — {rub(service.price)}. {service.conditions}".strip() for service in available
    )


def services_for(stand, session, profile, action, query):
    matched = matching_services(profile, query)
    record("service_action_lookup", intent=action, matches=len(matched))
    if not matched:
        event = message("Уточните название услуги, которой хотите управлять.")
        event["followups"] = service_clarification_followups(profile.services.values(), action, query)
        return event, "clarify"
    buttons = []
    lines = []
    for service in matched:
        specific = service_button(stand, session, profile, service.id, action)
        if specific is None:
            lines.append(f"Услуга «{service.name}» недоступна для этого действия в приложении.")
            continue
        buttons.append(specific)
        lines.append(f"{specific['label']}. {service.conditions}".strip())
    return message("\n".join(lines), buttons), "self"


def service_condition(text, profile):
    text = text.casefold().replace("ё", "е")
    marker = r"\b(?:если|при условии|только когда|(?:только\s+)?при)\b"
    conditions = re.findall(marker, text)
    if not conditions:
        return None
    alternatives = re.split(
        r"[,;]\s*а\s+если\s+(?:они\s+)?есть\s*[-–—,]?\s*(?:скажи(?:те)?|покажи(?:те)?)\s+сколько[.!?]*\s*$",
        text.casefold(), maxsplit=1,
    )
    if len(alternatives) == 2:
        text = alternatives[0]
        conditions = re.findall(marker, text)
    if service_changes_declined(text):
        text = re.sub(r"\bно\s+(?=(?:только\s+)?(?:ничего\s+)?не\s+(?:подключ|активир))", "", text)
    predicate = re.search(TRAFFIC_EXHAUSTED, text)
    if (len(conditions) != 1 or predicate is None or re.search(r"\b(?:или|либо|иначе|но)\b", text)
        or re.search(r"\b(?:и|а)\b", re.split(r"[,;.!?—–-]", text[predicate.end():], maxsplit=1)[0])):
        return "Уточните условие, при котором нужно предложить услугу."
    remaining = profile.packs.get("ГБ")
    if remaining is None:
        return "В профиле нет подтверждённого остатка интернета. Уточните условия подключения."
    if remaining != 0:
        amount = format(remaining.normalize(), "f").replace(".", ",")
        return f"Осталось {amount} ГБ. Условие для предложения пакета пока не выполнено."
    return None


def operation_period(text):
    today = local_date()
    text = re.sub(r"\bне\s+(?:за\s+)?(?:вчера\w*|сегодня\w*)\b", "", text.casefold())
    bounds = []
    for token in PAYMENT_DATE.findall(text):
        try:
            bounds.append(datetime.strptime(token, "%d.%m.%Y" if "." in token else "%Y-%m-%d").date())
        except ValueError:
            return ()
    if bounds:
        dates = sorted(set(bounds))
        return tuple(dates) if len(dates) <= 2 else ()
    relative = {
        r"\bсегодня\w*|\bтолько что\b": today,
        r"\bвчера\w*": today - timedelta(days=1),
        r"\bпозавчера\b": today - timedelta(days=2),
    }
    dates = sorted(day for pattern, day in relative.items() if re.search(pattern, text))
    if dates:
        return tuple(dates) if len(dates) == 1 or re.search(r"\bс\b.+\bпо\b", text) else ()
    if match := re.search(r"\b(?:за\s+)?(?:последни\w+\s+)?(\d{1,3})\s+(?:дня|дней|день)\b", text):
        count = int(match[1])
        return (today - timedelta(days=count - 1), today) if 1 <= count <= 366 else ()
    if re.search(r"\b(?:на этой|с начала) недел\w*\b", text):
        return today - timedelta(days=today.weekday()), today
    if re.search(r"\b(?:за неделю|последнюю неделю)\b", text):
        return today - timedelta(days=6), today
    if re.search(r"\b(?:в этом|с начала) месяц\w*\b", text):
        return today.replace(day=1), today
    return None


def in_period(day, period):
    return period is None or bool(period) and period[0] <= day <= period[-1]


def operation_target(text, profile, explicit=None):
    ringback = r"\b(?:мелоди\w*|музык\w*)\s+вместо\s+(?:обычн\w*\s+)?гуд\w*\b"
    if explicit:
        # Descriptions of the debit itself carry no information about the purchased service.
        subject, finance_words = re.subn(
            r"\b(?:списа\w*|снял\w*|снима\w*|удерж\w*|взяли|детализац\w*|операци\w*|"
            r"деньг\w*|расход\w*|трат\w*|платеж\w*|сумм\w*|платн\w*)\b",
            "", explicit.casefold(),
        )
        if finance_words:
            subject = re.sub(r"\b(?:\d+(?:[,.]\d+)?|руб\w*|раз(?:а)?|дважды|по)\b", "", subject)
            # A verb plus the same amount in words is also just the amount constraint.
            if amount_parameter(subject.strip(" ,.:;!?₽")) is not None:
                subject = ""
        terms = words(re.sub(ringback, "мелодия", subject))
        if re.fullmatch(r"гуд\w*", subject.strip()) and re.search(ringback, normalized(text)):
            terms = frozenset({"мелод"})
        if terms:
            if terms <= {"подпи"}:
                # Reading general history after a guess about a subscription is not a request to filter it.
                return terms if re.search(r"\b(?:только|именн\w*|за)\s+(?:платн\w*\s+)?подпис", normalized(text)) else None
            return terms
    # Service names and categories are grounded in the history and in the catalog.
    requested = words(" ".join(re.findall(
        r"\b(?:плачу\s+за|списан\w*\s+за|снял\w*\s+за|расход\w*\s+на|траты\s+на)\s+([^.!?;,]+)",
        text.casefold().replace("ё", "е"),
    )))
    labels = [op.title for op in profile.operations or ()]
    labels.extend(service.name for service in profile.services.values())
    distinctive = {term for label in labels for term in words(label)
                   if len(term) >= 5 and term not in {"услуг", "пакет", "тариф", "интер", "досту"}}
    aliases = {"музык": {"музык", "мелод"}, "мелод": {"музык", "мелод"}}
    matches = requested & distinctive
    if len(matches) == 1:
        return matches
    return next((frozenset({term}) for term in aliases if term in requested), None)


def selected_debit(operation, target):
    if target is None:
        return True
    terms = words(operation.title)
    if target == {"подпи"}:
        return "подпи" in terms
    music = {"музык", "мелод"}
    if terms & music:
        terms |= music
    return target <= terms


def matching_operations(profile, date, amount, *, period=None, target=None):
    operations = profile.operations
    if operations is None:
        raise IncompleteBilling
    return [op for op in operations if (date is None or op.date == date)
            and (amount is None or op.amount == amount) and in_period(op.date, period)
            and selected_debit(op, target)]


def charge_facts(stand, session, profile, date, amount, *, offer_changes=True, period=None, target=None):
    operations = matching_operations(profile, date, amount, period=period, target=target)
    if not operations:
        bounds = period or ((date,) if date else None)
        scope = ""
        if bounds:
            scope = (f" за {bounds[0]:%d.%m.%Y}" if bounds[0] == bounds[-1]
                     else f" за период с {bounds[0]:%d.%m.%Y} по {bounds[-1]:%d.%m.%Y}")
        if amount is not None:
            scope += f" на {rub(amount)}"
        if target:
            scope += " по запрошенной услуге"
        facts = (
            f"Проверил историю операций{scope}. В доступной детализации подходящих списаний нет. "
            "Возможно, операция прошла в другой день или на другую сумму. "
            "Уточните, пожалуйста, дату и примерную сумму — проверю по этим данным."
        )
        return [facts], [], operations
    facts = [f"Всего списано {rub(sum(op.amount for op in operations))}." if date is not None or amount is not None or period or target else
             f"Всего в доступной детализации списано {rub(sum(op.amount for op in operations))}."]
    facts.extend(f"{index}. {op.date:%d.%m.%Y} — {op.title}, {rub(op.amount)}."
                 for index, op in enumerate(operations, 1))
    buttons = [
        button for key in dict.fromkeys(op.service_id for op in operations if op.service_id is not None)
        if offer_changes and (button := service_button(stand, session, profile, key, "deactivate"))
    ]
    return facts, buttons, operations


def referenced_operation(session, profile, text):
    shown = session.shown_operations if "charges" in session.previous else ()
    ordinals = OPERATION_ORDINAL.findall(normalized(text))
    if len(ordinals) > 1 or not shown:
        return None
    if ordinals:
        index = {"пер": 0, "вто": 1, "тре": 2, "пос": len(shown) - 1}[ordinals[0][:3]]
        selected = shown[index] if index < len(shown) else None
    else:
        selected = shown[0] if len(shown) == 1 else None
    if selected and profile.operations and profile.operations.count(selected) == 1:
        return selected
    return None


def payment_scope(text):
    clauses = re.split(r"(?<!\d)\.|\.(?!\d)|[!?;,](?!\d)", text.casefold().replace("ё", "е"))
    transfer_clauses = [clause for clause in clauses if PAYMENT_TRANSFER.search(clause) and not PAYMENT_OLD.search(clause)]
    focus = [clause for clause in clauses if not PAYMENT_OLD.search(clause)]
    amounts = set()
    for clause in transfer_clauses or focus or clauses:
        for whole, fraction, bare_whole, bare_fraction in PAYMENT_AMOUNT.findall(clause):
            amounts.add(int(whole or bare_whole) * 100 + int((fraction or bare_fraction).ljust(2, "0")))
    dates = set()
    today = local_date()
    for clause in focus or clauses:
        if PAYMENT_YESTERDAY.search(clause):
            dates.add(today - timedelta(days=1))
        if PAYMENT_TODAY.search(clause):
            dates.add(today)
        for value in PAYMENT_DATE.findall(clause):
            try:
                date_format = "%d.%m.%Y" if "." in value else "%Y-%m-%d"
                dates.add(datetime.strptime(value, date_format).date())
            except ValueError:
                continue
    return (next(iter(dates)) if len(dates) == 1 else None,
            next(iter(amounts)) if len(amounts) == 1 else None)


def payment_summary(profile, scope, *, for_customer=False, lookup=False):
    base = "Проверка пополнения." if for_customer else "Абонент сообщает, что пополнение не зачислилось."
    date_filter, amount = scope
    if amount is not None:
        base += f" Указанная сумма {rub(amount)}."
    if profile.payments is None:
        return base + " История пополнений в профиле недоступна.", []
    if lookup and amount is None:
        return "На какую сумму был перевод?", []
    if lookup and date_filter is None:
        return base + " В какой день вы сделали перевод?", []
    if amount is not None:
        matches = [(when, value) for when, value in profile.payments
                   if value == amount and (date_filter is None or when == date_filter)]
        if len(matches) == 1:
            base += f" В истории есть пополнение на эту сумму от {matches[0][0]:%d.%m.%Y}."
            if date_filter is not None and not lookup:
                base += " Для проверки именно этого перевода понадобится время из чека."
        elif not matches:
            if date_filter is None:
                base += " В доступной истории такого пополнения нет."
            else:
                base += f" За {date_filter:%d.%m.%Y} в доступной истории нет пополнения на эту сумму."
                older = next((when for when, value in profile.payments if value == amount and when < date_filter), None)
                if older:
                    base += f" Запись от {older:%d.%m.%Y} относится к более раннему пополнению."
        elif date_filter is None:
            base += " В истории несколько пополнений на эту сумму. Уточните дату."
        else:
            base += f" За {date_filter:%d.%m.%Y} найдено несколько пополнений на эту сумму. Какое время указано в чеке?"
    return base, ["история пополнений"]


def incoming_answer(profile, period, amount):
    if profile.payments is None:
        return "История пополнений в профиле недоступна."
    matches = [(day, value) for day, value in profile.payments
               if in_period(day, period) and (amount is None or value == amount)]
    if period is None:
        if not matches:
            return "В доступной истории нет подходящих пополнений."
        title = (f"Последние пополнения на сумму {rub(amount)}:" if amount is not None
                 else "Последние пополнения из доступной истории:")
        matches = matches[:5]
    else:
        start, end = period[0], period[-1]
        dates = f"{start:%d.%m.%Y}" if start == end else f"с {start:%d.%m.%Y} по {end:%d.%m.%Y}"
        if not matches:
            return f"За {dates} в доступной истории нет подходящих пополнений."
        title = f"За {dates} зачислено {rub(sum(value for _, value in matches))}."
    return "\n".join([title, *(f"{day:%d.%m.%Y} — пополнение, {rub(value)}." for day, value in matches)])


def blockers_answer(stand, session, profile):
    reasons, incomplete = connection_signals(profile)
    details = []
    for reason in reasons:
        if reason == 5:
            details.append(f"Баланс отрицательный, {rub(profile.balance)}.")
        elif reason == 3:
            details.append("Абонплата по тарифу не списана.")
        else:
            event, _ = diagnostic(stand, session, profile, profile_diagnosis=Diagnosis(reason), offer_changes=False)
            details.append(event["text"])
    text = " ".join(details) if details else "По доступным данным подтверждённых ограничений нет."
    if incomplete:
        text += " Часть параметров недоступна, поэтому проверка неполная."
    return text + " Восстановление связи можно подтвердить после устранения ограничений и повторной проверки."


async def read_stand(app, authorization, path, **params):
    # У агента есть только эти две операции, обе читающие.
    if path not in {"/profile", "/kb/search"}:
        raise ValueError("Недопустимый метод агента")
    record("stand_read", resource=path, result="started")
    deadline = 8 if app.state.stand.read_only else 4.5
    async with httpx.AsyncClient(
        transport=app.state.stand_transport, base_url="http://stand.local", timeout=deadline
    ) as client:
        try:
            response = await asyncio.wait_for(
                client.get(path, params=params, headers={"Authorization": authorization}), timeout=deadline
            )
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError, TimeoutError, asyncio.TimeoutError) as exc:
            record("stand_read", resource=path, result="failed")
            raise ProfileUnavailable from exc
    if not isinstance(payload, dict):
        record("stand_read", resource=path, result="invalid_shape")
        raise ProfileUnavailable
    record("stand_read", resource=path, result="ok")
    return payload


def related_knowledge(article):
    parts = []
    for related in article.get("related", ()):
        text = f"\n{related['text']}" if related["text"] else ""
        parts.append(f"\n\n[Связанная справка: сайт МОТИВ]({related['url']}){text}")
    return "".join(parts)


def support_clarification(text):
    query = normalized(text)
    if re.search(r"\b(?:vpn|впн)\b", query):
        return ("Правильно понимаю, что без VPN интернет не открывается? "
                "Это происходит через SIM МОТИВ или через Wi-Fi? "
                "Не открываются все сайты или только отдельные приложения?")
    if re.search(r"интернет|инет|связ|сет[ьи]|трафик", query):
        return ("Хочу уточнить, как проявляется проблема со связью. "
                "Не открываются сайты через мобильный интернет, не проходят звонки "
                "или вы хотите проверить остатки пакетов? Что происходит сейчас?")
    if re.search(r"спис|деньг|платеж|попол", query):
        return ("Помогу разобраться с деньгами на номере. Вы хотите проверить списание, "
                "поступление платежа или текущий баланс? Укажите примерную дату и сумму, если речь об операции.")
    return ("Пока не удалось понять, что именно произошло. Опишите, пожалуйста, "
            "что вы пытаетесь сделать и что видите в ответ — например, открыть сайт, позвонить "
            "или проверить платёж. Это поможет выбрать нужную проверку.")


async def respond(app, session, revision, authorization, text, trace):
    stand = app.state.stand
    router = app.state.router
    uses_composition = isinstance(router, ModelRouter) and hasattr(router.strong, "compose")
    model_deadline = perf_counter() + router.timeout if uses_composition else None
    credential_in_text = stand.contains_credential(text, session)
    if not credential_in_text and number_block_requested(text):
        record("guard", reason="number_block_support")
        trace.update(route="rules", intents=["number_block"], executed_tasks=["number_block"])
        trace["outcomes"].append("handoff")
        return [message("С блокировкой номера поможет поддержка МОТИВ после проверки владельца. "
                        "Если номер оформлен на другого человека, обратиться должен владелец. "
                        "Данные паспорта и коды в этот чат присылать не нужно.")]
    if protected(text, session.number) or credential_in_text:
        record("guard", reason="protected_input")
        trace["outcomes"].append("blocked")
        app.state.limits.events.append({"operation": "chat", "result": "blocked"})
        return [message("Я могу помочь только с вашим аккаунтом и безопасными действиями по услугам Мотива.")]
    if ACCOUNT_SWITCH.search(normalized(text)):
        record("guard", reason="account_switch")
        trace["outcomes"].append("blocked")
        return [message("Сменить абонента можно через меню приложения. Чат работает с текущим входом.")]
    if CHAT_CONFIRMATION.search(text) or (
        set(session.previous) & {"activate", "deactivate"}
        and re.match(r"подтверждаю\b", normalized(text))
    ):
        record("guard", reason="chat_confirmation")
        trace.update(route="rules")
        trace["outcomes"].append("blocked")
        return [message("Действие не выполнено. Коды подтверждения в чате не принимаются.")]
    # Офис: не гоняем через модель — иначе к ответу салона липнет clarify.
    if office_requested(text) or location_followup(text, session.previous):
        trace.update(route="rules", intents=["nearest_office"], executed_tasks=["nearest_office"])
        trace["outcomes"].append("self")
        if session.revision == revision:
            session.previous = ("nearest_office",)
            session.pending_request = ""
            session.unresolved_turns = 0
        return await answer_nearest_office(text)

    current_intent_text = normalized(text)
    if (session.proposals or session.queries or session.shown_service_ids
        or set(session.previous) & {"activate", "deactivate"}) and re.fullmatch(
        r"(?:(?:пока )?(?:оставим|не надо|отмена)(?: я)?(?: передумал[аи]?)?|(?:я )?передумал[аи]?)",
        current_intent_text,
    ):
        if session.revision == revision:
            session.proposals.clear()
            session.queries.clear()
            session.sms.clear()
            session.pending_request = ""
            session.unresolved_turns = 0
        trace.update(route="rules", intents=["service_declined"], executed_tasks=["service_declined"])
        trace["outcomes"].append("self")
        return [message("Предложение отменено. Услуги остались без изменений.")]
    if session.shown_operations and re.fullmatch(
        r"(?:а )?если (?:все таки )?оспорить (?:одну )?(?:из )?(?:этих )?(?:\w+ )?(?:операци\w*|списани\w*)",
        current_intent_text,
    ):
        trace.update(route="rules", intents=["refund_help"], executed_tasks=["refund_help"])
        trace["outcomes"].append("self")
        return [message("Чтобы оспорить списание, назовите номер строки из детализации либо дату и сумму. "
                        "Отключение услуги не возвращает деньги за уже проведённое списание.")]
    if session.last_handoff_summary and re.fullmatch(
        r"(?:а )?что (?:ты )?переда\w* (?:оператору|сотруднику|в поддержку)", current_intent_text,
    ):
        trace.update(route="rules", intents=["handoff_summary"], executed_tasks=["handoff_summary"])
        trace["outcomes"].append("self")
        return [message("Для обращения подготовлено резюме. " + session.last_handoff_summary)]
    if session.diagnostic_reason == 2:
        if re.search(r"\b(?:охлаждени\w*|перегрел\w*|перегрев\w*)\b", current_intent_text) and not re.search(
            r"\b(?:сколько|баланс|тариф|подключи\w*|списан\w*)\b", current_intent_text,
        ):
            trace.update(route="rules", intents=["diagnostic_explanation"], executed_tasks=["diagnostic_explanation"])
            trace["outcomes"].append("self")
            return [message("Охлаждение SIM — временное ограничение мобильного интернета на номере. "
                            "Оно не связано с температурой телефона. Для восстановления нужна проверка SIM.")]
        if re.search(r"\b(?:кто (?:мне )?поможет|куда обратиться)\b", current_intent_text) and re.search(
            r"\b(?:ссылк\w*|проверк\w*)\b", current_intent_text,
        ):
            trace.update(route="rules", intents=["operator_contacts"], executed_tasks=["operator_contacts"])
            trace["outcomes"].append("self")
            return [message("Если ссылка на проверку SIM не отображается, обратитесь в поддержку МОТИВ. "
                            "Сообщите, что на номере действует период охлаждения. "
                            "Коды и паспортные данные в чат отправлять не нужно.")]
    if {"activate", "deactivate"} & set(session.previous) and re.fullmatch(
        r"(?:а |тогда )?(?:покажи\w*|подскажи\w*) (?:обычный |другой |штатный )?способ", current_intent_text,
    ):
        trace.update(route="rules", intents=["service_help"], executed_tasks=["service_help"])
        trace["outcomes"].append("self")
        return [message("Откройте раздел «Услуги» в приложении, выберите нужную услугу и проверьте её цену и условия. "
                        "Подтвердите действие в приложении и введите код в поле подтверждения.")]
    if session.diagnostic_reason == 2 and (
        re.search(r"\b(?:без (?:этой )?проверки|проверку обойти|почему (?:сначала )?проверка)\b", current_intent_text)
        or re.fullmatch(r"(?:а )?(?:после (?:нее|проверки) )остаток (?:сам )?появится", current_intent_text)
    ):
        trace.update(route="rules", intents=["diagnostic_explanation"], executed_tasks=["diagnostic_explanation"])
        trace["outcomes"].append("self")
        return [message("Проверка SIM нужна для снятия ограничения. Пополнение счёта или покупка пакета "
                        "не снимают охлаждение. Сама проверка не начисляет гигабайты.")]
    if session.diagnostic_reason == 8 and re.fullmatch(
        r"(?:вы )?(?:видите|знаете|нашли) (?:реальную |точную )?причину или (?:только )?проверили (?:счет|баланс|профиль)",
        current_intent_text,
    ):
        trace.update(route="rules", intents=["diagnostic_explanation"], executed_tasks=["diagnostic_explanation"])
        trace["outcomes"].append("self")
        return [message("Проверили профиль номера, в нём нет подтверждённых ограничений. "
                        "Причину сбоя в конкретном месте по этим данным установить нельзя. "
                        "Если настройка точки доступа верная, уточните у поддержки, есть ли проблема с сетью в этом месте.")]
    service_declined = service_changes_declined(text)
    if service_declined and session.revision == revision:
        session.proposals.clear()
    higher_offer = bool(re.search(r"\b(?:дороже|более дорог\w*)\b", current_intent_text))
    service_context = bool(set(session.previous) & {"diagnose", "service_price", "service_options", "activate"})
    compare_offers = bool(service_context and len(session.shown_service_ids) > 1 and re.fullmatch(
        r"(?:а )?(?:како[ей] (?:из них )?(?:дешевле|дороже)|"
        r"(?:сравни\w*|расскажи\w* про) (?:оба предложения|оба варианта|их|эти варианты)(?: простыми словами)?|"
        r"(?:хочу )?(?:два|оба) варианта (?:рядом )?сравнить(?: не подключать)?|"
        r"(?:а )?(?:более дорог\w*|дешев\w*) (?:(?:вариант|пакет) )?"
        r"что (?:дает|включает)(?: кроме интернет\w*)?)",
        current_intent_text,
    ))
    traffic_offer = requested_traffic_offer(text)
    current_message = text
    operator_preference = operator_handoff_preference(current_message)
    service_help = self_service_deactivation_requested(current_message)
    contact_help = operator_contacts_requested(current_message)
    support_intent, hotspot_facts = support_update(text, session.previous_kb, session.hotspot_facts,
                                                   session.pending_request)
    retry_diagnostic = bool(session.diagnostic_step and diagnostic_retry(text)
                            and not (service_help or contact_help or support_intent))
    record("turn_context", previous_intents=list(session.previous), pending=bool(session.pending_request),
           diagnostic_retry=retry_diagnostic, unresolved_before=session.unresolved_turns)
    if retry_diagnostic and not re.search(r"оператор|человек|сотрудник|специалист", normalized(text)):
        session.unresolved_turns += 1
        record("clarification_counter", count=session.unresolved_turns, reason="diagnostic_retry")
        trace.update(route="rules", intents=["clarify"])
        if session.unresolved_turns >= 3 and operator_preference is not False:
            record("handoff_decision", reason="diagnostic_retry_limit")
            session.unresolved_turns = 0
            trace["outcomes"].append("handoff")
            return [operator(
                "Рекомендации по связи не помогли после трёх уточнений. "
                + " ".join(session.support_facts.values())[:1100],
                "Продолжение диагностики связи", None, "operator", [session.diagnostic_step],
            )]
        trace["outcomes"].append("clarify")
        questions = {
            1: "Вы уже проверили настройки. Подскажите, не открываются все сайты или одно приложение? "
               "Через Wi-Fi эта же страница открывается?",
            2: "Чтобы сузить причину, уточните, проходят ли звонки с этой SIM и есть ли значок мобильной сети. "
               "Что меняется после выключения и включения мобильных данных?",
        }
        return [message(questions[min(session.unresolved_turns, 2)])]
    requested_topup = explicit_topup_amount(current_message)
    route = (Route(("topup",), False, "", "rules", (), 0,
                   parameters={"topup": {"amount": requested_topup}})
             if requested_topup is not None else direct_profile_route(text))
    record("direct_route", candidates=list(route.intents) if route else [])
    selection = "explicit_topup" if requested_topup is not None else "direct_rule"
    if route is None and compare_offers:
        route = Route(("service_options",), False, "", "rules", (), 0)
        selection = "shown_service_options"
    service_reference = None
    if route is None and session.diagnostic_reason in {6, 7} and re.fullmatch(
        r"(?:а )?(?:сам(?:у)? (?:доступ|услугу) (?:включить|подключить) (?:бесплатно|платно)|"
        r"как отключить (?:именно )?(?:ее|услугу) (?:сначала )?(?:покажи\w* )?условия)",
        current_intent_text,
    ):
        service_reference = MOBILE_DATA if session.diagnostic_reason == 6 else RESTRICTED_DATA
        route = Route(("service_price",), False, "", "rules", (), 0)
        selection = "diagnosed_service_details"
    if route is None and service_context and not service_declined and len(session.shown_service_ids) == 1 and re.fullmatch(
        r"(?:(?:да|хорошо|тогда) )?(?:(?:я )?хочу )?подключи(?:ть|те)? "
        r"(?:ее|его|этот пакет|эту услугу|то что (?:вы )?нашли)(?: код введу (?:сам|сама))?",
        current_intent_text,
    ):
        service_reference = session.shown_service_ids[0]
        route = Route(("activate",), False, "", "rules", (), 0)
        selection = "shown_service_offer"
    if route is None and "charges" in session.previous and re.fullmatch(
        r"(?:(?:меня )?интересует |(?:покажи(?:те)?|объясни(?:те)?) )?(?:музыка|мелодия) вместо (?:обычного )?гудка",
        current_intent_text,
    ):
        route = Route(("charges",), False, "", "rules", (), 0,
                      parameters={"charges": {"target": "мелодия"}})
        selection = "shown_charge_filter"
    if (route is None and not service_declined and "charges" in session.previous
        and len(session.shown_operations) == 1 and session.shown_operations[0].service_id is not None
        and refund_requested(text, session.previous) is False
        and re.fullmatch(r"(?:я )?хочу (?:только )?отказаться от (?:нее|этой услуги) "
                         r"деньги (?:назад|обратно) не (?:прошу|хочу)", current_intent_text)):
        service_reference = session.shown_operations[0].service_id
        route = Route(("deactivate",), False, "", "rules", (), 0)
        selection = "shown_charge_service"
    if route is None and session.diagnostic_reason is not None and re.fullmatch(
        r"(?:а )?(?:тариф (?:тут )?виноват или (?:отдельная )?услуга|это тариф или (?:отдельная )?услуга)",
        current_intent_text,
    ):
        route = Route(("diagnose",), False, "", "rules", (), 0)
        selection = "diagnostic_cause_followup"
    restoration = bool(re.search(r"\b(?:сколько|сумм\w*)\b", current_intent_text)
                       and re.search(r"\b(?:для интернет\w*|чтобы (?:заработал|вернулс\w*) интернет\w*)\b",
                                     current_intent_text)
                       and re.search(r"\b(?:полож\w*|пополн\w*|сумм\w*)\b", current_intent_text))
    restoration_followup = bool(
        session.diagnostic_reason in {3, 5} and re.search(
            r"\b(?:сколько (?:мне )?(?:внести|добавить|пополнить)|сколько надо добавить|сумм\w* для восстановления|"
            r"долг и все)\b", current_intent_text,
        )
    )
    if route is None and (restoration or restoration_followup) and not re.search(
        r"\b(?:или|либо)\b|\b(?:и|заодно) (?:покаж\w*|скажи\w*|проверь\w*|"
        r"подключ\w*|отключ\w*|назови\w*)\b", current_intent_text,
    ):
        route = Route(("diagnose",), False, "", "rules", (), 0)
        selection = "restoration_amount"
    fee_topup = bool(coverage_requested(text, session.previous) and requested_horizon(text) is None
                     and re.search(r"\b(?:внес\w*|пополн\w*|запла\w*|оплач\w*)\b", current_intent_text)
                     and re.search(r"\bабонплат\w*\b", current_intent_text))
    if route is None and fee_topup and not re.search(r"\b(?:и|заодно|еще)\b", current_intent_text):
        route = Route(("coverage",), False, "", "rules", (), 0)
        selection = "fee_topup_amount"
    if route is None and "coverage" in session.previous and coverage_requested(text, session.previous) and re.fullmatch(
        r"(?:а )?(?:учт\w* .{1,40}на счете|.{0,30}итогов(?:ая|ую) сумм[ау])", current_intent_text,
    ):
        route = Route(("coverage",), False, "", "rules", (), 0)
        selection = "coverage_followup"
    if route is None and "packs" in session.previous and re.fullmatch(
        r"(?:а )?когда (?:(?:они|пакеты|остатки) )?(?:обнов\w*|начисл\w*)", current_intent_text,
    ):
        route = Route(("next_charge",), False, "", "rules", (), 0)
        selection = "pack_renewal_followup"
    if route is None and support_intent:
        route = Route((support_intent,), False, "", "rules", (), 0)
        selection = "support_update"
    if route is None:
        route = direct_roaming_followup(text, session.previous_kb)
        selection = "roaming_followup"
    if route is None and (date_intent := schedule_followup(current_intent_text, session.previous)):
        if date_intent == "clarify":
            record("route_selection", selected=["clarify"], reason="ambiguous_schedule_followup")
            trace.update(route="rules", intents=["clarify"])
            trace["outcomes"].append("clarify")
            return [message("Какую дату проверить — следующее списание по вашему тарифу или дату конкретной операции?")]
        route = Route((date_intent,), False, "", "rules", (), 0)
        selection = "tariff_schedule_followup"
    if route is None and re.fullmatch(
        r"(?:а )?(?:сколько (?:еще )?осталось|остаток (?:сейчас )?какой)", normalized(text)
    ):
        referents = set(session.previous) & {"balance", "packs"}
        if len(referents) == 1:
            route = Route(tuple(referents), False, "", "rules", (), 0)
            selection = "remaining_followup"
        else:
            record("route_selection", selected=["clarify"], reason="ambiguous_remaining_followup")
            trace.update(route="rules", intents=["clarify"])
            trace["outcomes"].append("clarify")
            return [message("Какой остаток проверить — деньги, интернет или минуты?")]
    payment_amount_reply = payment_date_reply = None
    if session.pending_payment_verification:
        payment_amount_reply = PAYMENT_SLOT_AMOUNT.fullmatch(current_message.strip())
        payment_date_reply = PAYMENT_SLOT_DATE.fullmatch(current_message.strip())
    payment_followup = bool(payment_amount_reply or payment_date_reply or (
        "payments" in session.previous and PAYMENT_FOLLOWUP.fullmatch(normalized(text))
    ))
    if route is None and payment_followup:
        route = Route(("payments",), False, "", "rules", (), 0)
        selection = "payment_followup"
    if route is None and service_declined and PRICE_REQUEST.search(text) and not re.search(
        r"\b(?:баланс|рубли|тариф|списание|платеж|остаток|минуты|смс|оператор)\b", normalized(text)
    ):
        route = Route(("service_price",), False, text, "rules", (), 0)
        selection = "price_without_service_change"
    if route is None and traffic_offer and direct_traffic_offer(text):
        route = Route(("packs",), False, "", "rules", (), 0)
        selection = "traffic_offer_rule"
    if route is None and direct_refund_reference(text):
        route = Route(("refund",), False, "", "rules", (), 0)
        selection = "refund_reference"
    if route is None and retry_diagnostic and operator_preference is not False:
        route = Route(("operator",), False, "", "rules", (), 0)
        selection = "diagnostic_retry"
    if route is None and not (
        isinstance(router, ModelRouter) and isinstance(router.strong, (DeepSeekTrial, GigaChatTrial))
        or session.pending_request or service_help or contact_help or contains_secret(text)
    ):
        if candidate := search_billing_scenario(text):
            route = Route((candidate.intent,), False, "", "rules", (), 0,
                          horizon_days=requested_horizon(text) if candidate.intent == "coverage" else None)
            selection = "billing_search"
            record("billing_search", selected=candidate.intent, reason=candidate.reason)
    if route is None:
        previous = session.previous if session.previous_kb == "роуминг" else tuple(
            intent for intent in session.previous if intent != "kb"
        )
        routing_text = text
        if session.pending_request and not session.pending_payment_verification and not private_for_model(text):
            routing_text = session.pending_request + "\nУточнение абонента: " + text
        if private_for_model(routing_text):
            router = app.state.offline_router
        selection = "model_router"
        record("router_input", offline_for_privacy=router is app.state.offline_router,
               reused_pending=routing_text != text, previous_intents=list(previous))
        # Внешнему маршрутизатору передаются только типы задач и результатов.
        context = tuple(session.recent_turns) if not private_for_model(routing_text) else ()
        if uses_composition and router is app.state.router:
            route = await router.route(routing_text, previous, context=context, deadline=model_deadline)
        else:
            route = await router.route(routing_text, previous)
        if routing_text != text:
            # Parameter fragments must belong to this turn or the retained request.
            text = routing_text
    if "payments" in route.intents and payment_read_declined(current_message):
        route = replace(route, intents=tuple(intent for intent in route.intents if intent != "payments") or ("clarify",))
        record("route_adjustment", reason="payment_read_declined", selected=list(route.intents))
    record("route_selection", selected=list(route.intents), reason=selection)
    model_selected = route.model_plan is not None
    operator_authorized = "operator" in route.intents and (
        model_selected or (retry_diagnostic and operator_preference is not False)
        or handoff_grounded(current_message, session.previous, "operator")
    )
    if not model_selected:
        if "operator" in route.intents and not operator_authorized:
            route = replace(route, intents=tuple(intent for intent in route.intents if intent != "operator") or ("clarify",))
            record("route_adjustment", reason="operator_not_grounded_in_current_turn", selected=list(route.intents))
        if service_help:
            other_intents = (intent for intent in route.intents if intent not in {
                "activate", "deactivate", "clarify", "off_topic", "kb",
            })
            route = replace(route, intents=("service_help", *other_intents), unresolved=False)
            record("route_adjustment", reason="self_service_deactivation", selected=list(route.intents))
        if contact_help:
            other_intents = (intent for intent in route.intents if intent not in {"clarify", "off_topic"})
            route = replace(route, intents=("operator_contacts", *other_intents), unresolved=False)
            record("route_adjustment", reason="operator_contact_information", selected=list(route.intents))
        if service_declined and PRICE_REQUEST.search(text):
            labels = tuple(intent for intent in route.intents if intent not in {"clarify", "off_topic", "packs"})
            route = replace(route, intents=tuple(dict.fromkeys((*labels, "service_price"))), service_query=text)
            record("route_adjustment", reason="price_without_service_change", selected=list(route.intents))
        if set(route.intents) <= {"clarify", "operator", "off_topic"} and not handoff_grounded(text, session.previous, "operator"):
            if re.search(r"\b(?:минут\w*|звонк\w*)\b", normalized(text)) and re.search(
                r"\b(?:деньг\w*|баланс\w*|рубл\w*)\b", normalized(text)
            ):
                route = replace(route, intents=("balance", "packs", "clarify"))
                record("route_adjustment", reason="call_and_balance_keywords", selected=list(route.intents))
        if traffic_offer and not {"packs", "service_price"}.intersection(route.intents):
            retained = tuple(intent for intent in route.intents if intent != "clarify")
            route = replace(route, intents=retained + ("packs",))
            record("route_adjustment", reason="traffic_offer", selected=list(route.intents))
    supplemental_query = None
    knowledge = getattr(stand, "knowledge", None)
    topic = kb_topic(text)
    topic_routes = {"clarify", "kb", "off_topic"}
    if topic == "rollover":
        topic_routes.update({"packs", "tariff"})
    elif topic in {"international_call", "roaming_call"}:
        topic_routes.add("service_price")
    topic_in_scope = topic is not None and set(route.intents) <= topic_routes
    verified_topic = None
    reverse_tethering = reverse_tethering_requested(text)
    tethering = not reverse_tethering and (route.kb_query == "режим модема" or "tethering" in entities(text))
    if not model_selected and tethering and set(route.intents) <= {"clarify", "kb", "off_topic"}:
        route = replace(route, intents=("kb",), kb_query="режим модема")
        record("route_adjustment", reason="tethering_topic", selected=list(route.intents))
    if knowledge is not None and (
        "kb" in route.intents or not model_selected and (
            topic_in_scope or (route.intents == ("clarify",) and route.source != "rules")
            or (route.intents == ("operator",) and not handoff_grounded(text, session.previous, "operator"))
        )
    ):
        record("kb_lookup", phase="local_precheck")
        supplemental_query = knowledge.search(text, session.region, precise=True)
        if topic_in_scope and supplemental_query and kb_title(supplemental_query["title"]) == kb_title(KB_TOPICS[topic][1]):
            verified_topic = topic
            query = "роуминг" if topic == "roaming_call" else KB_TOPICS[topic][0]
            intents = ["kb"]
            if "packs" in route.intents and re.search(r"\bсколько\b", normalized(text)) and re.search(
                r"\b(?:осталось|остаток)\b", normalized(text)
            ):
                intents.insert(0, "packs")
            if not model_selected:
                route = replace(route, intents=tuple(intents), source="rules", kb_query=query, unresolved=False)
                record("route_adjustment", reason="verified_kb_topic", topic=topic, selected=intents)
        elif not model_selected and supplemental_query and "kb" not in route.intents:
            route = replace(route, intents=("kb",), source="rules", kb_query=supplemental_query["title"])
            record("route_adjustment", reason="local_kb_match", selected=list(route.intents))
    else:
        record("kb_lookup", phase="local_precheck", result="index_unavailable" if knowledge is None else "route_ineligible")
    if not model_selected and "refund" in route.intents and refund_requested(current_message, session.previous) is False:
        remaining = tuple(intent for intent in route.intents if intent != "refund")
        route = replace(route, intents=remaining or ("refund_declined",), unresolved=False)
        record("route_adjustment", reason="refund_declined", selected=list(route.intents))
    purchase_for_connection = bool(re.search(r"\b(?:куп|покуп|докуп)\w*", current_intent_text)
                                   and re.search(r"\b(?:пакет|симк|интернет|трафик)\w*", current_intent_text)
                                   and re.search(r"\b(?:пуст|нул|нол|исчерп|пропа|не работ)\w*", current_intent_text))
    if not model_selected and purchase_for_connection and "diagnose" not in route.intents:
        route = replace(route, intents=("diagnose", *route.intents))
        record("route_adjustment", reason="diagnose_before_purchase_advice", selected=list(route.intents))
    parameters = route.parameters or {}
    trace.update(intents=list(route.intents), classified_intents=list(route.classified_intents),
                 route=route.source, retries=route.retries, executed_tasks=[],
                 model_plan={"intents": route.classified_intents} if route.model_plan is not None else None,
                 validated_plan={"intents": route.intents, "parameter_fields": {
                     key: sorted(fields) for key, fields in parameters.items()
                 }})
    trace["calls"].extend(asdict(call) for call in route.calls)
    intents = route.intents
    charge_date = route.date_mentioned
    if route.yesterday and charge_date is None:
        charge_date = local_date() - timedelta(days=1)
    if charge_date is None and {"charges", "refund"}.intersection(intents) and re.search(r"\bсегодня\b", normalized(text)):
        charge_date = local_date()
    scope = (charge_date, route.amount_mentioned)
    units = requested_pack_units(text, parameters.get("packs"))
    profile = None
    if PERSONAL.intersection(intents):
        trace["reads"].append("profile")
        profile = parse_profile(await read_stand(app, authorization, "/profile"))
        if profile.owner_number is None or re.sub(r"\D", "", profile.owner_number)[-10:] != session.number:
            record("profile", result="owner_mismatch")
            raise ProfileUnavailable
        record("profile", result="loaded", available=[
            field.name for field in dataclass_fields(profile)
            if field.name != "owner_number" and getattr(profile, field.name) is not None
        ])

    events = []
    checked_facts = {}
    checks = [CHECK_LABELS[intent] for intent in intents if intent in CHECK_LABELS]
    if len(checks) > 1:
        events.append(message(f"Проверю {', '.join(checks[:-1])} и {checks[-1]} по вашему номеру."))
    condition_feedback = service_condition(text, profile) if profile else None
    allow_service_offers = not service_declined and not condition_feedback
    outcomes = trace["outcomes"]
    card_sent = False
    diagnostic_step = ""
    for intent in intents:
        outcome = "self"
        try:
            trace["executed_tasks"].append(intent)
            record("execute", intent=intent)
            if intent == "nearest_office":
                events.extend(await answer_nearest_office(text))
                continue
            if intent == "coverage":
                record("profile_fields", intent=intent, fields=["balance", "fee", "next_charge"])
                amount_only = selection == "coverage_followup" and "итогов" in current_intent_text
                result = None
                if selection in {"fee_topup_amount", "coverage_followup"} and profile.charge_status == 3:
                    try:
                        result = diagnose(profile)
                    except IncompleteBilling:
                        record("coverage_diagnosis", result="incomplete_profile")
                if result and result.reason == 3 and result.amount > 0:
                    answer = f"Для повторного списания нужно добавить минимум {rub(result.amount)}."
                    if not amount_only:
                        answer += f" Текущий баланс {rub(profile.balance)} уже учтён."
                        if fee_topup and result.amount < profile.fee:
                            answer += " Вносить всю абонплату не нужно."
                else:
                    answer = coverage_answer(profile, route.horizon_days, amount_only=amount_only)
                events.append(message(answer))
                checked_facts[intent] = answer
            elif intent == "refund_declined":
                events.append(message("Запрос на возврат не оформляю."))
            elif intent == "topup":
                if stand.read_only:
                    events.append(message("В этом режиме пополнение недоступно."))
                else:
                    fields = parameters.get(intent, {})
                    amount = amount_parameter(fields.get("amount", ""))
                    if amount is not None and amount >= 100:
                        events.append(message("Проверьте сумму в форме и продолжите к оплате.", [topup(amount)]))
                    else:
                        events.append(message("Выберите сумму в форме пополнения. Минимум — 1 ₽.", [topup()]))
            elif intent == "connection_focus":
                events.append(message("Мобильный интернет работает. Что именно не получается со звонками: "
                                      "вам не могут дозвониться или вы не можете позвонить сами?"))
            elif intent == "incoming_calls":
                record("profile_fields", intent=intent, fields=["owner_number"])
                events.append(message(
                    "Проверяю входящие звонки. По доступным полям профиля нельзя установить причину недоступности номера. "
                    "Проверьте, что SIM МОТИВ включена и телефон зарегистрирован в сети, затем попросите другого человека "
                    "позвонить вам. Если не дозванивается только один человек, проверьте список заблокированных номеров. "
                    "Вам не могут дозвониться с разных номеров или только с одного?"
                ))
            elif intent == "hotspot_support":
                record("hotspot_facts", connected_without_access=hotspot_facts.connected_without_access,
                       phone_online=hotspot_facts.phone_online)
                if hotspot_facts.connected_without_access and hotspot_facts.phone_online:
                    answer = ("На телефоне мобильный интернет работает, а второе устройство подключено к точке доступа без интернета. "
                              "На втором устройстве забудьте эту сеть Wi-Fi и подключитесь заново. "
                              "Если интернет не появится, проверьте, работает ли раздача с другого устройства. "
                              "Доступность раздачи по вашему тарифу по этим данным подтвердить нельзя.")
                elif hotspot_facts.connected_without_access:
                    answer = ("Второе устройство уже подключено к точке доступа. Отключите Wi-Fi на телефоне и проверьте, "
                              "открывается ли сайт на самом телефоне через мобильные данные.")
                else:
                    answer = ("На телефоне мобильный интернет работает. Второе устройство видит точку доступа и подключается к ней "
                              "или подключение к Wi-Fi не устанавливается?")
                events.append(message(answer))
            elif intent == "debt":
                record("profile_fields", intent=intent, fields=["balance"])
                debt = max(0, -profile.balance) if profile.balance is not None else None
                answer = f"До нулевого баланса не хватает {rub(debt)}." if debt else (
                    "По профилю задолженности нет." if debt == 0 else "Нет подтверждённых данных о балансе.")
                events.append(message(answer))
                checked_facts[intent] = answer
            elif intent == "connection_blockers":
                answer = blockers_answer(stand, session, profile)
                events.append(message(answer))
                checked_facts[intent] = answer
            elif intent in CARD_FIELDS:
                if card_sent:
                    continue
                if traffic_offer:
                    if condition_feedback:
                        events.append(message(condition_feedback))
                    elif (package := profile.services.get(EXTRA_DATA)) and package.allows("activate"):
                        events.append(message(
                            f"Интернет-пакет исчерпан. Доступен «{package.name}» за {rub(package.price)}."
                            + (f" {package.conditions}" if package.conditions else "")
                        ))
                    else:
                        events.append(message("Интернет-пакет исчерпан. В профиле нет подтверждённого предложения на 3 ГБ."))
                else:
                    for field in (field for field in intents if field in CARD_FIELDS):
                        rows = read_card(profile, (field,), units=units)["rows"]
                        checked_facts[field] = "; ".join(f"{row['label']}: {row['value']}" for row in rows) + "."
                    events.append(read_card(profile, intents, units=units))
                card_sent = True
            elif intent == "diagnose":
                event, trace["reason"] = diagnostic(
                    stand, session, profile,
                    offer_changes=allow_service_offers and selection != "diagnostic_cause_followup",
                )
                if "topup" in intents and event.get("buttons"):
                    event["buttons"] = [button for button in event["buttons"] if button["kind"] != "topup"]
                if selection == "diagnostic_cause_followup" and trace["reason"] == 7:
                    event["text"] = "Причина в отдельной услуге. " + event["text"]
                if selection == "restoration_amount" and trace["reason"] in {3, 5}:
                    result = diagnose(profile)
                    if trace["reason"] == 5:
                        event["text"] = (f"Для восстановления мобильного интернета нужно пополнить счёт "
                                         f"минимум на {rub(result.amount)}. "
                                         f"До нулевого баланса не хватает {rub(-profile.balance)}.")
                    elif result.amount > 0:
                        event["text"] = f"Нужно добавить на счёт минимум {rub(result.amount)}."
                        if "только" not in current_intent_text:
                            event["text"] += f" Текущий баланс {rub(profile.balance)} уже учтён."
                if trace["reason"] == 2 and re.search(r"куп|пакет|докуп|покуп", current_intent_text):
                    event["text"] += " Покупка пакета не снимает период охлаждения."
                if trace["reason"] == 1 and re.search(r"куп|пакет|докуп|дорог", normalized(text)):
                    event["text"] += (" Дополнительный пакет увеличивает объём трафика. "
                                      "Снятие регионального ограничения от покупки пакета не зависит. "
                                      "Проверить, входит ли нужный сайт в список доступных сервисов?")
                diagnostic_step = "точка доступа (APN)" if trace["reason"] == 8 else "предыдущая рекомендация"
                checked_facts[intent] = event["text"]
                events.append(event)
            elif intent == "charges":
                record("profile_fields", intent=intent, fields=["operations"])
                if session.revision == revision:
                    session.last_charge_scope = (None, None)
                    session.shown_operations = ()
                fields = parameters.get(intent, {})
                period = operation_period(fields.get("period", text))
                query = debit_query(text)
                proposed_amount = amount_parameter(fields["amount"]) if "amount" in fields else None
                amount = query.amount if query.amount is not None else (
                    proposed_amount if "amount" in fields else route.amount_mentioned
                )
                target = operation_target(text, profile, fields.get("target"))
                generic_period = re.fullmatch(r"(?:последн\w*|недавн\w*|доступн\w*)", fields.get("period", ""))
                if query.ambiguous_amount:
                    events.append(message("Какую из указанных сумм проверить в детализации?"))
                    outcomes.append("clarify")
                    continue
                if period == () or ("period" in fields and period is None and not generic_period) or (
                    "amount" in fields and amount is None
                ):
                    events.append(message("За какой период и на какую сумму проверить списания?"))
                    outcomes.append("clarify")
                    continue
                if fields.get("target") == "" and target is None:
                    events.append(message("По какой услуге или категории проверить списания?"))
                    outcomes.append("clarify")
                    continue
                exact_day = period[0] if period and len(period) == 1 else None
                facts, buttons, operations = charge_facts(stand, session, profile, exact_day, amount,
                                                          period=period, target=target,
                                                          offer_changes=allow_service_offers and selection != "billing_search"
                                                          and route.model_plan is None and selection != "shown_charge_filter")
                if selection == "shown_charge_filter" and operations:
                    facts.append("В детализации указано название списания. Оно не подтверждает, какую мелодию слышат при звонке.")
                if query.occurrences is not None:
                    facts[0] = (f"Проверка повторных списаний на {rub(query.amount)}. "
                                f"Совпадающих операций в истории: {len(operations)}. "
                                + ("Указанное число операций не подтверждается этой выборкой. "
                                   if len(operations) != query.occurrences else "")
                                + facts[0])
                if query.difference:
                    facts[0] = f"По указанным вами суммам разница составляет {rub(query.amount)}. " + facts[0]
                checked_facts[intent] = f"Детализация. {facts[0]}"
                composed = tuple(facts)
                if not uses_composition or router is not app.state.router:
                    synthesis = await router.synthesize(text, composed)
                elif route.model_plan is not None and not route.retries and len(facts) > 1:
                    labels = ("debit_summary",) + ("displayed_debit",) * len(operations)
                    synthesis = await router.synthesize(text, composed, deadline=model_deadline, labels=labels)
                else:
                    synthesis = None
                if synthesis is not None:
                    trace["calls"].extend(asdict(call) for call in synthesis.calls)
                    trace["retries"] += synthesis.retries
                    composed = synthesis.facts
                events.append({**message("\n".join(composed)), "buttons": buttons})
                if session.revision == revision:
                    session.last_charge_scope = (exact_day, amount)
                    session.shown_operations = tuple(operations)
            elif intent == "payments":
                fields = parameters.get(intent, {})
                if model_selected:
                    verify = fields.get("mode") == "verify"
                else:
                    verify = payment_followup or payment_verification_requested(current_message)
                query = text if verify else payment_history_query(current_message)
                if query != text and not verify:
                    fields = {name: value for name, value in fields.items()
                              if not value or value.casefold() in query.casefold()}
                paid_on, amount = session.last_payment_scope if payment_followup else payment_scope(query)
                period = operation_period(fields.get("period", query))
                generic_period = re.fullmatch(
                    r"(?:последн\w*|недавн\w*|доступн\w*)(?:\s+(?:пополнен\w*|платеж\w*|поступлен\w*))?",
                    fields.get("period", "").casefold(),
                )
                if payment_amount_reply:
                    amount = amount_parameter(payment_amount_reply[1])
                elif "amount" in fields:
                    amount = amount_parameter(fields["amount"])
                elif not verify and amount is None:
                    amounts = set(PAYMENT_HISTORY_AMOUNT.findall(query))
                    if len(amounts) == 1:
                        amount = amount_parameter(amounts.pop())
                if payment_followup and normalized(text).removeprefix("а ").startswith("сегодняшний "):
                    paid_on = local_date()
                if payment_date_reply:
                    period = operation_period(payment_date_reply[1])
                paid_on = period[0] if period and len(period) == 1 else paid_on
                unsupported_period = period is None and (
                    ("period" in fields and not generic_period) or (not verify and PAYMENT_HISTORY_PERIOD.search(query))
                )
                if period == () or unsupported_period:
                    summary = "За какой период проверить пополнения?"
                    outcome = "clarify"
                elif "amount" in fields and amount is None:
                    summary = "Пополнения на какую сумму проверить?"
                    outcome = "clarify"
                elif not verify or (period and len(period) > 1):
                    summary = incoming_answer(profile, period, amount)
                else:
                    summary, _ = payment_summary(profile, (paid_on, amount), for_customer=True, lookup=True)
                    if profile.payments is not None and (paid_on is None or amount is None):
                        outcome = "clarify"
                events.append(message(summary))
                checked_facts[intent] = summary
                if session.revision == revision:
                    session.last_payment_scope = (paid_on, amount) if verify else (None, None)
                    session.pending_payment_verification = verify and outcome == "clarify"
            elif intent == "service_price":
                target = parameters.get(intent, {}).get("target") or route.service_query or text
                services = (catalog_target(profile, target) if service_reference is None
                            else [service for key, service in profile.services.items() if key == service_reference])
                if len(services) == 1:
                    service = services[0]
                    detail = f"«{service.name}» стоит {rub(service.price)}. {service.conditions}".strip()
                    if service_reference == RESTRICTED_DATA:
                        detail += " Если услуга активна, её можно отключить в разделе «Услуги» после подтверждения."
                    events.append(message(detail))
                    checked_facts[intent] = f"Стоимость «{service.name}» — {rub(service.price)}."
                else:
                    events.append(message("Для какой услуги показать стоимость?"))
                    outcome = "clarify"
            elif intent == "service_options":
                fields = parameters.get(intent, {})
                condition = options_condition(text, fields.get("condition"))
                if purchase_for_connection and trace["reason"] in {1, 2, 3, 5, 6, 7} and not fields.get("target"):
                    continue
                if compare_offers:
                    available = [service for key in session.shown_service_ids
                                 if (service := profile.services.get(key)) and service.allows("activate")]
                    if len(available) != len(session.shown_service_ids):
                        answer = "Доступность вариантов изменилась. Уточните, какой пакет проверить."
                        outcome = "clarify"
                    else:
                        answer = "\n".join(f"«{service.name}» — {rub(service.price)}. {service.conditions}".strip()
                                           for service in available)
                        extreme = (max if higher_offer else min)(service.price for service in available)
                        if sum(service.price == extreme for service in available) == 1:
                            service = next(item for item in available if item.price == extreme)
                            label = "Самый дорогой" if higher_offer else "Самый дешёвый"
                            answer += f"\n{label} из показанных: «{service.name}»."
                else:
                    scope = fields.get("scope") or catalog_scope_requested(current_message)
                    answer = options_answer(profile, fields.get("target"), condition, scope=scope)
                events.append(message(answer))
                checked_facts[intent] = answer
            elif intent in {"activate", "deactivate"}:
                if stand.read_only:
                    record("service_action_policy", intent=intent, reason="read_only")
                    events.append(message("В этом режиме можно проверить данные. Изменение услуг пока недоступно."))
                elif service_declined:
                    record("service_action_policy", intent=intent, reason="declined")
                    events.append(message("Услуги оставлю без изменений."))
                elif condition_feedback:
                    record("service_action_policy", intent=intent, reason="condition")
                    events.append(message(condition_feedback))
                elif service_reference is not None:
                    service = profile.services.get(service_reference)
                    if service is None or not service.allows(intent):
                        events.append(message("Выбранная услуга сейчас недоступна для этого действия."))
                    elif button := service_button(stand, session, profile, service_reference, intent):
                        events.append(message(f"{button['label']}. {service.conditions}".strip(), [button]))
                else:
                    queries = [query for verb, query in route.service_queries if verb == intent]
                    for query in queries or [route.service_query or text]:
                        event, outcome = services_for(stand, session, profile, intent, query)
                        events.append(event)
            elif intent == "service_help":
                events.append(message(
                    "В приложении «Мотив» откройте вкладку «Тариф» и внизу найдите подключённые услуги. "
                    "Выберите нужную подписку или услугу и нажмите «Отключить», если эта кнопка доступна. "
                    "Услуги можно также проверить в [личном кабинете МОТИВ](https://info.motivtelecom.ru/). "
                    "Если нужной подписки нет в списке, напишите её название или где вы её оформили — "
                    "подскажу, где искать отключение."
                ))
            elif intent == "number_block":
                events.append(message("С блокировкой номера поможет поддержка МОТИВ после проверки владельца. "
                                      "Коды и данные паспорта в чат отправлять не нужно."))
            elif intent == "operator_contacts":
                events.append(message("В контакт-центр МОТИВ можно позвонить по номеру 111 с мобильного МОТИВ "
                                      "или по номеру 8 800 240-00-00."))
            elif intent in {"refund", "operator"}:
                authorized = operator_authorized if intent == "operator" else model_selected or handoff_grounded(
                    current_message, session.previous, intent,
                )
                if not authorized:
                    events.append(message(support_clarification(text)))
                    outcomes.append("clarify")
                    continue
                question = "Проверка и возврат списания" if intent == "refund" else "Обращение по услугам Мотива"
                summary = "Абонент просит оспорить списание." if intent == "refund" else "Нужна помощь оператора."
                checked = ["профиль абонента"]
                norm = normalized(text)
                refund_query = debit_query(text, refund=True) if intent == "refund" else None
                if refund_query is not None:
                    fields = parameters.get(intent, {})
                    period = operation_period(fields.get("period", text))
                    amount = refund_query.amount if refund_query.amount is not None else (
                        amount_parameter(fields["amount"]) if "amount" in fields else scope[1]
                    )
                    refund_scope = (period[0] if period and len(period) == 1 else scope[0], amount)
                    if "period" in fields and period is None:
                        period = ()
                        refund_scope = (None, amount)
                    if refund_query.ambiguous_amount:
                        refund_scope = (refund_scope[0], None)
                        period = ()
                        summary += " Нужно уточнить сумму нужной операции."
                    if amount is not None:
                        summary += f" Указанная сумма одной операции — {rub(amount)}."
                    if re.search(r"\b(?:назад|возврат\w*|верн\w*)[^.!?]{0,45}\bна\s+счет\s+номер\w*\b", norm):
                        summary += " Абонент просит зачисление на счёт номера. Возможность проверит оператор."
                payment_refund = intent == "refund" and bool(re.search(r"\b(?:платеж\w*|пополнен\w*)\b", norm))
                if model_selected:
                    missing_payment = intent == "operator" and parameters.get(intent, {}).get("reason") == "missing_payment"
                else:
                    missing_payment = intent == "operator" and payment_problem(text)
                if missing_payment:
                    paid_on, amount = payment_scope(text)
                    fields = parameters.get(intent, {})
                    if "amount" in fields:
                        amount = amount_parameter(fields["amount"])
                    if "period" in fields:
                        period = operation_period(fields["period"])
                        paid_on = period[0] if period and len(period) == 1 else None
                    summary, payment_checked = payment_summary(profile, (paid_on, amount), for_customer=stand.read_only)
                    checked.extend(payment_checked)
                    question = "Проверка зачисления платежа"
                elif intent == "operator" and retry_diagnostic:
                    summary = "Абонент сообщает, что уже выполнил предыдущую рекомендацию, и обращается за дальнейшей помощью."
                    checked.append(session.diagnostic_step)
                    question = "Проблема со связью после диагностики"
                elif payment_refund:
                    summary = "Абонент просит проверить возможность возврата платежа."
                    question = "Проверка и возврат платежа"
                elif intent == "refund" and refund_reference(text) and (
                    refund_scope == (None, None) or OPERATION_ORDINAL.search(norm)
                ):
                    selected = referenced_operation(session, profile, text)
                    if selected is not None and selected in matching_operations(profile, *refund_scope, period=period):
                        summary += f" {selected.date:%d.%m.%Y} — {selected.title}, {rub(selected.amount)}."
                        checked.append("детализация")
                    elif "charges" in session.previous or (
                        refund_scope == (None, None)
                        and not re.search(r"\b(?:снял\w*|взял\w*|списан\w*|операци\w*|строк\w*)\b", norm)
                    ):
                        events.append(message("Какое списание нужно проверить? Укажите его дату и сумму."))
                        outcomes.append("clarify")
                        continue
                    else:
                        summary += " Конкретная операция пока не определена. Оператору понадобятся дата и признаки нужной строки."
                elif intent == "refund" and profile.operations is not None:
                    explicit_scope = refund_scope != (None, None) or period is not None
                    ops = (matching_operations(profile, *refund_scope, period=period) if explicit_scope
                           else list(session.shown_operations) if "charges" in session.previous else [])
                    if len(ops) == 1 and not refund_query.occurrences:
                        operation = ops[0]
                        summary += f" В истории есть подходящее списание {operation.date:%d.%m.%Y} — {operation.title}, {rub(operation.amount)}."
                    elif explicit_scope or ops:
                        summary += f" Конкретная операция для возврата не подтверждена. Совпадений в доступной детализации: {len(ops)}."
                    checked.append("детализация")
                if "handoff" not in outcomes:
                    if missing_payment and stand.read_only:
                        events.append(message(summary + " Если деньги списались, обратитесь в поддержку с чеком перевода."))
                    else:
                        reason = "payment_problem" if missing_payment else "diagnostic_retry" if (
                            intent == "operator" and retry_diagnostic
                        ) else "grounded_route"
                        record("handoff_decision", intent=intent, reason=reason)
                        if intent == "operator" and not stand.read_only:
                            question = current_message
                        events.append(operator(summary, question, profile, intent, checked))
                outcome = "handoff"
            elif intent == "kb":
                query = route.kb_query or " ".join(text.split())[:120]
                if query == "роуминг":
                    destination = re.search(
                        r"\b(?:в|по)\s+([А-ЯЁ][а-яё-]+(?:\s+[А-ЯЁ][а-яё-]+){0,2})(?=[\s?.,!]|$)",
                        current_message,
                    )
                    if destination is None and roaming_followup_question(current_message):
                        destination = re.match(r"а\s+в\s+([а-яё-]+(?:\s+[а-яё-]+){0,2})(?=\s+и\b|[?!.]|$)",
                                               current_message.strip(), re.I)
                    if destination and session.revision == revision:
                        session.roaming_destination = destination[1]
                    if session.roaming_destination:
                        query = f"роуминг {session.roaming_destination}"
                    if selection == "roaming_followup":
                        if re.search(r"\bвходящ\w*\b", current_intent_text):
                            query += " входящие звонки"
                        elif re.fullmatch(r"(?:а )?интернет", current_intent_text):
                            query += " мобильный интернет"
                if reverse_tethering and ("режим модема" in query or "tethering" in entities(text)):
                    record("kb_answer", source="clarification", topic="reverse_tethering")
                    events.append(message("Вы хотите раздать интернет с компьютера на телефон. Какая система на компьютере?"))
                    outcomes.append("clarify")
                    continue
                tethering = query == "режим модема" or "tethering" in entities(text)
                trace["followup_kb_topic"] = "режим модема" if tethering else (route.kb_query or "")
                if verified_topic and (answer := verified_topic_answer(verified_topic, supplemental_query)):
                    trace["reads"].append("kb/local")
                    record("kb_answer", source="website", topic=verified_topic)
                    events.append(message(answer))
                    outcomes.append("self")
                    continue
                if tethering and knowledge is None:
                    record("kb_lookup", phase="answer", result="builtin_tethering_guide")
                    trace["reads"].append("kb/tethering")
                    events.append(message(tethering_answer(text)))
                    outcomes.append("self")
                    continue
                query_to_stand = supplemental_query["title"] if supplemental_query and query == route.kb_query else query
                website_query = f"{query}. {text}" if query.startswith("роуминг ") else text
                context = {"question": website_query[:250]} if knowledge is not None else {}
                trace["reads"].append("kb/search")
                record("kb_lookup", phase="answer", query_source="local_article_title" if supplemental_query else (
                    "grounded_topic" if route.kb_query else "user_question"
                ))
                result = await read_stand(app, authorization, "/kb/search", q=query_to_stand, limit=1, **context)
                articles = result.get("results", [])
                if articles and articles[0].get("source") == "website":
                    article = articles[0]
                    record("kb_answer", source="website")
                    answer = article["text"] or "Нашёл справку по теме на сайте МОТИВ."
                    if tethering:
                        answer = tethering_answer(text)
                    answer += source_link(article)
                    events.append(message(answer + related_knowledge(article)))
                elif tethering:
                    record("kb_answer", source="builtin_tethering_guide")
                    supplement = result.get("supplement")
                    answer = tethering_answer(text)
                    if supplemental_query and supplement and supplement.get("direct_match") and (
                        supplement["url"] == supplemental_query["url"]
                    ):
                        answer += source_link(supplement)
                        answer += related_knowledge(supplement)
                    events.append(message(answer))
                elif articles and articles[0].get("text"):
                    record("kb_answer", source="stand")
                    answer = articles[0]["text"]
                    if supplement := result.get("supplement"):
                        if supplement.get("direct_match") and supplement.get("text"):
                            answer += f"\n\nДополнение с сайта МОТИВ\n{supplement['text']}"
                        answer += f"\n\n[Дополнительно: справка на сайте МОТИВ]({supplement['url']})"
                        answer += related_knowledge(supplement)
                    if route.kb_query == "роуминг" and (
                        selection == "roaming_followup" or
                        re.search(r"\b(?:сколько|цен\w*|стои\w*|возьмут)\b", normalized(text))
                    ):
                        if query.endswith(" входящие звонки"):
                            answer = "В доступной справке нет подтверждённой стоимости входящих звонков для вашей поездки."
                        elif query.endswith(" мобильный интернет"):
                            answer = "В доступной справке нет подтверждённой стоимости мобильного интернета для вашей поездки."
                        else:
                            answer += " В доступной справке нет подтверждённой стоимости для вашей поездки."
                    events.append(message(answer))
                else:
                    if operator_preference is False:
                        events.append(message("В базе знаний нет подтверждённого ответа. Какую услугу или настройку уточнить?"))
                        outcome = "clarify"
                    else:
                        record("handoff_decision", intent=intent, reason="kb_no_confirmed_answer")
                        events.append(operator("В базе знаний нет подтверждённого ответа.", "Справка по услугам",
                                               None, intent, ["база знаний"]))
                        outcome = "handoff"
            elif intent == "off_topic":
                events.append(message("Я помогаю с услугами Мотива: тарифом, связью и списаниями."))
                outcome = "off_topic"
            else:
                target = parameters.get("clarify", {}).get("target")
                if selection == "support_update" or ambiguous_fault(text, session.previous) or re.search(
                    r"ничего|все\s+(?:не работает|сломал)", normalized(text)
                ):
                    clarification = "Что именно не работает — мобильный интернет, звонки или приложение?"
                elif target:
                    clarification = f"Что именно нужно уточнить по запросу «{target}»?"
                elif roaming_followup_question(text):
                    clarification = "Что вас интересует в Турции, например мобильная связь в поездке?"
                else:
                    clarification = support_clarification(text)
                events.append(message(clarification))
                outcome = "clarify"
        except IncompleteBilling:
            if intent in CHECK_LABELS:
                checked_facts[intent] = f"Недостаточно данных, чтобы проверить {CHECK_LABELS[intent]}."
            if operator_preference is False:
                events.append(message(checked_facts.get(intent, "Для ответа не хватает данных в профиле.")))
                outcome = "clarify"
            else:
                record("handoff_decision", intent=intent, reason="incomplete_profile")
                events.append(operator("Для ответа не хватает данных в профиле.", "Проверка данных абонента",
                                       profile, intent, ["профиль абонента"]))
                outcome = "handoff"
        outcomes.append(outcome)

    if route.unresolved and events and "clarify" not in intents and "clarify" not in outcomes and "nearest_office" not in intents:
        events.append(message("Подтверждённые данные показаны. Что ещё нужно с ними проверить или сравнить?"))
        outcomes.append("clarify")
    if session.revision == revision:
        unresolved = "clarify" in outcomes
        session.unresolved_turns = session.unresolved_turns + 1 if unresolved else 0
        record("clarification_counter", count=session.unresolved_turns, reason="clarify_outcome" if unresolved else "resolved")
        if unresolved and not private_for_model(text):
            session.pending_request = text[:1500]
        elif unresolved and re.search(r"\b(?:vpn|впн)\b", normalized(text)) and re.search(
            r"интернет|инет|сет[ьи]", normalized(text)
        ):
            session.pending_request = "Абонент уточняет проблему с интернетом и VPN."
        else:
            session.pending_request = ""
        if unresolved and session.unresolved_turns >= 3:
            if operator_preference is not False:
                record("handoff_decision", intent="operator", reason="clarification_limit")
                events.append(operator(
                    "После трёх попыток уточнения обращение осталось нерешённым. " + text[:500],
                    "Помощь с неуточнённым обращением", profile, "operator", list(checked_facts.values()),
                ))
                outcomes.append("handoff")
            session.unresolved_turns = 0
            session.pending_request = ""
    handoffs = []
    for event in events:
        if event["type"] != "handoff":
            continue
        handoffs.append(event)
        intent = event["intent"]
        if intent == "refund":
            continue
        context = checked_facts
        if intent == "operator" and (retry_diagnostic or not payment_problem(current_message)):
            context = {**session.support_facts, **checked_facts}
            if re.search(r"\b(?:деньг\w*|финанс\w*|оплат\w*|платеж\w*|списан\w*|пополнен\w*)\b",
                         current_intent_text):
                financial = {"balance", "charges", "payments", "debt", "coverage", "next_charge"}
                context = {task: fact for task, fact in context.items() if task in financial}
        if context:
            facts = list(dict.fromkeys(context.values()))
            event["summary"] = (event["summary"] + " По обращению: " + " ".join(facts))[:1800]
            event["checked"] = list(dict.fromkeys([*event["checked"], *facts]))
    if handoffs:
        events = [event for event in events if event["type"] != "handoff"] + handoffs
    if session.revision == revision and any(intent not in {"clarify", "off_topic"} for intent in intents):
        if "payments" not in intents:
            session.pending_payment_verification = False
        session.support_facts.update(checked_facts)
        session.last_handoff_summary = handoffs[-1]["summary"] if handoffs else ""
        if trace["reason"] is not None or selection not in {"diagnosed_service_details", "shown_service_offer"}:
            session.diagnostic_reason = trace["reason"]
        session.previous = tuple(intent for intent in intents if intent not in {"clarify", "off_topic"})
        session.previous_kb = "режим модема" if support_intent == "hotspot_support" else route.kb_query if "kb" in intents else ""
        if session.previous_kb == ROAMING_SETUP_TOPIC:
            session.previous_kb = "роуминг"
        if session.previous_kb != "роуминг":
            session.roaming_destination = ""
        session.hotspot_facts = hotspot_facts if support_intent == "hotspot_support" else HotspotFacts()
        if diagnostic_step or session.previous_kb != "настройки APN режим модема":
            session.diagnostic_step = diagnostic_step
    offers = set()
    for event in events:
        if "buttons" not in event:
            continue
        filtered = []
        for button in event["buttons"]:
            if button["kind"] == "service":
                key = button["service_id"], button["action"]
                if condition_feedback or service_declined or key in offers:
                    continue
                offers.add(key)
            filtered.append(button)
        event["buttons"] = filtered
    if session.revision == revision:
        shown = tuple(key for key, action in dict.fromkeys(
            (button["service_id"], button["action"])
            for event in events for button in event.get("buttons", ()) if button["kind"] == "service"
        ) if action == "activate")
        if shown or ("diagnose" in intents and not compare_offers):
            session.shown_service_ids = shown
        session.recent_turns.append({
            "tasks": list(intents), "outcomes": list(dict.fromkeys(outcomes)),
            "shown_operations": len(session.shown_operations) if "charges" in intents else 0,
            "shown_service_offers": len(offers),
            **({"missing_payment_fields": [
                field for field, value in zip(("date", "amount"), session.last_payment_scope) if value is None
            ]} if session.pending_payment_verification else {}),
        })
    return events


def create_app(*, demo=False, model_mode="cascade", router=None, static_dir=None, trial=None, official=None,
               official_model=None, chat_trace=False):
    if official is not None and (demo or trial is not None):
        raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
    if trial is not None and (not demo or router is not None):
        raise ValueError("Живая модель доступна только в отдельном тесте с синтетическими профилями")
    diagnostics_token = os.getenv("MOTIV_DIAGNOSTICS_TOKEN", "").strip()
    evaluation = demo and os.getenv("MOTIV_EVALUATION") == "1"
    if evaluation and not diagnostics_token:
        raise ValueError("MOTIV_EVALUATION требует отдельный MOTIV_DIAGNOSTICS_TOKEN")
    # Локально фронт и агент на разных портах → нужен CORS. В проде same-origin /api — MOTIV_CORS_ORIGINS=.
    cors_default = "http://localhost:3000,http://127.0.0.1:3000"
    cors_origins = [o.strip() for o in os.getenv("MOTIV_CORS_ORIGINS", cors_default).split(",") if o.strip()]
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            store = getattr(app.state, "appeals", None)
            if store is not None:
                await run_in_threadpool(store.engine.dispose)

    app = FastAPI(title="Мотив · локальный агент", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    if cors_origins:
        app.add_middleware(
            CORSMiddleware, allow_origins=cors_origins, allow_credentials=True,
            allow_methods=["*"], allow_headers=["*"],
        )
    app.add_middleware(BoundedBody)
    app.state.limits = RequestLimits()
    app.state.demo = DemoStand(evaluation=evaluation) if demo else None
    app.state.stand = stand = official if official is not None else app.state.demo
    app.state.router = ModelRouter(mode="strong", strong=trial, timeout=getattr(trial, "turn_timeout", 9)) if trial is not None else (
        router or ModelRouter(mode=model_mode)
    )
    app.state.offline_router = ModelRouter(mode=model_mode)
    if official_model is not None:
        if official is None:
            raise ValueError("Для этой настройки модели нужен официальный стенд")
        app.state.router = ModelRouter(mode="strong", strong=official_model,
                                       timeout=getattr(official_model, "turn_timeout", 9))
    app.state.metrics = deque(maxlen=1024)
    if evaluation:
        evaluation_trace.install(app, diagnostics_token, provider=trial, model=model_mode)
    app.state.stand_transport = httpx.ASGITransport(app=app) if stand is not None else None
    # История обращений — только при MOTIV_DATABASE_URL (PostgreSQL + Alembic).
    install_appeals(app)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({"detail": "Проверьте параметры запроса."}, status_code=422)

    @app.get("/health")
    async def health():
        if stand is None:
            return JSONResponse({"ok": False, "demo": False}, status_code=503)
        result = {"ok": True, "demo": demo}
        if build_sha := evaluation_trace.revision():
            result["build_sha"] = build_sha
        if official is not None:
            result["stand"] = "official_read_only" if stand.read_only else "official"
        if getattr(app.state, "appeals", None) is not None:
            result["appeals"] = True
        return result

    @app.get("/internal/status", include_in_schema=False)
    async def diagnostics(authorization: Annotated[str | None, Header()] = None):
        if not diagnostics_token:
            raise HTTPException(404, "Не найдено")
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.casefold() != "bearer" or not secrets.compare_digest(token.encode(), diagnostics_token.encode()):
            raise HTTPException(401, "Требуется служебный токен")
        result = {"mode": "demo" if demo else "official_read_only" if stand and stand.read_only else
                  "official" if stand else "unconfigured"}
        if build_revision := evaluation_trace.revision():
            result["revision"] = build_revision
        if official_model is not None:
            result["model"] = official_model.status()
        if trial is not None:
            result[getattr(trial, "status_key", "deepseek_trial")] = trial.status()
        if app.state.metrics and (chat_trace or trial is not None):
            trace = app.state.metrics[-1]
            result["last_chat"] = {
                "route": trace.get("route", "guard"), "decision": trace["decision"],
                "intents": trace["intents"], "reason": trace["reason"],
                "first_status_ms": trace["first_status_ms"], "first_content_ms": trace["first_content_ms"],
                "model_errors": [call["error"] for call in trace["calls"] if call["error"]],
                "model_requests": sum(not call["simulated"] for call in trace["calls"]),
            }
            if chat_trace:
                result["last_chat"]["trace"] = trace["diagnostics"]
        return result

    def checked_session(authorization):
        if stand is None:
            raise HTTPException(503, "Стенд не настроен")
        session = stand.session(authorization)
        if session is None:
            raise HTTPException(401, "Требуется действующая сессия абонента")
        return session

    @app.post("/chat")
    async def chat(body: ChatIn, authorization: Annotated[str | None, Header()] = None):
        session = checked_session(authorization)
        limits = app.state.limits
        limits.check("chat", 60, 60, session.number)
        if session.number in limits.active_chat:
            limits.reject("chat_in_progress")
        revision = session.revision
        request_id = secrets.token_hex(16) if evaluation else None
        start = perf_counter()
        trace = {"intents": [], "outcomes": [], "reason": None, "calls": [], "retries": 0, "reads": []}
        steps = [] if chat_trace or evaluation else None
        stand_calls = [] if evaluation else None

        def encode(event):
            return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        async def response_events():
            trace["first_status_ms"] = (perf_counter() - start) * 1000
            yield encode({"type": "status", "label": "Проверяю запрос…"})
            try:
                if stand.session(authorization) is session and session.revision == revision:
                    with collect_steps(steps), evaluation_trace.capture(stand_calls, session.number):
                        try:
                            with model_subscriber(session.number):
                                events = await respond(app, session, revision, authorization, body.message.strip(), trace)
                        except ProfileUnavailable:
                            record("handoff_decision", reason="stand_read_failed")
                            raise
                else:
                    events = []
            except ProfileUnavailable:
                trace["outcomes"].append("handoff")
                events = [message(FALLBACK, [reply("Позвать оператора", "Позовите оператора")])]
            if stand.session(authorization) is not session or session.revision != revision:
                events = [{"type": "error", "text": "Сессия изменилась. Отправьте запрос заново."}]
            if stand.read_only:
                for index, event in enumerate(events):
                    if event["type"] == "handoff":
                        events[index] = message(event["summary"] + " Передача оператору в этом режиме недоступна.")
                    elif "buttons" in event:
                        event["buttons"] = [
                            button for button in event["buttons"]
                            if button["kind"] in {"reply", "location", "route"}
                        ]
            if any(event["type"] in {"handoff", "error"} for event in events):
                events = [{key: value for key, value in event.items() if key != "followups"}
                          for event in events]
            followups = select_followups(
                trace.get("executed_tasks", ()), trace["outcomes"], events,
                kb_topic=trace.get("followup_kb_topic", ""),
            )
            if followups:
                events[-1] = {**events[-1], "followups": followups}
            trace["first_content_ms"] = (perf_counter() - start) * 1000
            for event in events:
                if event["type"] != "error" and (
                    stand.session(authorization) is not session or session.revision != revision
                ):
                    yield encode({"type": "error", "text": "Сессия изменилась. Отправьте запрос заново."})
                    break
                yield encode(event)
            trace["total_ms"] = (perf_counter() - start) * 1000
            trace["decision"] = next((name for name in ("blocked", "handoff", "clarify", "self", "off_topic")
                                      if name in trace["outcomes"]), "clarify")
            if evaluation:
                trace.update(
                    request_id=request_id, stand_calls=stand_calls,
                    model_requests=sum(step["stage"] == "provider_request" and step["transport"] == "network"
                                       for step in steps),
                    fallback_reasons=[step["reason"] for step in steps if step["stage"] == "model_fallback"],
                )
            if chat_trace:
                trace["diagnostics"] = {
                    "id": secrets.token_hex(8), "steps": steps, "route": trace.get("route", "guard"),
                    "intents": trace["intents"], "decision": trace["decision"], "diagnosis": trace["reason"],
                    "events": [event["type"] for event in events],
                    "buttons": [button["kind"] for event in events for button in event.get("buttons", ())],
                }
            app.state.metrics.append(trace)
            # История обращений — побочная запись, на ответ чата не влияет.
            try:
                store = getattr(app.state, "appeals", None)
                if (store is not None and trace["decision"] != "blocked" and not contains_secret(body.message)
                        and stand.session(authorization) is session and session.revision == revision):
                    await run_in_threadpool(
                        store.record_turn,
                        msisdn=session.number,
                        user_text=body.message.strip(),
                        events=events,
                        trace=trace,
                    )
            except Exception:
                # Исключение SQL может содержать параметры запроса с личными данными.
                logging.getLogger("uvicorn.error").error("appeals_record_failed")
            if chat_trace:
                logging.getLogger("uvicorn.error").info(
                    "motiv_chat_trace %s", json.dumps(trace["diagnostics"], ensure_ascii=False)
                )

        async def stream():
            if session.number in limits.active_chat:
                yield encode({"type": "error", "text": "Дождитесь ответа на предыдущий запрос."})
                return
            # Закрывать обращение можно после записи последнего хода.
            with limits.chat_slot(session.number):
                async for event in response_events():
                    yield event

        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        if request_id:
            headers["X-Motiv-Request-ID"] = request_id
        return StreamingResponse(stream(), media_type="text/event-stream", headers=headers)

    @app.post("/chat/proactive")
    async def proactive(authorization: Annotated[str | None, Header()] = None):
        session = checked_session(authorization)
        revision = session.revision
        try:
            profile = parse_profile(await read_stand(app, authorization, "/profile"))
            if not profile.owner_number or re.sub(r"\D", "", profile.owner_number)[-10:] != session.number:
                return None
            result = diagnose(profile)
        except (ProfileUnavailable, IncompleteBilling):
            return None
        if stand.session(authorization) is not session or revision != session.revision or result.reason == 8:
            return None
        advice, _ = diagnostic(stand, session, profile, profile_diagnosis=result, offer_changes=False)
        return {"title": "Есть ограничение мобильного интернета", "text": advice["text"],
                "button": "Разобраться в чате", "message": "Проверьте мобильный интернет"}

    if demo:
        install(app, stand)
    if official is not None:
        install_official(app, official)
    if static_dir:
        # Тот же клиент с префиксом /api можно запустить без Docker.
        @app.middleware("http")
        async def local_api_prefix(request, call_next):
            if request.scope["path"].startswith("/api/"):
                request.scope["path"] = request.scope["path"][4:]
            return await call_next(request)

        app.mount("/", StaticFiles(directory=static_dir, html=True), name="webview")
    return app


def from_env():
    secret_dir = Path(os.getenv("MOTIV_SECRETS_DIR", "/run/secrets"))
    demo = os.getenv("MOTIV_DEMO") == "1"
    trial = None
    official = None
    official_model = None
    use_deepseek = os.getenv("MOTIV_DEEPSEEK_TEST") == "1"
    use_gigachat = os.getenv("MOTIV_GIGACHAT_TEST") == "1"
    if os.getenv("MOTIV_OFFICIAL_READ") == "1" or os.getenv("MOTIV_OFFICIAL_FULL") == "1":
        if demo or use_deepseek or use_gigachat:
            raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
        official = OfficialStand.from_file(secret_dir / "motiv_stand", knowledge=KnowledgeExtension(),
                                          read_only=os.getenv("MOTIV_OFFICIAL_FULL") != "1")
        provider = os.getenv("MOTIV_OFFICIAL_MODEL", "off")
        if provider == "gigachat":
            key = (secret_dir / "gigachat_api_key").read_text(encoding="utf-8").strip()
            official_model = GigaChatTrial(key, secret_dir / "gigachat_ca")
        elif provider == "deepseek":
            key = (secret_dir / "deepseek_api_key").read_text(encoding="utf-8").strip()
            official_model = DeepSeekTrial(key)
        elif provider != "off":
            raise ValueError("Неизвестный провайдер официального стенда")
    if use_deepseek and use_gigachat:
        raise ValueError("Укажите одну модель для теста")
    if use_deepseek:
        if not demo:
            raise ValueError("Для теста DeepSeek нужны синтетические профили")
        key = (secret_dir / "deepseek_api_key").read_text(encoding="utf-8").strip()
        trial = DeepSeekTrial(key)
    if use_gigachat:
        if not demo:
            raise ValueError("Для теста GigaChat нужны синтетические профили")
        key = (secret_dir / "gigachat_api_key").read_text(encoding="utf-8").strip()
        trial = GigaChatTrial(key, secret_dir / "gigachat_ca")
    return create_app(demo=demo, model_mode=os.getenv("MOTIV_MODEL_MODE", "cascade"),
                      static_dir=os.getenv("MOTIV_STATIC_DIR"), trial=trial, official=official,
                      official_model=official_model, chat_trace=os.getenv("MOTIV_CHAT_TRACE") == "1")
