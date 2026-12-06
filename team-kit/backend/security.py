"""Ограничения локального API и безопасные ответы на отказы."""

import os
import re
import unicodedata
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic

from fastapi import HTTPException
from starlette.responses import JSONResponse


_model_subscriber = ContextVar("model_subscriber", default=None)
SESSION_TOKEN = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])")
SECRET_INPUT = re.compile(
    r"парол|паспорт|токен|\b(?:pin|puk|otp|bearer|password|secret|api[-_ ]?key)\b"
    r"|\b(?:логин|учетн\w*\s+данн\w*)\b|\b(?:смс|sms|код)[^.!?]{0,20}\d"
    r"|\b[a-z0-9_-]{20,}\b", re.I,
)


def security_text(text):
    """Нормализуем только представление для проверок, не исходное сообщение."""
    clean = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in clean)


def contains_secret(text):
    return bool(SECRET_INPUT.search(security_text(text).replace("ё", "е").replace("Ё", "Е")))


@contextmanager
def model_subscriber(number):
    token = _model_subscriber.set(number)
    try:
        yield
    finally:
        _model_subscriber.reset(token)


class SubscriberModelBudget:
    """Квота попыток на номер в окне, общем для всех сессий абонента."""

    def __init__(self, limit, period=None, *, clock=monotonic):
        self.limit = limit
        self.period = period
        self.clock = clock
        self.windows = {}

    def reserve(self):
        number = _model_subscriber.get()
        # Прямые служебные вызовы сохраняют общий лимит провайдера.
        if number is None:
            return True
        now = self.clock()
        count, deadline = self.windows.get(number, (0, 0))
        if deadline <= now:
            count, deadline = 0, now + self.period if self.period else float("inf")
        if count >= self.limit:
            return False
        if number not in self.windows and len(self.windows) >= 1024:
            self.windows = {key: value for key, value in self.windows.items() if value[1] > now}
            if len(self.windows) >= 1024:
                return False
        # До первого await, в том же цикле событий, что и общий бюджет.
        self.windows[number] = count + 1, deadline
        return True


def model_subscriber_budget(default, total):
    dedicated = os.getenv("MOTIV_EVALUATION") == "1" and os.getenv("MOTIV_DEMO") == "1"
    requested = int(os.getenv("MOTIV_EVAL_SUBSCRIBER_CALL_LIMIT", default)) if dedicated else default
    if requested < 1:
        raise ValueError("Недопустимый лимит вызовов для тестового абонента")
    return SubscriberModelBudget(min(requested, total))


class RequestLimits:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.windows = {}
        self.events = deque(maxlen=1024)
        self.active_chat = set()
        self.active_requests = {}
        self._cleanup_at = clock() + 60

    def check(self, operation, limit, period, subject=None):
        now = self.clock()
        key = operation, subject
        # Старые окна удаляются по времени. Чужие живые ключи не должны
        # запрещать новый запрос; анонимные ключи создаются после общего лимита.
        if now >= self._cleanup_at:
            self.windows = {k: v for k, v in self.windows.items() if v[1] > now}
            self._cleanup_at = now + 60
        count, deadline = self.windows.get(key, (0, now + period))
        if deadline <= now:
            count, deadline = 0, now + period
        if count >= limit:
            self.reject(operation)
        self.windows[key] = count + 1, deadline

    def reject(self, operation):
        self.events.append({"operation": operation, "result": "limited"})
        raise HTTPException(429, "Слишком много запросов. Попробуйте позже.")

    @contextmanager
    def chat_slot(self, subject):
        self.active_chat.add(subject)
        try:
            yield
        finally:
            self.active_chat.discard(subject)

    @contextmanager
    def request_slot(self, operation, subject, *, per_subject=2, total=8):
        key = operation, subject
        total_key = operation, None
        if (self.active_requests.get(key, 0) >= per_subject
                or self.active_requests.get(total_key, 0) >= total):
            self.reject(operation)
        self.active_requests[key] = self.active_requests.get(key, 0) + 1
        self.active_requests[total_key] = self.active_requests.get(total_key, 0) + 1
        try:
            yield
        finally:
            for item in (key, total_key):
                remaining = self.active_requests[item] - 1
                if remaining:
                    self.active_requests[item] = remaining
                else:
                    del self.active_requests[item]


class BoundedBody:
    def __init__(self, app, maximum=65536):
        self.app = app
        self.maximum = maximum

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def secured_send(message):
            if message["type"] == "http.response.start":
                headers = list(message["headers"])
                names = {name.lower() for name, _ in headers}
                for name, value in (
                    (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                ):
                    if name not in names:
                        headers.append((name, value))
                message = {**message, "headers": headers}
            await send(message)

        if scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, secured_send)
            return

        body = bytearray()
        while True:
            event = await receive()
            if event["type"] == "http.disconnect":
                return
            chunk = event.get("body", b"")
            if len(body) + len(chunk) > self.maximum:
                response = JSONResponse({"detail": "Запрос слишком большой"}, status_code=413)
                await response(scope, receive, secured_send)
                return
            body.extend(chunk)
            if not event.get("more_body"):
                break

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            event = {"type": "http.request", "body": bytes(body), "more_body": False}
            body = None
            return event

        await self.app(scope, replay, secured_send)
