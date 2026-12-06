"""Restricted observations for the dedicated synthetic evaluation server."""

import os
import re
import secrets
from contextlib import contextmanager
from contextvars import ContextVar

from fastapi import HTTPException, Request, Response


_calls = ContextVar("evaluation_calls", default=None)
_paths = frozenset({
    "/profile", "/kb/search", "/handoff", "/services/check", "/services/confirm",
    "/payment/link", "/reset", "/sms", "/oauth/token",
})
_usage_fields = frozenset({
    "prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens", "precached_prompt_tokens", "additional_billable_tokens",
})


@contextmanager
def capture(log, number):
    token = _calls.set((log, number) if log is not None else None)
    try:
        yield
    finally:
        _calls.reset(token)


def stand_call(method, path, number):
    context = _calls.get()
    if context is not None:
        log, account = context
        log.append({"method": method, "path": path if path in _paths else "/other",
                    "same_account": number == account if number is not None else None})


def authorized(header, token):
    scheme, _, value = (header or "").partition(" ")
    return bool(token and scheme.casefold() == "bearer"
                and secrets.compare_digest(value.encode(), token.encode()))


def revision():
    value = os.getenv("MOTIV_BUILD_REVISION") or os.getenv("MOTIV_BUILD_SHA", "")
    return value if re.fullmatch(r"[a-f0-9]{40,64}", value) else None


def install(app, token, *, provider, model):
    instance = secrets.token_hex(16)

    @app.get("/internal/evaluation", include_in_schema=False)
    async def information(request: Request, response: Response):
        require(request)
        response.headers["Cache-Control"] = "no-store"
        status = provider.status() if provider is not None else {}
        return {"schema": 1, "mode": "live" if provider and not status.get("simulated", False) else "offline",
                "build_sha": revision(), "model": status.get("model", model),
                "call_limit": status.get("call_limit"), "attempted": status.get("attempted"),
                "instance": instance}

    @app.get("/internal/evaluation/{request_id}", include_in_schema=False)
    async def observation(request_id: str, request: Request, response: Response):
        require(request)
        response.headers["Cache-Control"] = "no-store"
        for trace in reversed(app.state.metrics):
            if trace.get("request_id") == request_id:
                return {
                    "schema": 1, "request_id": request_id, "build_sha": revision(),
                    "intents": trace["intents"], "classified_intents": trace.get("classified_intents", []),
                    "decision": trace["decision"], "diagnosis": trace["reason"],
                    "route": trace.get("route", "guard"), "calls": [call_usage(call) for call in trace["calls"]],
                    "model_requests": trace["model_requests"],
                    "model_plan_executed": trace.get("model_plan") is not None,
                    "fallback": bool(trace["fallback_reasons"]),
                    "fallback_reasons": trace["fallback_reasons"],
                    "facts_read": trace["reads"], "tools": trace.get("executed_tasks", []),
                    "stand_calls": trace["stand_calls"],
                }
        raise HTTPException(404, "Запрос не найден")

    def require(request):
        if not authorized(request.headers.get("Authorization"), token):
            raise HTTPException(401, "Требуется служебный токен")


def call_usage(call):
    usage = call.get("usage")
    return {
        **{key: call[key] for key in ("provider", "task", "latency_ms", "error", "simulated")},
        "usage": {key: value for key, value in usage.items() if key in _usage_fields and type(value) is int}
        if usage is not None else None,
    }
