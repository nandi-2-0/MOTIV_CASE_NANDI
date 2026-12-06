"""HTTP/SSE adapter. No imports from the application or its model providers."""

import asyncio
import json
import re
from time import perf_counter
from urllib.parse import urlsplit

import httpx


CONTENT = frozenset({"message", "card", "handoff"})
PRIVATE = re.compile(r"(?i)\b(?:bearer\s+|sk-|gsk_|ghp_)[\w-]+|\b[\w-]{25,}\b|\b\d{6,}\b")
SECRET = re.compile(r"(?i)(?:код|pin|otp|парол[ьяь]|sms|смс)[^.!?\n\d]{0,40}\d{4,8}")
FIELDS = {"type", "text", "label", "summary", "title", "rows", "buttons", "checked"}


def safe_text(value):
    return PRIVATE.sub("[скрыто]", SECRET.sub("[скрыто]", value))


def safe_output(events):
    clean = []
    for event in events:
        output = {key: safe_text(value) for key, value in event.items()
                  if key in FIELDS and isinstance(value, str)}
        if "rows" in event:
            output["rows"] = [{key: safe_text(row[key]) for key in ("label", "value")} for row in event["rows"]]
        if "buttons" in event:
            output["buttons"] = [{key: safe_text(button[key]) for key in ("kind", "label")}
                                 for button in event["buttons"]]
        if "checked" in event:
            output["checked"] = [safe_text(item) for item in event["checked"]]
        clean.append(output)
    return clean


class Client:
    def __init__(self, base, mode, timeout, token, official_account=None):
        url = urlsplit(base)
        if url.username or url.password or url.query or url.fragment:
            raise ValueError("URL must not contain credentials, query, or fragment")
        if mode in {"offline", "live"}:
            if url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError("Synthetic evaluation requires a loopback URL")
        elif url.scheme != "https" or not official_account:
            raise ValueError("Official read-only evaluation requires HTTPS and authorized test credentials")
        self.http = httpx.AsyncClient(base_url=base.rstrip("/") + "/", timeout=timeout, trust_env=False)
        self.timeout = timeout
        self.diagnostic = {"Authorization": f"Bearer {token}"} if token else {}
        self.official = official_account

    async def get(self, path, headers=None):
        response = await self.http.get(path, headers=headers)
        response.raise_for_status()
        return response.json()

    async def post(self, path, headers=None, **data):
        response = await self.http.post(path, headers=headers, **data)
        response.raise_for_status()
        return response.json()

    async def login(self, account):
        login = self.official or (account, "motiv2026", "demo", "demo")
        data = await self.post("oauth/token", data=dict(grant_type="password", username=login[0],
                                                        password=login[1]), auth=login[2:])
        return {"Authorization": f"Bearer {data['access_token']}"}

    async def chat(self, prompt, headers):
        started = perf_counter()
        times = dict(first_status=None, first_content=None, completed=None)
        events = []
        request_id = None

        async def receive():
            nonlocal request_id
            async with self.http.stream("POST", "chat", headers=headers,
                                        json={"message": prompt, "history": []}) as response:
                response.raise_for_status()
                if "text/event-stream" not in response.headers.get("content-type", ""):
                    raise ValueError("Expected SSE")
                request_id = response.headers.get("X-Motiv-Request-ID")
                data = []
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip(" "))
                    elif not line and data:
                        chunk = "\n".join(data)
                        data.clear()
                        if chunk == "[DONE]":
                            continue
                        event = json.loads(chunk)
                        kind = event["type"]
                        elapsed = (perf_counter() - started) * 1000
                        if kind == "status" and str(event.get("label", "")).strip() and times["first_status"] is None:
                            times["first_status"] = elapsed
                        if kind in CONTENT and any(event.get(key) for key in ("text", "summary", "rows")):
                            if times["first_content"] is None:
                                times["first_content"] = elapsed
                        events.append(event)
                if data:
                    raise ValueError("Truncated SSE event")
                times["completed"] = (perf_counter() - started) * 1000

        error = None
        try:
            await asyncio.wait_for(receive(), self.timeout)
        except (TimeoutError, httpx.TimeoutException):
            error = "timeout"
        except httpx.HTTPStatusError as exc:
            error = f"http_{exc.response.status_code}"
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            error = type(exc).__name__
        if error is None and (times["first_content"] is None or any(e["type"] == "error" for e in events)):
            error = "missing_content_or_agent_error"
        return events, request_id, times, error

    async def observation(self, request_id):
        if not request_id or not re.fullmatch(r"[a-f0-9]{32}", request_id):
            return {}
        result = await self.get(f"internal/evaluation/{request_id}", self.diagnostic)
        if result.get("schema") != 1 or result.get("request_id") != request_id:
            raise ValueError("Uncorrelated observation")
        return result
