"""Ограничения локального API и безопасные ответы на отказы."""

from collections import deque
from contextlib import contextmanager
from time import monotonic

from fastapi import HTTPException
from starlette.responses import JSONResponse


class RequestLimits:
    def __init__(self, clock=monotonic):
        self.clock = clock
        self.windows = {}
        self.events = deque(maxlen=1024)
        self.active_chat = set()

    def check(self, operation, limit, period, subject=None):
        now = self.clock()
        key = operation, subject
        if key not in self.windows and len(self.windows) >= 1024:
            self.windows = {k: v for k, v in self.windows.items() if v[1] > now}
            if len(self.windows) >= 1024:
                self.reject(operation)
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
