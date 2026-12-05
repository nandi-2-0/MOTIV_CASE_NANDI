"""WebView API. Стенд и проверка токена внедряются вместе."""

import hmac
import json
import os
import re
import secrets
from pathlib import Path
from typing import Annotated, Callable, Literal

import httpx
from fastapi import APIRouter, FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from .billing import Billing, Simulator
from .intent import CompatibleIntent, local
from .subscriber import SubscriberSupport
from .subscriber_store import SubscriberStore

WEB = Path(__file__).with_name("web")
Authorization = Annotated[str | None, Header()]
PROFILE_NAMES = (
    "Региональное ограничение", "Охлаждение SIM", "Абонплата не списана",
    "Пакет исчерпан", "Минусовой баланс", "Нет мобильного интернета",
    "Доступный интернет", "Проверка настроек",
)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Body):
    profile: int = Field(ge=1, le=8)
    password: SecretStr


class Message(Body):
    text: str = Field(min_length=1, max_length=4000)


class OperationStep(Body):
    step: Literal["start", "code", "cancel"]
    sms: SecretStr | None = None


def install_subscriber_api(
    app: FastAPI, database: Path, *, billing: Billing | None = None,
    authenticate: Callable[[str], str | None] | None = None,
):
    mode = os.getenv("MOTIV_BILLING_MODE", "demo")
    if mode not in {"demo", "official"}:
        raise RuntimeError("MOTIV_BILLING_MODE должен быть demo или official")
    if mode == "official" and (billing is None or authenticate is None):
        raise RuntimeError("Для официального режима подключите адаптер Billing и проверку токена WebView")
    if mode == "demo" and authenticate is not None:
        raise RuntimeError("В деморежиме используются только тестовые учётные данные")
    demo = mode == "demo"
    if billing is None:
        billing = Simulator(
            max(0, float(os.getenv("MOTIV_SIM_DELAY", "0"))),
            frozenset(filter(None, os.getenv("MOTIV_SIM_FAILURES", "").split(","))),
        )
    store = SubscriberStore(database)
    router = APIRouter(prefix="/v2")

    def create_support(client: httpx.Client):
        classifier = local
        if endpoint := os.getenv("MOTIV_INTENT_ENDPOINT"):
            model = os.environ.get("MOTIV_INTENT_MODEL")
            if not model:
                raise RuntimeError("Укажите MOTIV_INTENT_MODEL для внешнего классификатора")
            classifier = CompatibleIntent(
                client, endpoint, model, os.getenv("MOTIV_INTENT_KEY", ""),
                float(os.getenv("MOTIV_INTENT_TIMEOUT", "8")),
            )
        return SubscriberSupport(billing, store, classifier)

    def authorized(header, session_id):
        token = bearer(header)
        subscriber = store.subscriber(session_id, token)
        if subscriber is None or (not demo and authenticate(token) != subscriber):
            raise HTTPException(403, "Сессия недоступна")
        return subscriber

    @app.exception_handler(RequestValidationError)
    async def validation(request: Request, error: RequestValidationError):
        if request.url.path.startswith("/v2/"):
            return JSONResponse({"detail": "Проверьте параметры запроса."}, status_code=422)
        return await request_validation_exception_handler(request, error)

    @app.get("/", include_in_schema=False)
    def web():
        return FileResponse(WEB / "index.html", headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'",
        })

    @app.get("/app.js", include_in_schema=False)
    def script():
        return FileResponse(WEB / "app.js", media_type="text/javascript")

    @app.get("/app.css", include_in_schema=False)
    def style():
        return FileResponse(WEB / "app.css", media_type="text/css")

    @router.get("/config")
    def config():
        return {"mode": mode, "profiles": list(PROFILE_NAMES) if demo else []}

    if demo:
        @router.post("/demo/login")
        def login(body: Login):
            expected = f"motiv-demo-{body.profile}"
            if not hmac.compare_digest(body.password.get_secret_value().encode(), expected.encode()):
                raise HTTPException(401, "Неверные тестовые учётные данные")
            token = secrets.token_urlsafe(32)
            session = store.bind(f"demo-{body.profile}", token)
            return JSONResponse({"token": token, "session_id": session}, headers={"Cache-Control": "no-store"})

        @app.get("/demo-info", include_in_schema=False)
        def demo_info():
            return HTMLResponse("""<!doctype html><html lang="ru"><meta charset="utf-8">
              <meta name="viewport" content="width=device-width, initial-scale=1"><title>Демонстрационные ссылки</title>
              <main><h1>Стенд МОТИВ · демо</h1>
              <section id="allowlist"><h2>Доступные сервисы</h2><p>Демонстрационный список: Госуслуги и ВКонтакте.</p></section>
              <section id="captcha"><h2>Проверка SIM</h2><p>Здесь откроется проверка оператора. В демо SIM не меняется.</p></section>
              <section id="payment"><h2>Пополнение</h2><p>Демонстрационная ссылка. Деньги не списываются.</p></section>
              <p><a href="/">К экрану поддержки</a></p></main></html>""")
    else:
        @router.post("/sessions")
        def bind(authorization: Authorization = None):
            token = bearer(authorization)
            subscriber = authenticate(token)
            if not subscriber:
                raise HTTPException(401, "Проверка токена не пройдена")
            return JSONResponse({"session_id": store.bind(subscriber, token)},
                                headers={"Cache-Control": "no-store"})

    @router.post("/sessions/{session_id}/messages")
    def messages(request: Request, session_id: str, message: Message, authorization: Authorization = None):
        subscriber = authorized(authorization, session_id)
        if not message.text.strip():
            raise HTTPException(422, "Добавьте текст")
        if bearer(authorization) in message.text:
            raise HTTPException(422, "Уберите токен из сообщения")
        events = request.app.state.subscriber_support.stream(session_id, subscriber, message.text.strip())
        return StreamingResponse(
            (json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            media_type="application/x-ndjson",
            headers={
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/sessions/{session_id}/actions/{action_id}")
    def action(request: Request, session_id: str, action_id: str, body: OperationStep,
               authorization: Authorization = None):
        subscriber = authorized(authorization, session_id)
        sms = body.sms.get_secret_value() if body.sms else None
        if (body.step == "code" and not re.fullmatch(r"[0-9]{4,8}", sms or "")
                or body.step != "code" and sms is not None):
            raise HTTPException(422, "Проверьте формат кода")
        response = request.app.state.subscriber_support.operation(session_id, subscriber, action_id, body.step, sms)
        if response is None:
            raise HTTPException(404, "Действие недоступно")
        return JSONResponse(response, headers={"Cache-Control": "no-store"})

    if demo:
        @router.get("/metrics")
        def metrics(request: Request):
            classifier = request.app.state.subscriber_support.classifier
            return classifier.metrics() if isinstance(classifier, CompatibleIntent) else {
                "calls": 0, "input_tokens": 0, "output_tokens": 0, "usage_reported": 0,
            }

    app.include_router(router)
    return create_support


def bearer(header):
    if not header or not header.startswith("Bearer ") or not 1 <= len(header[7:]) <= 4096:
        raise HTTPException(401, "Требуется токен сессии")
    return header[7:]
