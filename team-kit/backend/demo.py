"""Локальная имитация стенда с синтетическими аккаунтами."""

import re
import secrets
from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from time import monotonic
from urllib.parse import parse_qs
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from .agent_core.contracts import Dialogue
from .billing import Operation, Service, kopecks, parse_profile, rub
from .conversation import reset_conversation
from .evaluation_trace import stand_call
from .fixtures import DEMO_PASSWORD, fixture_profiles
from .models import ROAMING_SETUP_TOPIC
from .security import SESSION_TOKEN, security_text
from .support_continuity import HotspotFacts


def local_date():
    return datetime.now(timezone(timedelta(hours=5))).date()


def error(status, code, message, **details):
    return JSONResponse({"code": code, "message": message, **details}, status)


@dataclass
class Session:
    number: str
    expires: float
    previous: tuple[str, ...] = ()
    previous_kb: str = ""
    roaming_destination: str = ""
    recent_turns: deque = field(default_factory=lambda: deque(maxlen=3))
    hotspot_facts: HotspotFacts = field(default_factory=HotspotFacts)
    last_charge_scope: tuple[date | None, int | None] = (None, None)
    last_payment_scope: tuple[date | None, int | None] = (None, None)
    pending_payment_verification: bool = False
    shown_operations: tuple[Operation, ...] = ()
    shown_service_ids: tuple[int, ...] = ()
    diagnostic_step: str = ""
    diagnostic_reason: int | None = None
    last_handoff_summary: str = ""
    support_facts: dict[str, str] = field(default_factory=dict)
    unresolved_turns: int = 0
    pending_request: str = ""
    revision: int = 0
    proposals: dict[str, "Proposal"] = field(default_factory=dict)
    queries: dict = field(default_factory=dict)
    sms: list = field(default_factory=list)
    dialogue: Dialogue = field(default_factory=Dialogue, repr=False)


@dataclass
class Proposal:
    service: Service
    action: str
    expires: float


@dataclass
class Query:
    service: Service
    action: str
    code: str
    expires: float
    attempts: int = 3


@dataclass
class Payment:
    session: Session
    amount: int
    expires: float
    paid: bool = False


class CheckIn(BaseModel):
    service_id: int = Field(strict=True, gt=0)
    action: Literal["activate", "deactivate"]
    proposal_id: str | None = Field(default=None, max_length=64)


class ConfirmIn(BaseModel):
    query_id: str = Field(max_length=64)
    verify_code: str = Field(max_length=16)


class HandoffIn(BaseModel):
    summary: str = Field(max_length=1800)
    question: str = Field(max_length=4000)
    checked: list[str] | None = Field(default=None, max_length=16)
    intent: str | None = Field(default=None, max_length=64)


class Sessions:
    read_only = False

    def __init__(self):
        self.tokens = {}

    def session(self, authorization):
        scheme, _, token = (authorization or "").partition(" ")
        session = self.tokens.get(token) if scheme.casefold() == "bearer" else None
        return session if session and session.expires > monotonic() else None

    def revoke(self, session):
        self.tokens = {key: value for key, value in self.tokens.items() if value is not session}
        session.expires = 0
        session.dialogue = Dialogue()
        session.revision += 1


class DemoStand(Sessions):
    def __init__(self, *, evaluation=False):
        super().__init__()
        self.seed = fixture_profiles(local_date())
        if evaluation:
            fixture = deepcopy(self.seed["9000000011"])
            day = (local_date() - timedelta(days=2)).isoformat()
            operations = [
                {"date": day, "title": title, "type": category, "price": amount}
                for title, category, amount in (
                    ("Разовый звонок", "call", 187),
                    ("Пакет сообщений", "sms", 187),
                    ("Пакет минут", "fee", 369),
                )
            ]
            fixture["billing"]["payment"] = [{"date": day, "sum": 187}]
            for number, rows in (("9000000014", operations), ("9000000015", operations[::2])):
                profile = deepcopy(fixture)
                profile["owner"]["msisdn"] = number
                profile["detalization"]["operations"] = rows
                self.seed[number] = profile
        self.profiles = deepcopy(self.seed)
        self.refresh = {}
        self.journal = []
        self.payments = {}
        self.topped = {}
        self.tickets = {}

    def log(self, method, path, session=None):
        stand_call(method, path, session.number if session else None)
        self.journal.append({"method": method, "path": path})
        if len(self.journal) > 4096:
            del self.journal[:1024]

    def contains_credential(self, text, session):
        text = security_text(text)
        now = monotonic()
        return bool(SESSION_TOKEN.search(text)) or any(
            query.expires > now and query.code in text for query in session.queries.values()
        )

    def proposal(self, session, service, action):
        session.proposals = {
            key: value for key, value in session.proposals.items() if value.expires > monotonic()
        }
        if len(session.proposals) >= 100:
            session.proposals.pop(next(iter(session.proposals)))
        key = secrets.token_urlsafe(24)
        session.proposals[key] = Proposal(service, action, monotonic() + 600)
        return key

    def limit(self, number):
        topped = self.topped.get(number, 0)
        return {"limit_rub": 15000, "topped_up_rub": topped / 100, "left_rub": (1500000 - topped) / 100}

    def invalidate(self, number):
        for session in self.tokens.values():
            if session.number == number:
                reset_conversation(session)
                session.queries.clear()
                session.sms.clear()


KB = {
    "настройки apn режим модема": ("Настройки мобильного интернета", "В настройках мобильной сети проверьте, что выбрана SIM Мотива и включена передача данных. Проверьте точку доступа по инструкции оператора и перезапустите соединение."),
    "роуминг": ("Роуминг", "Перед поездкой проверьте доступность роуминга и условия для страны назначения. Тарифы за пределами домашнего региона зависят от страны и тарифа."),
    ROAMING_SETUP_TOPIC: (
        "Как пользоваться интернетом в роуминге?",
        "Включите «Роуминг данных» в настройках мобильной сети для SIM МОТИВ. "
        "Если телефон запрашивает точку доступа (APN), укажите inet.ycc.ru. "
        "До включения проверьте условия для страны поездки. "
        "[Инструкция МОТИВ](https://motivtelecom.ru/sverdlovsk_oblast/support#faq-category-12)",
    ),
    "белые списки": ("Региональные ограничения", "При региональных ограничениях доступны сервисы из опубликованного списка. Срок восстановления зависит от решения уполномоченных органов."),
}


def install(app: FastAPI, stand: DemoStand):
    limits = app.state.limits
    def auth(req):
        return stand.session(req.headers.get("authorization"))

    def expired():
        return error(401, 10121, "Сессия истекла, войдите заново")

    @app.post("/oauth/token")
    async def token(req: Request):
        stand.log("POST", "/oauth/token")
        # Это публичные параметры локальной имитации.
        if req.headers.get("authorization") != "Basic ZGVtbzpkZW1v":
            return error(401, 10111, "Неверный доступ демостенда")
        try:
            values = parse_qs((await req.body()).decode("utf-8", errors="replace"), max_num_fields=8)
        except ValueError:
            return error(400, 10110, "Неверные данные для входа")
        now = monotonic()
        stand.tokens = {key: value for key, value in stand.tokens.items() if value.expires > now}
        stand.refresh = {key: value for key, value in stand.refresh.items() if value[1].expires + 86400 > now}
        grant = values.get("grant_type", [""])[0]
        if grant == "refresh_token":
            entry = stand.refresh.pop(values.get("refresh_token", [""])[0], None)
            if entry is None:
                return error(400, 10110, "Неверный токен обновления")
            old, session = entry
            stand.tokens.pop(old, None)
        else:
            number = values.get("username", [""])[0]
            if grant != "password" or values.get("password") != [DEMO_PASSWORD]:
                return error(400, 10110, "Неверные данные для входа")
            if number == "9000000012":
                return error(403, 10003, "Номер отключён")
            if number == "9000000013":
                return error(403, 10030, "Корпоративный абонент")
            if number not in stand.profiles:
                return error(400, 10110, "Абонент не найден")
            limits.check("login", 30, 60, number)
            if sum(value.number == number for _, value in stand.refresh.values()) >= 32:
                limits.reject("subscriber_sessions")
            if len(stand.refresh) >= 512:
                limits.reject("active_sessions")
            session = Session(number, 0)
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session.expires = monotonic() + 3600
        stand.tokens[access] = session
        stand.refresh[refresh] = (access, session)
        return {"access_token": access, "refresh_token": refresh, "token_type": "bearer",
                "expires_in": 3600, "scope": "trust", "tmp_password_sign": False}

    @app.post("/session/logout")
    async def logout(req: Request):
        if session := auth(req):
            stand.revoke(session)
            stand.refresh = {key: value for key, value in stand.refresh.items() if value[1] is not session}
        return {"ok": True}

    @app.get("/profile")
    async def profile(req: Request):
        session = auth(req)
        if not session:
            return expired()
        stand.log("GET", "/profile", session)
        return {**stand.profiles[session.number], "payment_limit": stand.limit(session.number)}

    @app.get("/kb/search")
    async def knowledge(req: Request, q: str, limit: int = 5):
        session = auth(req)
        if not session:
            return expired()
        stand.log("GET", "/kb/search", session)
        query = q.casefold().strip()
        article = KB.get(query) or (KB.get("роуминг") if query.startswith("роуминг ") else None)
        return {"results": [{"article_id": q, "title": article[0], "section": "Демо",
                             "text": article[1], "score": 1, "url": ""}] if article and limit > 0 else []}

    @app.post("/services/check")
    async def check(req: Request, body: CheckIn):
        if not (session := auth(req)):
            return expired()
        limits.check("service_check", 12, 300, session.number)
        stand.log("POST", "/services/check", session)
        proposal = session.proposals.get(body.proposal_id)
        if (not proposal or proposal.service.id != body.service_id
                or proposal.action != body.action or proposal.expires <= monotonic()):
            return error(403, 10200, "Предложение устарело. Запросите услугу в чате заново.")
        raw = stand.profiles[session.number]
        profile = parse_profile(raw)
        service = profile.services.get(body.service_id)
        if not service or not service.allows(body.action):
            return error(409, 10203, "Текущее состояние услуги изменилось")
        if service != proposal.service:
            session.proposals.pop(body.proposal_id)
            return error(409, 10203, "Условия изменились. Запросите услугу в чате заново.")
        if body.action == "activate" and service.price and (
            profile.balance is None or profile.balance < service.price
        ):
            return error(409, 10202, "Недостаточно средств", required_rub=service.price / 100,
                         balance_rub=profile.balance / 100 if profile.balance is not None else None)
        session.proposals.pop(body.proposal_id)
        session.queries = {key: query for key, query in session.queries.items() if query.expires > monotonic()}
        if len(session.queries) >= 12:
            limits.reject("pending_confirmations")
        key = secrets.token_urlsafe(20)
        code = f"{secrets.randbelow(1000000):06d}"
        session.queries[key] = Query(service, body.action, code, monotonic() + 300)
        session.sms = [*session.sms[-9:], {"text": f"Код подтверждения услуги: {code}"}]
        item = next(s for s in raw["available_services"] if s["id"] == body.service_id)
        return {"query_id": key, "code_expired_time": 300, "service": item}

    @app.post("/services/confirm")
    async def confirm(req: Request, body: ConfirmIn):
        if not (session := auth(req)):
            return expired()
        limits.check("service_confirm", 36, 300, session.number)
        stand.log("POST", "/services/confirm", session)
        query = session.queries.get(body.query_id)
        if query is None:
            return error(404, 10210, "Запрос не найден")
        if query.expires <= monotonic():
            session.queries.pop(body.query_id)
            return error(409, 10211, "Код истёк")
        if not secrets.compare_digest(query.code, body.verify_code.encode().decode("ascii", errors="replace")):
            query.attempts -= 1
            if query.attempts > 0:
                return error(400, 10213, "Неверный код")
            session.queries.pop(body.query_id)
            return error(409, 10212, "Попытки закончились")
        session.queries.pop(body.query_id)
        raw = stand.profiles[session.number]
        profile = parse_profile(raw)
        service_id = query.service.id
        service = profile.services.get(service_id)
        if not service or not service.allows(query.action):
            return error(409, 10203, "Текущее состояние услуги изменилось")
        if service != query.service:
            return error(409, 10203, "Условия изменились. Запросите услугу в чате заново.")
        activating = query.action == "activate"
        cost = service.price if activating else 0
        if cost and (profile.balance is None or profile.balance < cost):
            return error(409, 10202, "Недостаточно средств")
        item = next(s for s in raw["available_services"] if s["id"] == service_id)
        item.update(is_active=activating, can_activate=not activating, can_deactivate=activating)
        billing = raw["billing"]
        service_lists = billing["services"]
        for key in ("service", "ownTariffService"):
            service_lists[key] = [row for row in service_lists.get(key, []) if row["id"] != service_id]
        if activating:
            service_lists["service"].append({"id": service_id, "fullName": service.name, "is_blocked": False})
        if cost:
            billing["balance"] = [{"sum": (profile.balance - cost) / 100}]
            raw["detalization"]["operations"].insert(0, {"date": local_date().isoformat(),
                "type": "fee", "price": cost / 100, "title": service.name, "service_id": service_id})
        if activating and service_id in {1740, 1249}:
            for pack in billing["resourcePack"]:
                if service_id == 1249:
                    pack["volume"] = pack["nominal"]
                elif pack["unit_name"].casefold() == "гб":
                    pack["volume"] += 3
        result = "подключена" if activating else "отключена"
        limits.events.append({"operation": "service_confirm", "result": "applied"})
        return {"ok": True, "message": f"Услуга «{service.name}» {result}."}

    @app.get("/sms")
    async def sms(req: Request):
        if not (session := auth(req)):
            return expired()
        stand.log("GET", "/sms", session)
        return {"messages": session.sms}

    @app.get("/phone", response_class=HTMLResponse)
    async def phone():
        return """<!doctype html><meta charset="utf-8"><title>Телефон абонента</title>
<h1>Телефон абонента</h1><p id="sms">Загрузка…</p>
<script>
const token = new URLSearchParams(location.hash.slice(1)).get('token');
history.replaceState(null, '', location.pathname);
const sms = document.getElementById('sms');
fetch('./sms', {headers: {Authorization: 'Bearer ' + token}})
  .then(r => {if (!r.ok) throw Error(); return r.json()})
  .then(body => {sms.innerText = body.messages.map(item => item.text).join(String.fromCharCode(10)) || 'Новых SMS нет'})
  .catch(() => {sms.textContent = 'Войдите в приложение снова'});
</script>"""

    @app.get("/guide/allowlist", response_class=HTMLResponse)
    async def allowlist():
        return """<!doctype html><meta charset="utf-8"><title>Доступные сервисы</title>
<h1>Региональные ограничения</h1>
<p>Пример списка на демостенде: Госуслуги и ВКонтакте. Срок снятия ограничения неизвестен.</p>"""

    @app.get("/guide/cooldown", response_class=HTMLResponse)
    async def cooldown():
        return """<!doctype html><meta charset="utf-8"><title>Проверка SIM</title>
<h1>Проверка SIM</h1>
<p>Это демонстрационная страница. Проверку и снятие периода охлаждения выполняет стенд оператора.</p>"""

    @app.post("/handoff")
    async def handoff(req: Request, body: HandoffIn):
        if not (session := auth(req)):
            return expired()
        limits.check("handoff", 12, 60, session.number)
        stand.log("POST", "/handoff", session)
        ticket = secrets.token_hex(4)
        details = body.model_dump()
        if stand.contains_credential(str(details), session):
            return error(400, 10110, "Уберите коды и данные входа из обращения")
        stand.tickets[ticket] = {"subscriber": session.number, **details}
        if len(stand.tickets) > 256:
            stand.tickets.pop(next(iter(stand.tickets)))
        return {"ticket_id": ticket, "message": "Диалог передан оператору демостенда."}

    @app.post("/reset")
    async def reset(req: Request):
        if not (session := auth(req)):
            return expired()
        stand.log("POST", "/reset", session)
        stand.profiles[session.number] = deepcopy(stand.seed[session.number])
        stand.topped.pop(session.number, None)
        stand.payments = {key: value for key, value in stand.payments.items()
                          if value.session.number != session.number}
        stand.invalidate(session.number)
        return {"ok": True, "message": "Профиль восстановлен"}

    install_payment(app, stand, auth, expired)


def install_payment(app, stand, auth, expired):
    @app.post("/payment/link")
    async def link(req: Request):
        if not (session := auth(req)):
            return expired()
        app.state.limits.check("payment_link", 20, 60, session.number)
        stand.log("POST", "/payment/link", session)
        try:
            payload = await req.json()
        except (ValueError, RecursionError):
            payload = None
        amount = kopecks(payload.get("amount")) if isinstance(payload, dict) else None
        if amount is None or amount < 100:
            return error(400, 10300, "Введите сумму от 1 ₽ с точностью до копейки")
        if auth(req) is not session:
            return expired()
        now = monotonic()
        stand.payments = {key: value for key, value in stand.payments.items()
                          if value.expires > now and value.session.expires > now}
        if len(stand.payments) >= 512:
            app.state.limits.reject("pending_payments")
        limit = stand.limit(session.number)
        if amount > 1500000 - stand.topped.get(session.number, 0):
            return error(409, 10301, "Превышен лимит пополнения", **limit)
        key = secrets.token_urlsafe(20)
        stand.payments[key] = Payment(session, amount, monotonic() + 1800)
        return {"payment_id": key, "url": f"./pay/{key}", "amount_rub": amount / 100,
                "expires_in_sec": 1800, **limit}

    @app.get("/payment/status/{key}")
    async def payment_status(key: str, req: Request):
        if not (session := auth(req)):
            return expired()
        payment = stand.payments.get(key)
        if not payment or payment.session is not session:
            return error(404, 10310, "Ссылка не найдена")
        return {"paid": payment.paid}

    @app.get("/pay/{key}", response_class=HTMLResponse)
    async def pay_page(key: str):
        payment = stand.payments.get(key)
        if not payment:
            return HTMLResponse("Ссылка не найдена", 404)
        return f"""<!doctype html><meta charset="utf-8"><title>Пополнение</title>
<h1>Демо-пополнение на {rub(payment.amount)}</h1>
<button id="pay">Оплатить</button><p id="result"></p>
<script>
const pay = document.getElementById('pay');
const result = document.getElementById('result');
const token = new URLSearchParams(location.hash.slice(1)).get('token');
history.replaceState(null, '', location.pathname);
pay.onclick = async () => {{
  pay.disabled = true;
  try {{
    const r = await fetch('../payment/{key}/pay', {{
      method:'POST', headers:{{Authorization:'Bearer ' + token}}
    }});
    result.textContent = (await r.json()).message;
  }} catch {{result.textContent = 'Вернитесь в приложение и проверьте баланс.'}}
}};
</script>"""

    @app.post("/payment/{key}/pay")
    async def pay(req: Request, key: str):
        session = auth(req)
        if not session:
            return expired()
        stand.log("POST", "/payment/{id}/pay", session)
        payment = stand.payments.get(key)
        if not payment or payment.session is not session:
            return error(404, 10310, "Ссылка не найдена")
        if payment.paid:
            return error(409, 10311, "Ссылка уже оплачена")
        if payment.expires <= monotonic():
            return error(409, 10312, "Ссылка истекла")
        topped = stand.topped.get(session.number, 0)
        if topped + payment.amount > 1500000:
            return error(409, 10301, "Превышен лимит пополнения", **stand.limit(session.number))
        raw = stand.profiles[session.number]
        profile = parse_profile(raw)
        balance = profile.balance + payment.amount
        billing = raw["billing"]
        if raw["roaming"].get("status_id") == 3 and profile.fee is not None and balance >= profile.fee:
            balance -= profile.fee
            raw["roaming"].pop("status_id")
            for pack in billing["resourcePack"]:
                pack["volume"] = pack["nominal"]
            raw["detalization"]["operations"].insert(0, {"date": local_date().isoformat(),
                "type": "fee", "price": profile.fee / 100, "title": "Абонентская плата"})
        billing["balance"] = [{"sum": balance / 100}]
        billing.setdefault("payment", []).append({"date": local_date().isoformat(), "sum": payment.amount / 100})
        stand.topped[session.number] = topped + payment.amount
        payment.paid = True
        return {"ok": True, "message": "Демо-платёж выполнен. Проверьте баланс в приложении."}
