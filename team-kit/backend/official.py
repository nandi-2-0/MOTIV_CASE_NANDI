"""Подключение к стенду организаторов для проверки входа и чтения."""

import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs

import httpx
from fastapi import FastAPI, Request

from .demo import SESSION_TOKEN, Session, Sessions, error
from .security import contains_secret, security_text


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


class StandError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class OfficialStand(Sessions):
    read_only = True

    def __init__(self, client_id, client_secret, *, transport=None, knowledge=None):
        super().__init__()
        if not client_id or not client_secret:
            raise ValueError("Нужны client_id и client_secret команды МОТИВ")
        self.client_id = client_id
        self.client_secret = client_secret
        self.transport = transport
        self.knowledge = knowledge

    @classmethod
    def from_file(cls, path, *, knowledge=None):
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
        return cls(values.get("MOTIV_STAND_CLIENT_ID"), values.get("MOTIV_STAND_CLIENT_SECRET"), knowledge=knowledge)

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
        raise StandError(502, 0, READ_ERROR)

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
        payload = await self.request("GET", path, params=params,
                                     headers={"Authorization": f"Bearer {session.stand_access_token}"})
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
