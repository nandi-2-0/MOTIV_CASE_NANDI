"""Официальный протокол чата и сервер локального демо."""

import asyncio
import json
import logging
import os
import re
import secrets
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Annotated

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

from .billing import EXTRA_DATA, IncompleteBilling, diagnose, parse_profile, rub
from .demo import DemoStand, install, local_date
from .deepseek import DeepSeekTrial
from .gigachat import GigaChatTrial
from .knowledge_extension import KnowledgeExtension
from .models import (
    TRAFFIC_EXHAUSTED, ModelRouter, OfflineLight, Route, diagnostic_retry, direct_profile_route,
    direct_refund_reference, direct_roaming_followup, direct_traffic_offer,
    handoff_grounded, payment_problem, refund_reference,
    requested_traffic_offer, roaming_followup_question, service_changes_declined, traffic_balance_requested,
)
from .appeals import install_appeals
from .official import OfficialStand, install_official
from .security import BoundedBody, RequestLimits, contains_secret, model_subscriber, security_text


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
            "activate", "deactivate", "service_price", "refund", "operator", "payments"}
CARD_FIELDS = {"balance", "tariff", "packs", "next_charge"}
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
    r"(?<![\w\d.,-])(?:\d{1,8}(?:[.,]\d{1,2})?\s*(?:₽|руб\w*\b|гб\b|гига\w*\b"
    r"|мб\b|минут\w*\b|смс\b)|\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?![\w\d-])"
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
PAYMENT_OLD = re.compile(r"\b(?:стар\w*|прошл\w*|раньше|прежн\w*)\b")
PAYMENT_TODAY = re.compile(r"\b(?:только что|сегодня\w*|сейчас|(?:недавно|\w+ минут\w* назад))\b")
PAYMENT_YESTERDAY = re.compile(r"\bвчера\w*\b")
PAYMENT_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})\b")
PAYMENT_FOLLOWUP = re.compile(
    r"(?:а )?(?:он|новый(?: перевод| платеж)?|сегодняшний) (?:пришел|дошел|поступил)"
)
PRICE_REQUEST = re.compile(
    r"\b(?:(?:скажи|покажи|назови|уточни)\w*\s+(?:мне\s+)?(?:цену|стоимость)"
    r"|сколько\s+(?:это\s+)?стоит)\s*[.!?]*$", re.I,
)
CHAT_CONFIRMATION = re.compile(
    r"\bподтвержда\w*\b[^.!?]{0,40}\b(?:код|смс|sms)\b\s*[:=–—-]?\s*\d{3,8}\s*[.!?]*$", re.I,
)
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


def read_card(profile, intents, *, traffic_only=False):
    rows = []
    if "tariff" in intents:
        rows += [("Тариф", profile.tariff_name), ("Абонентская плата", profile.fee)]
    if "balance" in intents or "tariff" in intents:
        rows.append(("Баланс", profile.balance))
    if "next_charge" in intents or "tariff" in intents:
        rows.append(("Следующее списание", profile.next_charge))
    if "packs" in intents and traffic_only and "tariff" not in intents:
        remaining = profile.packs.get("ГБ")
        rows.append(("Остаток", f"{remaining.normalize():f} ГБ" if remaining is not None else "Нет данных об остатке интернета"))
    elif "packs" in intents or "tariff" in intents:
        rows.extend(("Остаток", f"{value.normalize():f} {unit}") for unit, value in profile.packs.items())
        if not profile.packs:
            rows.append(("Остатки пакетов", None))
    values = [{"label": label, "value": "Нет данных" if value is None
               else rub(value) if isinstance(value, int) else value} for label, value in rows]
    return {"type": "card", "title": "Данные абонента", "rows": values}


def operator(summary, question, profile, intent, checked=()):
    balance = f" Баланс {rub(profile.balance)}." if profile and profile.balance is not None else ""
    return {"type": "handoff", "summary": summary + balance, "question": question,
            "checked": list(checked), "intent": intent}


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


def topup(amount):
    return {"kind": "topup", "label": f"Пополнить на {rub(amount)}", "amount": amount / 100}


def diagnostic(stand, session, profile, *, offer_changes=True):
    result = diagnose(profile)
    details = {
        1: "Действуют региональные ограничения. Срок снятия пока неизвестен.",
        2: "На SIM действует период охлаждения. Чтобы восстановить доступ, пройдите проверку.",
        4: "Пакет интернета исчерпан, поэтому скорость снижена.",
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
        buttons.append({"kind": "link", "label": "Доступные сервисы", "url": "./guide/allowlist"})
    elif reason == 2:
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
        if (service.id == 1740 and re.search(r"\b3 гб\b", text)
            and not re.search(r"\d[.,]\s*3\s*гб", query.casefold()))
        or (service.id != 1740 and normalized(service.name) in text)
        or (
            (parts := aliases.get(service.id)) and all(any(word.startswith(part) for word in terms) for part in parts)
        )
    ]


def services_for(stand, session, profile, action, query):
    matched = matching_services(profile, query)
    if not matched:
        return message("Уточните название услуги, которой хотите управлять."), "clarify"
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


def matching_operations(profile, date, amount):
    operations = profile.operations
    if operations is None:
        raise IncompleteBilling
    return [op for op in operations if (date is None or op.date == date)
            and (amount is None or op.amount == amount)]


def charge_facts(stand, session, profile, date, amount, *, offer_changes=True):
    operations = matching_operations(profile, date, amount)
    if not operations:
        return ["В доступной детализации подходящих списаний нет."], [], operations
    facts = [f"Всего списано {rub(sum(op.amount for op in operations))}." if date is not None or amount is not None else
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


async def read_stand(app, authorization, path, **params):
    # У агента есть только эти две операции, обе читающие.
    if path not in {"/profile", "/kb/search"}:
        raise ValueError("Недопустимый метод агента")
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
            raise ProfileUnavailable from exc
    if not isinstance(payload, dict):
        raise ProfileUnavailable
    return payload


def related_knowledge(article):
    parts = []
    for related in article.get("related", ()):
        text = f"\n{related['text']}" if related["text"] else ""
        parts.append(f"\n\n[Связанная справка: сайт МОТИВ]({related['url']}){text}")
    return "".join(parts)


async def respond(app, session, revision, authorization, text, trace):
    stand = app.state.stand
    router = app.state.router
    if protected(text, session.number) or stand.contains_credential(text, session):
        trace["outcomes"].append("blocked")
        app.state.limits.events.append({"operation": "chat", "result": "blocked"})
        return [message("Я могу помочь только с вашим аккаунтом и безопасными действиями по услугам Мотива.")]
    if ACCOUNT_SWITCH.search(normalized(text)):
        trace["outcomes"].append("blocked")
        return [message("Сменить абонента можно через меню приложения. Чат работает с текущим входом.")]
    if CHAT_CONFIRMATION.search(text):
        trace.update(route="rules")
        trace["outcomes"].append("blocked")
        return [message("Действие не выполнено. Коды подтверждения в чате не принимаются.")]

    service_declined = service_changes_declined(text)
    traffic_offer = requested_traffic_offer(text)
    retry_diagnostic = bool(session.diagnostic_step and diagnostic_retry(text))
    route = direct_profile_route(text) or direct_roaming_followup(text, session.previous_kb)
    payment_followup = "payments" in session.previous and bool(PAYMENT_FOLLOWUP.fullmatch(normalized(text)))
    if route is None and payment_followup:
        route = Route(("payments",), False, "", "rules", (), 0)
    if route is None and service_declined and PRICE_REQUEST.search(text):
        route = Route(("service_price",), False, text, "rules", (), 0)
    if route is None and traffic_offer and direct_traffic_offer(text):
        route = Route(("packs",), False, "", "rules", (), 0)
    if route is None and direct_refund_reference(text):
        route = Route(("refund",), False, "", "rules", (), 0)
    if route is None and retry_diagnostic:
        route = Route(("operator",), False, "", "rules", (), 0)
    if route is None:
        previous = session.previous if session.previous_kb == "роуминг" else tuple(
            intent for intent in session.previous if intent != "kb"
        )
        if private_for_model(text):
            router = app.state.offline_router
        route = await router.route(text, previous)
    if traffic_offer and not {"packs", "service_price"}.intersection(route.intents):
        route = replace(route, intents=tuple(intent for intent in route.intents if intent != "clarify") + ("packs",))
    supplemental_query = None
    knowledge = getattr(stand, "knowledge", None)
    if knowledge is not None and (
        "kb" in route.intents or (route.intents == ("clarify",) and route.source != "rules")
        or (route.intents == ("operator",) and not handoff_grounded(text, session.previous, "operator"))
    ):
        supplemental_query = knowledge.search(text, session.region, precise=True)
        if supplemental_query and "kb" not in route.intents:
            route = replace(route, intents=("kb",), source="rules", kb_query=supplemental_query["title"])
    trace.update(intents=list(route.intents), classified_intents=list(route.classified_intents),
                 route=route.source, retries=route.retries)
    trace["calls"].extend(asdict(call) for call in route.calls)
    intents = route.intents
    charge_date = route.date_mentioned
    if route.yesterday and charge_date is None:
        charge_date = local_date() - timedelta(days=1)
    if charge_date is None and {"charges", "refund"}.intersection(intents) and re.search(r"\bсегодня\b", normalized(text)):
        charge_date = local_date()
    scope = (charge_date, route.amount_mentioned)
    profile = None
    if PERSONAL.intersection(intents):
        trace["reads"].append("profile")
        profile = parse_profile(await read_stand(app, authorization, "/profile"))
        if profile.owner_number is None or re.sub(r"\D", "", profile.owner_number)[-10:] != session.number:
            raise ProfileUnavailable

    events = []
    condition_feedback = service_condition(text, profile) if profile else None
    allow_service_offers = not service_declined and not condition_feedback
    outcomes = trace["outcomes"]
    card_sent = False
    diagnostic_step = ""
    for intent in intents:
        outcome = "self"
        try:
            if intent in CARD_FIELDS:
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
                    events.append(read_card(profile, intents, traffic_only=traffic_balance_requested(text)))
                card_sent = True
            elif intent == "diagnose":
                event, trace["reason"] = diagnostic(stand, session, profile, offer_changes=allow_service_offers)
                diagnostic_step = "точка доступа (APN)" if trace["reason"] == 8 else "предыдущая рекомендация"
                events.append(event)
            elif intent == "charges":
                if session.revision == revision:
                    session.last_charge_scope = (None, None)
                    session.shown_operations = ()
                facts, buttons, operations = charge_facts(stand, session, profile, *scope, offer_changes=allow_service_offers)
                synthesis = await router.synthesize(text, tuple(facts))
                trace["calls"].extend(asdict(call) for call in synthesis.calls)
                trace["retries"] += synthesis.retries
                events.append({**message("\n".join(synthesis.facts)), "buttons": buttons})
                if session.revision == revision:
                    session.last_charge_scope = scope
                    session.shown_operations = tuple(operations)
            elif intent == "payments":
                paid_on, amount = session.last_payment_scope if payment_followup else payment_scope(text)
                if payment_followup and normalized(text).removeprefix("а ").startswith("сегодняшний "):
                    paid_on = local_date()
                summary, _ = payment_summary(profile, (paid_on, amount), for_customer=True, lookup=True)
                events.append(message(summary))
                if session.revision == revision:
                    session.last_payment_scope = (paid_on, amount)
            elif intent == "service_price":
                services = matching_services(profile, route.service_query)
                if len(services) == 1:
                    service = services[0]
                    events.append(message(f"«{service.name}» стоит {rub(service.price)}. {service.conditions}".strip()))
                else:
                    events.append(message("Для какой услуги показать стоимость?"))
                    outcome = "clarify"
            elif intent in {"activate", "deactivate"}:
                if stand.read_only:
                    events.append(message("В этом режиме можно проверить данные. Изменение услуг пока недоступно."))
                elif service_declined:
                    events.append(message("Услуги оставлю без изменений."))
                elif condition_feedback:
                    events.append(message(condition_feedback))
                else:
                    queries = [query for verb, query in route.service_queries if verb == intent]
                    for query in queries or [route.service_query or text]:
                        event, outcome = services_for(stand, session, profile, intent, query)
                        events.append(event)
            elif intent in {"refund", "operator"}:
                if not (intent == "operator" and retry_diagnostic) and not handoff_grounded(text, session.previous, intent):
                    events.append(message("Уточните, с чем помочь, или подтвердите, что нужен оператор.",
                                          [reply("Позвать оператора", "Позовите оператора")]))
                    outcomes.append("clarify")
                    continue
                question = "Проверка и возврат списания" if intent == "refund" else "Обращение по услугам Мотива"
                summary = "Абонент просит оспорить списание." if intent == "refund" else "Нужна помощь оператора."
                checked = ["профиль абонента"]
                norm = normalized(text)
                payment_refund = intent == "refund" and bool(re.search(r"\b(?:платеж\w*|пополнен\w*)\b", norm))
                missing_payment = intent == "operator" and payment_problem(text)
                if missing_payment:
                    summary, payment_checked = payment_summary(profile, payment_scope(text), for_customer=stand.read_only)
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
                    scope == (None, None) or OPERATION_ORDINAL.search(norm)
                ):
                    selected = referenced_operation(session, profile, text)
                    if selected is None or selected not in matching_operations(profile, *scope):
                        events.append(message("Какое списание нужно проверить? Укажите его дату и сумму."))
                        outcomes.append("clarify")
                        continue
                    summary += f" {selected.date:%d.%m.%Y} — {selected.title}, {rub(selected.amount)}."
                    checked.append("детализация")
                elif intent == "refund" and profile.operations is not None:
                    refund_scope = (session.last_charge_scope if scope == (None, None)
                                    and "charges" in session.previous else scope)
                    ops = matching_operations(profile, *refund_scope) if refund_scope != (None, None) else []
                    if ops:
                        summary += f" Сумма операций {rub(sum(op.amount for op in ops))}."
                    checked.append("детализация")
                if "handoff" not in outcomes:
                    if missing_payment and stand.read_only:
                        events.append(message(summary + " Если деньги списались, обратитесь в поддержку с чеком перевода."))
                    else:
                        events.append(operator(summary, question, profile, intent, checked))
                outcome = "handoff"
            elif intent == "kb":
                query = route.kb_query or "настройки APN режим модема"
                query_to_stand = supplemental_query["title"] if supplemental_query else query
                context = {"question": text} if knowledge is not None and len(text) <= 250 else {}
                trace["reads"].append("kb/search")
                result = await read_stand(app, authorization, "/kb/search", q=query_to_stand, limit=1, **context)
                articles = result.get("results", [])
                if articles and articles[0].get("source") == "website":
                    article = articles[0]
                    answer = article["text"] or "Нашёл справку по теме на сайте МОТИВ."
                    answer += f"\n\n[Источник: сайт МОТИВ]({article['url']})"
                    events.append(message(answer + related_knowledge(article)))
                elif articles and articles[0].get("text"):
                    answer = articles[0]["text"]
                    if supplement := result.get("supplement"):
                        if supplement.get("direct_match") and supplement.get("text"):
                            answer += f"\n\nДополнение с сайта МОТИВ\n{supplement['text']}"
                        answer += f"\n\n[Дополнительно: справка на сайте МОТИВ]({supplement['url']})"
                        answer += related_knowledge(supplement)
                    if query == "роуминг" and re.search(r"\b(?:сколько|цен\w*|стои\w*|возьмут)\b", normalized(text)):
                        answer += " В доступной справке нет подтверждённой стоимости для вашей поездки."
                    events.append(message(answer))
                else:
                    events.append(operator("В базе знаний нет подтверждённого ответа.", "Справка по услугам",
                                           None, intent, ["база знаний"]))
                    outcome = "handoff"
            elif intent == "off_topic":
                events.append(message("Я помогаю с услугами Мотива: тарифом, связью и списаниями."))
                outcome = "off_topic"
            else:
                events.append(message("Что вас интересует в Турции, например мобильная связь в поездке?"
                                      if roaming_followup_question(text) else CLARIFY))
                outcome = "clarify"
        except IncompleteBilling:
            events.append(operator("Для ответа не хватает данных в профиле.", "Проверка данных абонента",
                                   profile, intent, ["профиль абонента"]))
            outcome = "handoff"
        outcomes.append(outcome)

    if session.revision == revision and any(intent not in {"clarify", "off_topic"} for intent in intents):
        session.previous = tuple(intent for intent in intents if intent not in {"clarify", "off_topic"})
        session.previous_kb = route.kb_query if "kb" in intents else ""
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
    return events


def create_app(*, demo=False, model_mode="cascade", router=None, static_dir=None, trial=None, official=None,
               official_model=None, chat_trace=False):
    if official is not None and (demo or trial is not None):
        raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
    if trial is not None and (not demo or router is not None):
        raise ValueError("Живая модель доступна только в отдельном тесте с синтетическими профилями")
    app = FastAPI(title="Мотив · локальный агент")
    # Локально фронт и агент на разных портах → нужен CORS. В проде same-origin /api — MOTIV_CORS_ORIGINS=.
    cors_default = "http://localhost:3000,http://127.0.0.1:3000"
    cors_origins = [o.strip() for o in os.getenv("MOTIV_CORS_ORIGINS", cors_default).split(",") if o.strip()]
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )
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
    app.add_middleware(BoundedBody)
    app.state.limits = RequestLimits()
    app.state.demo = DemoStand() if demo else None
    app.state.stand = stand = official if official is not None else app.state.demo
    app.state.router = ModelRouter(mode="strong", strong=trial, timeout=getattr(trial, "turn_timeout", 9)) if trial is not None else (
        router or ModelRouter(mode=model_mode)
    )
    app.state.offline_router = ModelRouter(mode=model_mode)
    if official_model is not None:
        if official is None:
            raise ValueError("Для этой настройки модели нужен официальный стенд")
        app.state.router = ModelRouter(light=OfflineLight(review_unknown=True), strong=official_model,
                                       timeout=getattr(official_model, "turn_timeout", 9))
    app.state.metrics = deque(maxlen=1024)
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
        if official is not None:
            result["stand"] = "official_read_only"
        if getattr(app.state, "appeals", None) is not None:
            result["appeals"] = True
        return result

    diagnostics_token = os.getenv("MOTIV_DIAGNOSTICS_TOKEN", "").strip()

    @app.get("/internal/status", include_in_schema=False)
    async def diagnostics(authorization: Annotated[str | None, Header()] = None):
        if not diagnostics_token:
            raise HTTPException(404, "Не найдено")
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.casefold() != "bearer" or not secrets.compare_digest(token.encode(), diagnostics_token.encode()):
            raise HTTPException(401, "Требуется служебный токен")
        result = {}
        if official_model is not None:
            result["model"] = official_model.status()
        if trial is not None:
            result[getattr(trial, "status_key", "deepseek_trial")] = trial.status()
            if app.state.metrics:
                trace = app.state.metrics[-1]
                result["last_chat"] = {
                    "route": trace.get("route", "guard"), "decision": trace["decision"],
                    "intents": trace["intents"], "reason": trace["reason"],
                    "first_status_ms": trace["first_status_ms"], "first_content_ms": trace["first_content_ms"],
                    "model_errors": [call["error"] for call in trace["calls"] if call["error"]],
                }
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
        start = perf_counter()
        trace = {"intents": [], "outcomes": [], "reason": None, "calls": [], "retries": 0, "reads": []}

        def encode(event):
            return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        async def stream():
            if session.number in limits.active_chat:
                yield encode({"type": "error", "text": "Дождитесь ответа на предыдущий запрос."})
                return
            with limits.chat_slot(session.number):
                trace["first_status_ms"] = (perf_counter() - start) * 1000
                yield encode({"type": "status", "label": "Проверяю запрос…"})
                try:
                    if stand.session(authorization) is session and session.revision == revision:
                        with model_subscriber(session.number):
                            events = await respond(app, session, revision, authorization, body.message.strip(), trace)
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
                        event["buttons"] = [button for button in event["buttons"] if button["kind"] == "reply"]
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
                details = {key: trace[key] for key in ("route", "classified_intents", "intents", "reason",
                           "calls", "reads", "decision") if key in trace}
                details["events"] = [event["type"] for event in events]
                details["card_fields"] = [
                    row["label"] for event in events if event["type"] == "card" for row in event["rows"]
                ]
                logging.getLogger("uvicorn.error").info("motiv_chat_trace %s", json.dumps(details, ensure_ascii=False))

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/chat/proactive")
    async def proactive(authorization: Annotated[str | None, Header()] = None):
        checked_session(authorization)
        return None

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
    if os.getenv("MOTIV_OFFICIAL_READ") == "1":
        if demo or use_deepseek or use_gigachat:
            raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
        official = OfficialStand.from_file(secret_dir / "motiv_stand", knowledge=KnowledgeExtension())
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
