"""Adapt authorized chat sessions and existing business rules to the standalone agent."""

import os
import re
from pathlib import Path
from time import monotonic, perf_counter

from .agent_core.contracts import Entity, Fact, ToolResult
from .agent_core.engine import Agent, BLOCKED
from .agent_core.http_model import ChatModel
from .billing import IncompleteBilling, diagnose, kopecks, parse_profile, rub
from .chat_diagnostics import record
from .knowledge_extension import SVERDLOVSK, source_link, trusted_url, words
from .official import profile_number
from .privacy import explicit_personal_data
from .security import SubscriberModelBudget, contains_secret, security_text
from .main import (
    ACCOUNT_SWITCH, CHAT_CONFIRMATION, PHONE, ProfileUnavailable, coverage_answer, diagnostic,
    local_date, message, normalized, operator, private_for_model, protected, read_card, read_stand,
    reply, service_button,
)


PROFILE_CARDS = frozenset({"balance", "tariff", "packs", "next_charge"})
HANDOFF_TASKS = frozenset({"operator", "refund", "number_block", "tariff_change"})
PROPOSAL_TASKS = frozenset({"activate", "deactivate"})
FIELDS = {"balance": "balance", "tariff": "tariff_name", "packs": "packs", "next_charge": "next_charge"}
LABELS = {
    "balance": "Баланс", "tariff": "Тариф", "packs": "Остатки пакетов", "next_charge": "Следующее списание",
    "coverage": "Расчёт оплаты", "debt": "Задолженность", "charges": "Списания", "payments": "Пополнения",
    "diagnose": "Проверка интернета", "service_options": "Каталог услуг", "service_price": "Условия услуг",
    "activate": "Подключение", "deactivate": "Отключение", "kb": "База знаний",
    "capabilities": "Возможности помощника МОТИВ",
}
CAPABILITIES = (
    "Я могу проверить баланс, тариф, остатки пакетов и операции, рассчитать пополнение, "
    "помочь с диагностикой связи и найти справку МОТИВ.\n\n"
    "Я могу предложить подключение или отключение услуги. Чтобы изменить услугу, "
    "подтвердите действие и введите код из SMS в форме приложения. "
    "Для пополнения нужно перейти к форме оплаты. Возврат и блокировку номера рассматривает поддержка. "
    "Я могу подготовить обращение оператору."
)


def configured_agent():
    number_limit = SubscriberModelBudget(int(os.getenv("MOTIV_AGENT_SUBSCRIBER_CALL_LIMIT", "60")), 300)
    if number_limit.limit <= 0:
        raise ValueError("Invalid subscriber model limit")
    provider = os.getenv("MOTIV_AGENT_PROVIDER", "deepseek")
    key_path = os.getenv("MOTIV_AGENT_KEY_FILE")
    if not key_path and provider == "deepseek":
        key_path = Path(os.getenv("MOTIV_SECRETS_DIR", "/run/secrets")) / "deepseek_api_key"
    key = Path(key_path).read_text(encoding="utf-8").strip() if key_path else ""
    timeout = float(os.getenv("MOTIV_AGENT_TURN_TIMEOUT", "36"))
    if not 0 < timeout <= 120:
        raise ValueError("Invalid turn timeout")
    calls_per_hour = int(os.getenv("MOTIV_AGENT_CALLS_PER_HOUR", "350"))
    total_limit = os.getenv("MOTIV_AGENT_TOTAL_CALL_LIMIT")
    if not total_limit and os.getenv("MOTIV_EVALUATION") == "1":
        total_limit = str(calls_per_hour)
    model = ChatModel(
        os.getenv("MOTIV_AGENT_BASE_URL", "https://api.deepseek.com"),
        os.getenv("MOTIV_AGENT_MODEL", "deepseek-flash"), provider=provider, key=key,
        timeout=float(os.getenv("MOTIV_AGENT_HTTP_TIMEOUT", "20")),
        output_tokens=int(os.getenv("MOTIV_AGENT_OUTPUT_TOKENS", "512")),
        calls_per_hour=calls_per_hour,
        call_limit=int(total_limit) if total_limit else None,
        subscriber_budget=number_limit.reserve,
    )
    return Agent(model, timeout=timeout)


class ChatTools:
    def __init__(self, app, session, revision, authorization, trace):
        self.app, self.session, self.revision = app, session, revision
        self.authorization, self.trace = authorization, trace
        self.stand = app.state.stand
        self.profile = None
        self.diagnostic_context = None

    def current(self):
        return (self.session is self.stand.session(self.authorization)
                and self.session.revision == self.revision)

    def safe(self, text):
        return (not protected(text, self.session.number, filter_off_task=False)
                and not self.stand.contains_credential(text, self.session)
                and not private_for_model(text)
                and not explicit_personal_data(text))

    def end_user_value(self, value):
        if value is None:
            return ""
        text = security_text(str(value)).strip()
        if (len(text) > 1600 or PHONE.search(text) or contains_secret(text)
                or self.stand.contains_credential(text, self.session)
                or any(char in text for char in "<>") or re.search(r"https?://|\[|\]|@", text, re.I)):
            return ""
        return text

    async def execute(self, name, args):
        if not self.current():
            return ToolResult("unavailable")
        if name == "capabilities":
            fact = Fact("policy", LABELS[name], CAPABILITIES, required=True, standalone=True)
            return ToolResult("confirmed", (fact,))
        if name in HANDOFF_TASKS - {"refund"}:
            return ToolResult("confirmed")
        if name == "service_declined":
            now = monotonic()
            pending = any(item.expires > now for group in (self.session.proposals, self.session.queries)
                          for item in group.values())
            self.session.proposals.clear()
            self.session.queries.clear()
            self.session.sms.clear()
            text = "Предложение отменено." if pending else "Действующих предложений на изменение услуг нет."
            return ToolResult("confirmed", (Fact("cancelled", "Отмена предложения", text,
                                                required=True, standalone=True),))
        if name == "kb":
            return await self.knowledge(args.query)
        try:
            if self.profile is None:
                self.trace["reads"].append("profile")
                payload = await read_stand(self.app, self.authorization, "/profile")
                if profile_number(payload) != self.session.number:
                    return ToolResult("forbidden")
                profile = parse_profile(payload)
                if not self.current():
                    return ToolResult("unavailable")
                self.profile = profile
            return self.profile_task(name, args)
        except ProfileUnavailable:
            if name == "diagnose":
                record("diagnostic_result", reason="profile_unavailable")
            return ToolResult("unavailable")
        except IncompleteBilling:
            if name == "diagnose":
                record("diagnostic_result", reason="profile_incomplete")
            return ToolResult("incomplete")

    def profile_task(self, name, args):
        profile = self.profile
        if name in PROFILE_CARDS:
            units = tuple(dict.fromkeys(args.units)) if name == "packs" else ()
            event = read_card(profile, [name], units=units)
            for row in event["rows"]:
                row["value"] = self.end_user_value(row["value"]) or "Нет данных"
            available = getattr(profile, FIELDS[name])
            known = available is not None
            if name == "packs":
                known = bool(available) and all(unit in available for unit in units)
            facts = tuple(Fact(f"field_{index}", row["label"], row["value"], card_only=True)
                          for index, row in enumerate(event["rows"], 1) if row["value"] != "Нет данных")
            return ToolResult("confirmed" if known else "incomplete", facts, presentation=event)
        if name == "diagnose":
            value = diagnose(profile)
            advice, _ = diagnostic(self.stand, self.session, profile, profile_diagnosis=value, offer_changes=False)
            self.trace["reason"] = value.reason
            step = "device_check" if value.reason == 8 else "profile"
            next_steps = ([advice["text"]] if step == "device_check" else
                          [button["label"] for button in advice.get("buttons", ())
                           if button["kind"] in {"link", "reply"}])
            self.diagnostic_context = {"step": step, "recommendations": [text for text in next_steps if self.safe(text)]}
            return ToolResult("confirmed", (Fact("diagnosis", LABELS[name], advice["text"], required=True, standalone=True),),
                              presentation=(value, args.allow_offers))
        if name == "coverage":
            status = "incomplete" if profile.balance is None or profile.fee is None else "confirmed"
            text = coverage_answer(profile, args.days, amount_only=args.amount_only)
            if args.amount_only and status == "confirmed":
                text = f"Баланс {rub(profile.balance)}. {text}"
            return ToolResult(status, (Fact("amount", LABELS[name], text, required=True, standalone=True),))
        if name == "debt":
            if profile.balance is None:
                return ToolResult("incomplete")
            debt = max(0, -profile.balance)
            return ToolResult("confirmed", (Fact("debt", LABELS[name],
                                                f"Баланс: {rub(profile.balance)}. "
                                                f"Задолженность: {rub(debt)}.", required=True, standalone=True),))
        if name in {"charges", "payments", "refund"}:
            return self.operations(name, args)
        return self.services(name, args)

    def operations(self, name, args):
        payments = name == "payments"
        rows = self.profile.payments if payments else self.profile.operations
        if rows is None:
            return ToolResult("incomplete")
        if args.reference:
            entity = self.session.dialogue.references.get(args.reference)
            if not entity or entity.kind != ("p" if payments else "o") or rows.count(entity.key) != 1:
                return ToolResult("not_found")
            rows = (entity.key,)
        amount = kopecks(args.amount)
        terms = words(args.title) if args.title and not payments else frozenset()
        items = []
        for row in rows:
            day, value = row if payments else (row.date, row.amount)
            if ((args.start and day < args.start) or (args.end and day > args.end)
                    or (amount is not None and value != amount)
                    or (terms and not terms <= words(row.title))):
                continue
            title = "Пополнение" if payments else self.end_user_value(row.title) or "Списание"
            items.append((day, value, title, row))
        if not items:
            return ToolResult("not_found")
        items.sort(key=lambda item: item[0], reverse=True)
        entities = tuple(Entity("p" if payments else "o", row,
                                f"{index}. {title if self.safe(title) else 'операция'}")
                         for index, (_, _, title, row) in enumerate(items[:8], 1))
        total = rub(sum(value for _, value, _, _ in items))
        entries = [{"label": "Всего в выбранных операциях", "value": total}]
        entries.extend({"label": f"{index}. {title}", "value": f"{day:%d.%m.%Y} · {rub(value)}"}
                       for index, (day, value, title, _) in enumerate(items[:8], 1))
        fact = Fact("total", "Сумма пополнений" if payments else "Сумма списаний", total, card_only=True)
        title = "Пополнения" if payments else "Списания"
        if len(items) > 8:
            title += " · показаны последние восемь"
        return ToolResult("confirmed", (fact,), entities, {"type": "card", "title": title, "rows": entries})

    def services(self, name, args):
        catalog = self.profile.services
        if name == "activate" and args.when == "data_exhausted":
            remaining = self.profile.packs.get("ГБ")
            if remaining is None:
                return ToolResult("incomplete")
            if remaining > 0:
                return ToolResult("confirmed", (Fact("condition", "Условие подключения",
                                                    "Пакет мобильного интернета ещё не исчерпан.",
                                                    required=True, standalone=True),))
        candidates = [s for s in catalog.values() if
                      (args.scope == "all" or args.scope == "active" and s.is_active
                       or args.scope == "available" and s.allows("activate"))]
        selected = []
        for ref in args.references:
            entity = self.session.dialogue.references.get(ref)
            if not entity or entity.kind != "s" or catalog.get(entity.key) not in candidates:
                return ToolResult("not_found")
            selected.append(catalog[entity.key])
        for title in args.names:
            terms = words(title)
            exact = [s for s in candidates if normalized(title) == normalized(s.name)]
            matches = exact or [s for s in candidates if terms and terms <= words(s.name)]
            if len(matches) != 1:
                return ToolResult("ambiguous" if matches else "not_found")
            selected.extend(matches)
        action = name in {"activate", "deactivate"}
        if (action or name == "service_price") and not selected:
            return ToolResult("ambiguous")
        if action and len(set(selected)) != 1:
            return ToolResult("ambiguous")
        if action and (not selected[0].allows(name) or self.stand.read_only):
            return ToolResult("unavailable")
        if action and (selected[0].price is None or not self.end_user_value(selected[0].conditions)):
            return ToolResult("incomplete")
        services = list(dict.fromkeys(selected or candidates))[:8]
        if not services:
            return ToolResult("not_found")
        rows, entities, facts = [], [], []
        for index, service in enumerate(services, 1):
            service_name = self.end_user_value(service.name)
            if not service_name:
                continue
            price = rub(service.price) if service.price is not None else "Цена неизвестна"
            conditions = self.end_user_value(service.conditions) or "Условия не подтверждены"
            state = "Подключена" if service.is_active else "Не подключена"
            rows.append({"label": service_name, "value": f"{price} · {state}. {conditions}"})
            label = service_name if self.safe(service_name) else f"Услуга в строке {index}"
            entities.append(Entity("s", service.id, label))
            facts.append(Fact(f"service_{index}", "Цена и условия услуги", rows[-1]["value"], label, card_only=True))
        if not rows:
            return ToolResult("incomplete")
        card = {"type": "card", "title": LABELS[name], "rows": rows}
        return ToolResult("confirmed", tuple(facts), tuple(entities), card)

    async def knowledge(self, query):
        if not self.safe(query):
            return ToolResult("incomplete")
        try:
            self.trace["reads"].append("kb/search")
            payload = await read_stand(self.app, self.authorization, "/kb/search", q=query, limit=3)
        except ProfileUnavailable:
            return ToolResult("unavailable")
        rows = payload.get("results")
        if not isinstance(rows, list):
            return ToolResult("incomplete")
        rows = [article for article in rows if isinstance(article, dict)][:3]
        if len(rows) < 3:
            self.trace["reads"].append("kb/local")
            rows.extend(self.app.state.clean_knowledge.search_top(
                query, SVERDLOVSK, limit=3 - len(rows), upstream=rows, rewrite=False,
            ))
        facts = []
        for index, article in enumerate(rows[:3], 1):
            excerpt = self.end_user_value(article.get("text") or "")
            title = self.end_user_value(article.get("title") or "")
            url = article.get("url")
            link = source_link(article) if isinstance(url, str) and trusted_url(url) else ""
            if excerpt or title and link:
                hint = title[:140] if self.safe(title) else ""
                if excerpt and self.safe(excerpt):
                    hint = f"{hint}. {excerpt[:450]}"
                facts.append(Fact(f"source_{index}", "Фрагмент справки", (excerpt or title) + link,
                                  hint, required=not facts, standalone=True))
        return ToolResult("confirmed", tuple(facts)) if facts else ToolResult("not_found")


async def respond_clean(app, session, revision, authorization, text, trace):
    start = perf_counter()
    tools = ChatTools(app, session, revision, authorization, trace)
    trace.update(route="clean", generation="guard")
    if (protected(text, session.number, filter_off_task=False)
            or app.state.stand.contains_credential(text, session)):
        trace["outcomes"].append("blocked")
        record("guard", reason="protected_input")
        return [message(BLOCKED)]
    if ACCOUNT_SWITCH.search(normalized(text)) or CHAT_CONFIRMATION.search(text):
        trace["outcomes"].append("blocked")
        record("guard", reason="use_authenticated_ui")
        return [message("Используйте меню приложения для смены аккаунта или форму подтверждения для действий.")]
    clean = PHONE.sub("мой номер", security_text(text))
    personal = explicit_personal_data(clean)
    if personal or not tools.safe(clean):
        trace.update(generation="fallback", fallback="input_privacy")
        trace["outcomes"].append("blocked" if personal else "clarify")
        record("model_fallback", reason="input_privacy")
        return [message("Переформулируйте вопрос без личных данных, кодов и ссылок.")]

    result = await app.state.clean_agent.run(clean, local_date(), session.dialogue, tools, tools.safe)
    if result.fallback:
        generation = "fallback"
    elif any(step["stage"] == "authoritative_policy" for step in result.steps):
        generation = "server_policy"
    elif any(step["stage"] == "authoritative_diagnostic" for step in result.steps):
        generation = "server_diagnostic"
    elif any(step["stage"] == "authoritative_cancellation" for step in result.steps):
        generation = "server_cancellation"
    else:
        generation = "llm" if result.draft else "guard"
    trace.update(generation=generation, fallback=result.fallback)
    for call in result.calls:
        usage = call.get("usage")
        if usage is None:
            usage = {field: call[key] for field, key in (("prompt_tokens", "input_tokens"),
                                                         ("completion_tokens", "output_tokens"))
                     if call.get(key) is not None} or None
        trace["calls"].append({**call, "latency_ms": call.get("latency_ms", call.get("ms", 0)), "usage": usage})
    trace["retries"] = len(result.calls) - len({call["task"] for call in result.calls})
    for step in result.steps:
        record(step["stage"], **{key: value for key, value in step.items() if key != "stage"})
    if result.fallback:
        record("model_fallback", reason=result.fallback)
        if result.plan and any(task.name == "diagnose" for task in result.plan.tasks):
            record("diagnostic_fallback", reason=result.fallback)
    record("agent_result", generation=trace["generation"], fallback=result.fallback,
           ms=round((perf_counter() - start) * 1000))
    if not tools.current():
        return []
    if result.plan:
        intents = list(dict.fromkeys(call.name for call in result.plan.tasks))
        if result.plan.mixed_off_topic or result.plan.decision == "off_topic":
            intents.append("off_topic")
        elif not intents and result.plan.decision == "clarify":
            intents.append("clarify")
        trace["intents"] = intents
        trace["classified_intents"] = intents.copy()
        if result.tools and any(call["task"] == "planner" and not call["simulated"] for call in result.calls):
            trace["model_plan"] = {"intents": intents}
    trace["executed_tasks"] = list(dict.fromkeys(name for name, _ in result.tools))
    show_verified_only = (
        result.fallback is not None and result.plan is not None and result.plan.decision == "self"
        and (result.fallback == "invalid_grounding"
             or any(step["stage"] == "semantic_review" for step in result.steps))
        and bool(result.tools)
        and all(name not in HANDOFF_TASKS | PROPOSAL_TASKS and tool.status == "confirmed"
                and (isinstance(tool.presentation, dict) or any(fact.required for fact in tool.facts))
                for name, tool in result.tools)
    )
    trace["outcomes"].append("self" if show_verified_only else result.decision)
    if result.decision == "blocked":
        return [message(result.text)]

    text = result.text
    if show_verified_only:
        text = "\n\n".join(fact.value for _, tool in result.tools for fact in tool.facts if fact.required)
        text = text or "Показываю подтверждённые данные."
    events = [message(text)]
    checked = []
    shown = []
    profile_card = None
    cancelled = session.dialogue.memory.get("cancelled", False) or any(
        name == "service_declined" and outcome.status == "confirmed" for name, outcome in result.tools
    )
    for name, outcome in result.tools:
        if outcome.status in {"confirmed", "incomplete", "not_found"} and name in LABELS:
            checked.append(LABELS[name])
        if isinstance(outcome.presentation, dict):
            if name in PROFILE_CARDS:
                if profile_card is None:
                    profile_card = {**outcome.presentation, "rows": []}
                    events.append(profile_card)
                for row in outcome.presentation["rows"]:
                    if row not in profile_card["rows"]:
                        profile_card["rows"].append(row)
            else:
                events.append(outcome.presentation)
            shown.append((name, outcome))
        if name == "diagnose" and outcome.presentation:
            diagnosis, allow_offers = outcome.presentation
            allow_offers = allow_offers and not cancelled
            advice, _ = diagnostic(tools.stand, session, tools.profile, profile_diagnosis=diagnosis,
                                   offer_changes=allow_offers and result.decision == "self" and not result.fallback)
            if result.fallback:
                if not show_verified_only:
                    events.append(message(advice["text"]))
            elif advice.get("buttons"):
                events[0].setdefault("buttons", []).extend(
                    button for button in advice["buttons"] if allow_offers or button["kind"] in {"link", "reply"}
                )
        if (outcome.status == "confirmed" and name in PROPOSAL_TASKS
                and result.decision == "self" and not result.fallback):
            for entity in outcome.entities:
                if button := service_button(tools.stand, session, tools.profile, entity.key, name):
                    events[0].setdefault("buttons", []).append(button)
        if result.fallback and not show_verified_only:
            events.extend(message(fact.value) for fact in outcome.facts if fact.required and name != "diagnose")
    if result.decision == "handoff" or (
        not result.fallback and any(name in HANDOFF_TASKS for name, _ in result.tools)
    ):
        trace["outcomes"].append("handoff")
        intent = next((name for name, _ in result.tools if name in HANDOFF_TASKS), "operator")
        summary = "Проверено: " + ", ".join(checked) + "." if checked else "Нужна помощь поддержки МОТИВ."
        if diagnostic_result := next((tool for name, tool in result.tools if name == "diagnose" and tool.facts), None):
            summary += " " + diagnostic_result.facts[0].value
        events.append(operator(summary, clean, None, intent, checked))
    elif result.fallback and not checked:
        events[0]["buttons"] = [reply("Позвать оператора", "Позовите оператора")]
    if result.plan:
        presented = {id(tool) for _, tool in shown}
        remembered = [(name, outcome if id(outcome) in presented else ToolResult(outcome.status, outcome.facts))
                      for name, outcome in result.tools]
        session.dialogue.remember(clean, result.plan, remembered, result.draft)
        if tools.diagnostic_context is not None:
            session.dialogue.memory["diagnostic"] = tools.diagnostic_context
    return events
