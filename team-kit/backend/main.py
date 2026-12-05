"""Официальный протокол чата и сервер локального демо."""

import asyncio
import json
import os
import re
import unicodedata
from collections import deque
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from time import perf_counter
from typing import Annotated

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .billing import IncompleteBilling, diagnose, parse_profile, rub
from .demo import DemoStand, install, local_date
from .deepseek import DeepSeekTrial
from .gigachat import GigaChatTrial
from .knowledge_extension import KnowledgeExtension
from .models import ModelRouter, OfflineLight, Route, direct_profile_route, direct_roaming_followup, handoff_grounded, service_changes_declined
from .official import OfficialStand, install_official
from .security import BoundedBody, RequestLimits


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
            "activate", "deactivate", "refund", "operator"}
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
    clean = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    clean = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in clean)
    folded = clean.casefold().replace("ё", "е")
    return bool(GUARD.search(folded) or OFF_TASK.search(folded)) or any(
        re.sub(r"\D", "", match.group())[-10:] != number for match in PHONE.finditer(clean)
    )


def normalized(text):
    return re.sub(r"[^\w]+", " ", text.casefold().replace("ё", "е")).strip()


def read_card(profile, intents):
    rows = []
    if "tariff" in intents:
        rows += [("Тариф", profile.tariff_name), ("Абонентская плата", profile.fee)]
    if "balance" in intents or "tariff" in intents:
        rows.append(("Баланс", profile.balance))
    if "next_charge" in intents or "tariff" in intents:
        rows.append(("Следующее списание", profile.next_charge))
    if "packs" in intents or "tariff" in intents:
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


def diagnostic(stand, session, profile):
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
               if (button := service_button(stand, session, profile, key, action))]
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


def services_for(stand, session, profile, action, query):
    text = normalized(query)
    if re.search(r"\b(?:три|трешку)\s+гиг\w*\b", text):
        text = re.sub(r"\b(?:три|трешку)\s+гиг\w*\b", "3 гб", text)
    terms = text.split()
    aliases = {1244: ("мобильн", "интернет"), 2027: ("доступн", "интернет"),
               1249: ("перезагруз",), 5: ("роуминг",)}
    matched = [
        service for service in profile.services.values()
        if (service.id == 1740 and re.search(r"\b3 гб\b", text)
            and not re.search(r"\d[.,]\s*3\s*гб", query.casefold()))
        or (service.id != 1740 and normalized(service.name) in text)
        or (
            (parts := aliases.get(service.id)) and all(any(word.startswith(part) for word in terms) for part in parts)
        )
    ]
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
    normalized_text = normalized(text)
    conditions = re.findall(r"\b(?:если|при условии|только когда)\b", normalized_text)
    if not conditions:
        return None
    alternatives = re.split(
        r"[,;]\s*а\s+если\s+(?:они\s+)?есть\s*[-–—,]?\s*(?:скажи(?:те)?|покажи(?:те)?)\s+сколько[.!?]*\s*$",
        text.casefold(), maxsplit=1,
    )
    if len(alternatives) == 2:
        text = alternatives[0]
        normalized_text = normalized(text)
        conditions = re.findall(r"\b(?:если|при условии|только когда)\b", normalized_text)
    if re.search(r"\bесли\s+(?:гигов|трафика|гб)\s+(?:ноль|0)\s*(?=[,;.!?—–-]|$)", text.casefold()):
        text = re.sub(r"\bесли\s+(?:гигов|трафика|гб)\s+(?:ноль|0)\b", "если ноль трафика", text, flags=re.I)
    if len(conditions) != 1 or not re.search(
        r"\bесли\s+(?:там\s+)?(?:ноль|0)\s+(?:трафика|гб|гигабайтов)\s*(?=[,;.!?—–-]|$)",
        text.casefold(),
    ) or re.search(r"\b(?:или|либо|иначе|но)\b", normalized_text):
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


def charge_facts(stand, session, profile, date, amount):
    operations = matching_operations(profile, date, amount)
    if not operations:
        return ["В доступной детализации подходящих списаний нет."], []
    facts = [f"Всего списано {rub(sum(op.amount for op in operations))}." if date is not None or amount is not None else
             f"Всего в доступной детализации списано {rub(sum(op.amount for op in operations))}."]
    facts.extend(f"{op.date:%d.%m.%Y} — {op.title}, {rub(op.amount)}." for op in operations)
    buttons = [
        button for key in dict.fromkeys(op.service_id for op in operations if op.service_id is not None)
        if (button := service_button(stand, session, profile, key, "deactivate"))
    ]
    return facts, buttons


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
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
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

    route = direct_profile_route(text) or direct_roaming_followup(text, session.previous_kb)
    if route is None:
        previous = session.previous if session.previous_kb == "роуминг" else tuple(
            intent for intent in session.previous if intent != "kb"
        )
        if stand.read_only and re.search(r"\d|@|https?://|парол|паспорт|код из смс|токен", normalized(text)):
            router = app.state.offline_router
        route = await router.route(text, previous)
    supplemental_query = None
    knowledge = getattr(stand, "knowledge", None)
    if knowledge is not None and (
        "kb" in route.intents or route.intents == ("clarify",)
        or (route.intents == ("operator",) and not handoff_grounded(text, session.previous, "operator"))
    ):
        supplemental_query = knowledge.search(text, session.region, precise=True)
        if supplemental_query and "kb" not in route.intents:
            route = Route(("kb",), False, "", "rules", (), 0, kb_query=supplemental_query["title"])
    trace.update(intents=list(route.intents), route=route.source, retries=route.retries)
    trace["calls"].extend(asdict(call) for call in route.calls)
    intents = route.intents
    charge_date = route.date_mentioned
    if route.yesterday and charge_date is None:
        charge_date = local_date() - timedelta(days=1)
    if charge_date is None and "charges" in intents and re.search(r"\bсегодня\b", normalized(text)):
        charge_date = local_date()
    scope = (charge_date, route.amount_mentioned)
    profile = None
    if PERSONAL.intersection(intents):
        profile = parse_profile(await read_stand(app, authorization, "/profile"))
        if profile.owner_number is None or re.sub(r"\D", "", profile.owner_number)[-10:] != session.number:
            raise ProfileUnavailable

    events = []
    condition_feedback = service_condition(text, profile) if profile else None
    service_declined = service_changes_declined(text)
    outcomes = trace["outcomes"]
    card_sent = False
    for intent in intents:
        outcome = "self"
        try:
            if intent in CARD_FIELDS:
                if card_sent:
                    continue
                events.append(read_card(profile, intents))
                card_sent = True
            elif intent == "diagnose":
                event, trace["reason"] = diagnostic(stand, session, profile)
                events.append(event)
            elif intent == "charges":
                facts, buttons = charge_facts(stand, session, profile, *scope)
                synthesis = await router.synthesize(text, tuple(facts))
                trace["calls"].extend(asdict(call) for call in synthesis.calls)
                trace["retries"] += synthesis.retries
                events.append(message("\n".join(synthesis.facts), buttons))
                if session.revision == revision:
                    session.last_charge_scope = scope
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
                if not handoff_grounded(text, session.previous, intent):
                    events.append(message("Уточните, с чем помочь, или подтвердите, что нужен оператор.",
                                          [reply("Позвать оператора", "Позовите оператора")]))
                    outcomes.append("clarify")
                    continue
                question = "Проверка и возврат списания" if intent == "refund" else "Обращение по услугам Мотива"
                summary = "Абонент просит оспорить списание." if intent == "refund" else "Нужна помощь оператора."
                checked = ["профиль абонента"]
                if intent == "refund" and profile.operations is not None:
                    refund_scope = (session.last_charge_scope if scope == (None, None)
                                    and "charges" in session.previous else scope)
                    ops = matching_operations(profile, *refund_scope)
                    if ops:
                        summary += f" Сумма операций {rub(sum(op.amount for op in ops))}."
                    checked.append("детализация")
                if "handoff" not in outcomes:
                    events.append(operator(summary, question, profile, intent, checked))
                outcome = "handoff"
            elif intent == "kb":
                query = route.kb_query or "настройки APN режим модема"
                query_to_stand = supplemental_query["title"] if supplemental_query else query
                context = {"question": text} if knowledge is not None and len(text) <= 250 else {}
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
                events.append(message(CLARIFY))
                outcome = "clarify"
        except IncompleteBilling:
            events.append(operator("Для ответа не хватает данных в профиле.", "Проверка данных абонента",
                                   profile, intent, ["профиль абонента"]))
            outcome = "handoff"
        outcomes.append(outcome)

    if session.revision == revision and any(intent not in {"clarify", "off_topic"} for intent in intents):
        session.previous = tuple(intent for intent in intents if intent not in {"clarify", "off_topic"})
        session.previous_kb = route.kb_query if "kb" in intents else ""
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
               official_model=None):
    if official is not None and (demo or trial is not None):
        raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
    if trial is not None and (not demo or router is not None):
        raise ValueError("Живая модель доступна только в отдельном тесте с синтетическими профилями")
    app = FastAPI(title="Мотив · локальный агент", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BoundedBody)
    app.state.limits = RequestLimits()
    app.state.demo = DemoStand() if demo else None
    app.state.stand = stand = official if official is not None else app.state.demo
    app.state.router = ModelRouter(mode="strong", strong=trial, timeout=getattr(trial, "turn_timeout", 9)) if trial is not None else (
        router or ModelRouter(mode=model_mode)
    )
    app.state.offline_router = app.state.router
    if official_model is not None:
        if official is None:
            raise ValueError("Для этой настройки модели нужен официальный стенд")
        app.state.router = ModelRouter(light=OfflineLight(review_unknown=True), strong=official_model,
                                       timeout=getattr(official_model, "turn_timeout", 9))
    app.state.metrics = deque(maxlen=1024)
    app.state.stand_transport = httpx.ASGITransport(app=app) if stand is not None else None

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
        trace = {"intents": [], "outcomes": [], "reason": None, "calls": [], "retries": 0}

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
    demo = os.getenv("MOTIV_DEMO") == "1"
    trial = None
    official = None
    official_model = None
    use_deepseek = os.getenv("MOTIV_DEEPSEEK_TEST") == "1"
    use_gigachat = os.getenv("MOTIV_GIGACHAT_TEST") == "1"
    if os.getenv("MOTIV_OFFICIAL_READ") == "1":
        if demo or use_deepseek or use_gigachat:
            raise ValueError("Официальный стенд запускается отдельно от демо и живых моделей")
        official = OfficialStand.from_file("/run/secrets/motiv_stand", knowledge=KnowledgeExtension())
        provider = os.getenv("MOTIV_OFFICIAL_MODEL", "off")
        if provider == "gigachat":
            key = Path("/run/secrets/gigachat_api_key").read_text(encoding="utf-8").strip()
            official_model = GigaChatTrial(key, "/run/secrets/gigachat_ca")
        elif provider == "deepseek":
            key = Path("/run/secrets/deepseek_api_key").read_text(encoding="utf-8").strip()
            official_model = DeepSeekTrial(key)
        elif provider != "off":
            raise ValueError("Неизвестный провайдер официального стенда")
    if use_deepseek and use_gigachat:
        raise ValueError("Укажите одну модель для теста")
    if use_deepseek:
        if not demo:
            raise ValueError("Для теста DeepSeek нужны синтетические профили")
        key = Path("/run/secrets/deepseek_api_key").read_text(encoding="utf-8").strip()
        trial = DeepSeekTrial(key)
    if use_gigachat:
        if not demo:
            raise ValueError("Для теста GigaChat нужны синтетические профили")
        key = Path("/run/secrets/gigachat_api_key").read_text(encoding="utf-8").strip()
        trial = GigaChatTrial(key, "/run/secrets/gigachat_ca")
    return create_app(demo=demo, model_mode=os.getenv("MOTIV_MODEL_MODE", "cascade"),
                      static_dir=os.getenv("MOTIV_STATIC_DIR"), trial=trial, official=official,
                      official_model=official_model)
