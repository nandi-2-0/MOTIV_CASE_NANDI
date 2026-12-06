"""Подключение к стенду организаторов для проверки входа и чтения."""

import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, Request

from .billing import Service, parse_profile
from .chat_diagnostics import record
from .conversation import reset_conversation
from .demo import CheckIn, ConfirmIn, Proposal, SESSION_TOKEN, Session, Sessions, error
from .security import contains_secret, security_text
from .support_continuity import HotspotFacts


STAND_URL = "https://hackathon.motivtelecom.ru"
ACCESS_ERROR = "Стенд МОТИВ отклонил доступ команды. Проверьте client_id и client_secret."
READ_ERROR = "Не удалось получить подтверждённые данные со стенда МОТИВ."


def stand_number(value):
    if not isinstance(value, str) or not re.fullmatch(r"(?:\+7|[78])?9\d{9}", value):
        return None
    return value[-10:]


def profile_number(profile):
    owner = profile.get("owner")
    value = owner.get("msisdn") if isinstance(owner, dict) else None
    if type(value) is int:
        value = str(value)
    if isinstance(value, str):
        return stand_number(re.sub(r"[\s()-]", "", value))
    return None


@dataclass
class OfficialSession(Session):
    stand_access_token: str = field(default="", repr=False)
    region: str = ""
    pending_checks: set[str] = field(default_factory=set, repr=False)


@dataclass(frozen=True)
class OfficialConfirmation:
    service: Service
    action: str
    expires: float


class StandError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class OfficialStand(Sessions):
    read_only = True

    def __init__(self, client_id, client_secret, *, transport=None, knowledge=None, read_only=True):
        super().__init__()
        if not client_id or not client_secret:
            raise ValueError("Нужны client_id и client_secret команды МОТИВ")
        self.client_id = client_id
        self.client_secret = client_secret
        self.transport = transport
        self.knowledge = knowledge
        self.read_only = read_only

    def proposal(self, session, service, action):
        key = secrets.token_urlsafe(24)
        now = monotonic()
        session.proposals = {k: v for k, v in session.proposals.items() if v.expires > now}
        if len(session.proposals) >= 100:
            session.proposals.pop(next(iter(session.proposals)))
        session.proposals[key] = Proposal(service, action, now + 600)
        return key

    @classmethod
    def from_file(cls, path, *, knowledge=None, read_only=True):
        values = {}
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            name, marker, value = line.partition("=")
            if not marker or name.lstrip().startswith("#"):
                continue
            value = value.strip()
            if len(value) >= 2 and value[0] in {"'", '"'} and value[0] == value[-1]:
                value = value[1:-1]
            values[name.strip()] = value
        if values.get("MOTIV_STAND_URL", "").rstrip("/") != STAND_URL:
            raise ValueError("Используйте HTTPS-адрес официального стенда МОТИВ")
        return cls(values.get("MOTIV_STAND_CLIENT_ID"), values.get("MOTIV_STAND_CLIENT_SECRET"),
                   knowledge=knowledge, read_only=read_only)

    def contains_credential(self, text, session):
        text = security_text(text)
        return bool(
            SESSION_TOKEN.search(text) or security_text(self.client_secret) in text
            or (session.stand_access_token and security_text(session.stand_access_token) in text)
        )

    async def request(self, method, path, **kwargs):
        async with httpx.AsyncClient(
            base_url=STAND_URL, transport=self.transport, timeout=7, follow_redirects=False, trust_env=False,
        ) as client:
            try:
                response = await client.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                raise StandError(502, 0, READ_ERROR) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict) and response.is_success:
            return payload
        code = payload.get("code") if isinstance(payload, dict) else None
        if code == 10111 or (path == "/oauth/token" and response.status_code == 401):
            raise StandError(401, 10111, ACCESS_ERROR)
        if type(code) is int and code in {10110, 10003, 10030} and path == "/oauth/token":
            raise StandError(response.status_code, code, "Стенд отклонил вход тестового абонента.")
        if response.status_code == 401:
            raise StandError(401, 10121, "Сессия истекла, войдите заново.")
        if type(code) is int and 10200 <= code <= 10312:
            raise StandError(response.status_code, code, payload.get("message", "Стенд отклонил действие."))
        raise StandError(502, 0, READ_ERROR)

    async def action(self, session, path, body=None, *, method="POST"):
        if self.read_only:
            raise StandError(403, 0, "Действия в режиме чтения недоступны.")
        allowed = {"/services/check", "/services/confirm", "/payment/link", "/handoff", "/reset"}
        payment_status = method == "GET" and re.fullmatch(r"/payment/[A-Za-z0-9_-]+", path)
        if not (method == "POST" and path in allowed or payment_status):
            raise ValueError("Недопустимое действие стенда")
        return await self.request(method, path, **({"json": body} if method == "POST" else {}),
                                  headers={"Authorization": f"Bearer {session.stand_access_token}"})

    def human_url(self, session, path):
        parsed = urlsplit(path)
        if parsed.scheme and (parsed.scheme != "https" or parsed.netloc != urlsplit(STAND_URL).netloc):
            raise StandError(502, 0, "Стенд вернул неизвестную страницу.")
        resource = parsed.path if parsed.path.startswith("/") else "/" + parsed.path.removeprefix("./")
        if resource != "/phone" and not re.fullmatch(r"/pay/[A-Za-z0-9_-]+", resource):
            raise StandError(502, 0, "Стенд вернул неизвестную страницу.")
        return STAND_URL + resource + "#token=" + quote(session.stand_access_token, safe="")

    async def start_session(self, number, password):
        payload = await self.request("POST", "/oauth/token", auth=(self.client_id, self.client_secret), data={
            "grant_type": "password", "username": number, "password": password,
        })
        access_token, lifetime = payload.get("access_token"), payload.get("expires_in")
        if not isinstance(access_token, str) or not access_token or type(lifetime) is not int or lifetime <= 0:
            raise StandError(502, 0, READ_ERROR)
        lifetime = min(lifetime, 3600)
        expires = monotonic() + lifetime
        session = OfficialSession(number, expires, stand_access_token=access_token)
        await self.read(session, "/profile")
        self.tokens = {key: value for key, value in self.tokens.items() if value.expires > monotonic()}
        key = secrets.token_urlsafe(32)
        self.tokens[key] = session
        return {"access_token": key, "refresh_token": None, "token_type": "bearer", "expires_in": lifetime}

    async def read(self, session, path, **params):
        if path not in {"/profile", "/kb/search"}:
            raise ValueError("Недопустимый метод официального стенда")
        query_for_website = params.pop("question", "") or params.get("q", "")
        if path == "/kb/search":
            record("upstream_kb", result="started")
        payload = await self.request("GET", path, params=params,
                                     headers={"Authorization": f"Bearer {session.stand_access_token}"})
        if path == "/kb/search":
            rows = payload.get("results")
            record("upstream_kb", result="ok" if isinstance(rows, list) else "invalid_shape",
                   returned=len(rows) if isinstance(rows, list) else None)
        if path == "/profile":
            if profile_number(payload) != session.number:
                raise StandError(502, 0, READ_ERROR)
            region = payload["owner"].get("region")
            name = region.get("name") if isinstance(region, dict) else None
            session.region = name.casefold().strip() if isinstance(name, str) else ""
        elif self.knowledge is not None:
            rows = payload.get("results")
            if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
                raise StandError(502, 0, READ_ERROR)
            results = [{**item, "source": "stand"} for item in rows if isinstance(item.get("text"), str) and item["text"].strip()]
            exact = self.knowledge.search(query_for_website, session.region, precise=True, upstream=results)
            supplement = exact or self.knowledge.search(query_for_website, session.region, upstream=results)
            if supplement is not None:
                if results:
                    supplement["direct_match"] = exact is not None
                    payload["supplement"] = supplement
                else:
                    results.append(supplement)
            payload["results"] = results
        return payload


def install_official(app: FastAPI, stand: OfficialStand):
    async def read(request, path, **params):
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Сессия истекла, войдите заново.")
        limits = app.state.limits
        limits.check("official_read_subscriber", 120, 60, session.number)
        limits.check("official_read_total", 600, 60)
        try:
            with limits.request_slot("official_read", session.number):
                payload = await stand.read(session, path, **params)
        except StandError as exc:
            return error(exc.status, exc.code, str(exc))
        if stand.session(request.headers.get("authorization")) is not session:
            return error(401, 10121, "Сессия истекла, войдите заново.")
        return payload

    @app.post("/oauth/token")
    async def token(request: Request):
        limits = app.state.limits
        # Считаем и неверные входы; заголовки X-Forwarded-For здесь не доверенные.
        source = request.client.host if request.client else "unknown"
        limits.check("official_login_total", 120, 60)
        limits.check("official_login_source", 30, 60, source)
        body = await request.body()
        if len(body) > 4096:
            return error(400, 10110, "Некорректный запрос на вход.")
        try:
            values = parse_qs(body.decode("utf-8", errors="replace"), max_num_fields=8)
        except ValueError:
            return error(400, 10110, "Некорректный запрос на вход.")
        number = stand_number(values.get("username", [""])[0])
        password = values.get("password", [""])[0]
        if (values.get("grant_type") != ["password"] or not number or not password
                or len(values.get("username", [])) != 1 or len(values.get("password", [])) != 1):
            return error(400, 10110, "Введите номер тестового абонента и пароль.")
        limits.check("official_login_subscriber", 10, 300, number)
        try:
            return await stand.start_session(number, password)
        except StandError as exc:
            return error(exc.status, exc.code, str(exc))

    @app.post("/session/logout")
    async def logout(request: Request):
        if session := stand.session(request.headers.get("authorization")):
            stand.revoke(session)
        return {"ok": True}

    @app.get("/profile")
    async def profile(request: Request):
        return await read(request, "/profile")

    @app.get("/kb/search")
    async def search(request: Request, q: str, limit: int = 5, question: str = ""):
        if not (session := stand.session(request.headers.get("authorization"))):
            return error(401, 10121, "Сессия истекла, войдите заново.")
        if (not q.strip() or len(q) > 250 or len(question) > 250 or not 1 <= limit <= 5
                or stand.contains_credential(q, session) or stand.contains_credential(question, session)
                or contains_secret(q) or contains_secret(question)):
            return error(400, 0, "Некорректный поисковый запрос.")
        return await read(request, "/kb/search", q=q, limit=limit, question=question)

    if stand.read_only:
        return

    async def perform(request, path, body=None, method="POST"):
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Сессия истекла, войдите заново.")
        limits = app.state.limits
        limits.check("official_action_subscriber", 60, 60, session.number)
        revision = session.revision
        try:
            with limits.request_slot("official_action", session.number, per_subject=1):
                payload = await stand.action(session, path, body, method=method)
            if stand.session(request.headers.get("authorization")) is not session or session.revision != revision:
                return error(401, 10121, "Сессия изменилась.")
            return payload
        except StandError as exc:
            return error(exc.status, exc.code, str(exc))

    @app.post("/services/check")
    async def check_service(request: Request, body: CheckIn):
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Требуется вход.")
        service_id, action = body.service_id, body.action
        proposal = session.proposals.get(body.proposal_id)
        if (not proposal or proposal.service.id != service_id or proposal.action != action
                or proposal.expires <= monotonic() or body.proposal_id in session.pending_checks):
            return error(403, 10200, "Запросите предложение услуги заново.")
        revision = session.revision
        raw = await read(request, "/profile")
        if not isinstance(raw, dict):
            return raw
        if session.revision != revision or proposal.expires <= monotonic():
            return error(403, 10200, "Запросите предложение услуги заново.")
        profile = parse_profile(raw)
        service = profile.services.get(service_id)
        if service != proposal.service or not service.allows(action):
            return error(409, 10203, "Условия изменились. Запросите услугу в чате заново.")
        if (session.proposals.get(body.proposal_id) is not proposal
                or body.proposal_id in session.pending_checks):
            return error(403, 10200, "Запросите предложение услуги заново.")
        # Отмена удаляет предложение даже во время запроса к стенду.
        session.pending_checks.add(body.proposal_id)
        try:
            result = await perform(request, "/services/check", {"service_id": service_id, "action": action})
        finally:
            session.pending_checks.discard(body.proposal_id)
            current_proposal = session.proposals.pop(body.proposal_id, None)
        if current_proposal is not proposal or proposal.expires <= monotonic():
            return error(403, 10200, "Запросите предложение услуги заново.")
        if isinstance(result, dict) and isinstance(result.get("query_id"), str):
            ttl = result.get("code_expired_time")
            ttl = min(ttl, 300) if type(ttl) is int else 300
            now = monotonic()
            session.queries = {
                key: query for key, query in session.queries.items()
                if isinstance(query, OfficialConfirmation) and query.expires > now
            }
            if ttl > 0:
                session.queries[result["query_id"]] = OfficialConfirmation(proposal.service, action, now + ttl)
        return result

    @app.post("/services/confirm")
    async def confirm_service(request: Request, body: ConfirmIn):
        authorization = request.headers.get("authorization")
        session = stand.session(authorization)
        if session is None:
            return error(401, 10121, "Требуется вход.")
        query_id, code = body.query_id, body.verify_code
        query = session.queries.get(query_id)
        if not isinstance(query, OfficialConfirmation) or query.expires <= monotonic():
            session.queries.pop(query_id, None)
            return error(404, 10210, "Запрос услуги не найден или истёк.")
        if not re.fullmatch(r"[0-9]{6}", code):
            return error(400, 10213, "Введите шестизначный код.")
        revision = session.revision
        raw = await read(request, "/profile")
        if not isinstance(raw, dict):
            return raw
        if stand.session(authorization) is not session or session.revision != revision:
            return error(401, 10121, "Сессия изменилась.")
        if session.queries.get(query_id) is not query or query.expires <= monotonic():
            return error(404, 10210, "Запрос услуги не найден или истёк.")
        service = parse_profile(raw).services.get(query.service.id)
        if service != query.service or not service.allows(query.action):
            session.queries.pop(query_id, None)
            return error(409, 10203, "Условия изменились. Запросите услугу в чате заново.")
        result = await perform(request, "/services/confirm", {"query_id": query_id, "verify_code": code})
        if isinstance(result, dict) and result.get("ok"):
            session.queries.pop(query_id, None)
            session.proposals.clear()
            session.previous = ()
            session.previous_kb = ""
            session.hotspot_facts = HotspotFacts()
            session.support_facts.clear()
        return result

    @app.post("/payment/link")
    async def payment_link(request: Request):
        from decimal import Decimal, InvalidOperation
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Требуется вход.")
        try:
            amount = Decimal(str((await request.json()).get("amount")))
            if not amount.is_finite() or not 1 <= amount <= 15000 or amount * 100 != (amount * 100).to_integral_value():
                raise ValueError
        except (InvalidOperation, ValueError, TypeError):
            return error(400, 10300, "Введите сумму от 1 ₽ с точностью до копейки.")
        result = await perform(request, "/payment/link", {"amount": float(amount)})
        if isinstance(result, dict) and isinstance(result.get("url"), str):
            try:
                result["url"] = stand.human_url(session, result["url"])
            except StandError as exc:
                return error(exc.status, exc.code, str(exc))
        return result

    @app.get("/payment/status/{payment_id}")
    async def payment_status(request: Request, payment_id: str):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", payment_id):
            return error(400, 10310, "Некорректная ссылка.")
        result = await perform(request, f"/payment/{payment_id}", method="GET")
        if isinstance(result, dict):
            return {"paid": result.get("status") == "paid" or result.get("paid") is True}
        return result

    @app.post("/handoff")
    async def handoff(request: Request):
        from .demo import HandoffIn
        body = HandoffIn.model_validate(await request.json())
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Требуется вход.")
        if stand.contains_credential(str(body.model_dump()), session):
            return error(400, 10110, "Уберите коды и данные входа из обращения.")
        return await perform(request, "/handoff", body.model_dump())

    @app.post("/reset")
    async def reset(request: Request):
        result = await perform(request, "/reset", {})
        session = stand.session(request.headers.get("authorization"))
        if isinstance(result, dict) and result.get("ok") and session:
            for other in stand.tokens.values():
                if other.number == session.number:
                    reset_conversation(other)
                    other.queries.clear()
                    other.sms.clear()
        return result

    @app.get("/human/phone")
    async def phone_link(request: Request):
        session = stand.session(request.headers.get("authorization"))
        if session is None:
            return error(401, 10121, "Требуется вход.")
        return {"url": stand.human_url(session, "/phone")}

    @app.get("/phone")
    async def phone_page():
        from fastapi.responses import HTMLResponse
        return HTMLResponse("""<!doctype html><meta charset="utf-8"><title>Телефон абонента</title>
<p id="state">Открываем телефон абонента…</p><script>
const token = new URLSearchParams(location.hash.slice(1)).get('token');
history.replaceState(null, '', location.pathname);
fetch('./human/phone', {headers:{Authorization:'Bearer ' + token}})
.then(async response => {const data=await response.json(); if (!response.ok) throw Error(data.message); location.replace(data.url);})
.catch(() => {document.getElementById('state').textContent='Вернитесь в приложение и войдите заново.';});
</script>""", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
