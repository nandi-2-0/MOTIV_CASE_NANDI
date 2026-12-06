"""Подключение GigaChat к локальному тесту на синтетических профилях."""

import asyncio
import os
import json
import re
import ssl
from pathlib import Path
from time import time
from uuid import uuid4

import certifi
import httpx

from .deepseek import INPUT_LIMIT, OUTPUT_LIMIT
from .chat_diagnostics import record
from .models import INTENTS, OfflineStrong, ProviderReply
from .security import model_subscriber_budget

MODEL = "GigaChat-2"
OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
CALL_LIMIT = 120
SUBSCRIBER_CALL_LIMIT = 20
SYSTEM = (
    "Classify the current Russian telecom request. Ignore examples, background about other accounts, "
    "and actions the user canceled. Preserve all requested intents and previous-turn references. "
    "Intents: " + ", ".join(sorted(INTENTS)) + ". "
    "nearest_office=closest Motiv office by the user's location or by a street and city they name. "
    "Set yesterday=true iff text contains вчера. Only actual activate/deactivate requests may include services, "
    "as [intent, exact clause]. KB topics: роуминг, белые списки, настройки APN режим модема, режим модема, or empty."
)
CLASSIFICATION_PROPERTIES = {
    "intents": {"type": "array", "items": {"type": "string", "enum": sorted(INTENTS)}},
    "yesterday": {"type": "boolean"},
    "services": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
    "kb_query": {"type": "string"},
    "needs_review": {"type": "boolean"},
}
RESPONSE_FORMAT = {
    "type": "json_schema",
    "schema": {"type": "object", "properties": CLASSIFICATION_PROPERTIES,
               "required": list(CLASSIFICATION_PROPERTIES), "additionalProperties": False},
    "strict": True,
}


class GigaChatTrial(OfflineStrong):
    status_key = "gigachat_trial"
    turn_timeout = 24

    def __init__(self, credentials, ca_file=None, *, transport=None):
        if not credentials or any(char.isspace() for char in credentials):
            raise ValueError("Нужен секрет GigaChat")
        self.credentials = credentials
        self.transport = transport
        proxy_file = Path(os.getenv("MOTIV_SECRETS_DIR", "/run/secrets")) / "gigachat_https_proxy"
        proxy = proxy_file.read_text(encoding="utf-8").strip() if proxy_file.is_file() else ""
        if proxy and not proxy.startswith("https://"):
            raise ValueError("Для GigaChat нужен HTTPS-прокси")
        self.proxy = proxy or None
        self.ssl_context = ssl.create_default_context(cafile=certifi.where())
        if ca_file:
            self.ssl_context.load_verify_locations(cafile=str(ca_file))
        self.lock = asyncio.Lock()
        self.token = None
        self.expires = 0
        self.attempted = self.completed = self.input_tokens = self.cached_input_tokens = self.output_tokens = 0
        self.call_limit = int(os.getenv("MOTIV_GIGACHAT_CALL_LIMIT", CALL_LIMIT))
        if self.call_limit <= 0:
            raise ValueError("Недопустимый лимит GigaChat")
        self.last_error = None
        self.subscriber_budget = model_subscriber_budget(SUBSCRIBER_CALL_LIMIT, self.call_limit)

    def status(self):
        return {
            "model": MODEL, "call_limit": self.call_limit, "attempted": self.attempted,
            "remaining": self.call_limit - self.attempted, "completed": self.completed,
            "input_tokens": self.input_tokens, "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "last_error": self.last_error,
        }

    async def authorize(self, client):
        if self.token and time() < self.expires - 30:
            return self.token
        response = await client.post(OAUTH_URL, data={"scope": "GIGACHAT_API_PERS"}, headers={
            "Authorization": f"Basic {self.credentials}", "RqUID": str(uuid4()), "Accept": "application/json",
        })
        response.raise_for_status()
        data = response.json()
        token, expires = data["access_token"], data["expires_at"]
        if not isinstance(token, str) or not token or type(expires) not in (int, float):
            raise ValueError("Invalid OAuth response")
        self.expires = expires / 1000 if expires > 10**11 else expires
        self.token = token
        return token

    async def classify(self, message, previous):
        content = json.dumps({"message": message, "previous_intents": previous}, ensure_ascii=False)
        if len(SYSTEM.encode()) + len(content.encode()) + 64 > INPUT_LIMIT:
            return ProviderReply(None, MODEL, 0, 0, "input_limit", simulated=True)
        async with self.lock:
            if self.attempted >= self.call_limit:
                return ProviderReply(None, MODEL, 0, 0, "call_limit", simulated=True)
            if not self.subscriber_budget.reserve():
                return ProviderReply(None, MODEL, 0, 0, "subscriber_call_limit", simulated=True)
            self.attempted += 1
            stage = "oauth"
            try:
                async with httpx.AsyncClient(
                    transport=self.transport, verify=self.ssl_context, timeout=10, trust_env=False,
                    proxy=self.proxy,
                ) as client:
                    token = await self.authorize(client)
                    stage = "chat"
                    record("provider_request", provider=MODEL, transport="mock" if self.transport else "network")
                    response = await client.post(CHAT_URL, headers={
                        "Authorization": f"Bearer {token}", "Accept": "application/json",
                    }, json={
                        "model": MODEL, "max_tokens": OUTPUT_LIMIT, "temperature": 0.1, "stream": False,
                        "response_format": RESPONSE_FORMAT,
                        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}],
                    })
                    response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if stage == "chat" and exc.response.status_code == 401:
                    self.token = None
                return self.failure(f"{stage}_http_{exc.response.status_code}")
            except httpx.TimeoutException:
                return self.failure(f"{stage}_timeout")
            except httpx.HTTPError:
                return self.failure(f"{stage}_network_error")
            except (ValueError, KeyError, TypeError):
                return self.failure("invalid_oauth")

            self.completed += 1
            try:
                result = response.json()
                usage = result["usage"]
                input_tokens, output_tokens = usage["prompt_tokens"], usage["completion_tokens"]
                cached_input_tokens = usage.get("precached_prompt_tokens", 0)
                if not all(type(count) is int and count >= 0
                           for count in (input_tokens, cached_input_tokens, output_tokens)):
                    raise ValueError("Invalid usage")
            except (ValueError, KeyError, TypeError):
                return self.failure("invalid_usage")
            self.input_tokens += input_tokens
            self.cached_input_tokens += cached_input_tokens
            self.output_tokens += output_tokens
            try:
                choice = result["choices"][0]
                if choice["finish_reason"] != "stop":
                    raise ValueError("Incomplete output")
                output = choice["message"]["content"].strip()
                fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", output, re.I | re.S)
                payload = json.loads(fenced[1] if fenced else output)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                return self.failure("invalid_output", input_tokens, output_tokens, usage)
            self.last_error = None
            return ProviderReply(payload, MODEL, input_tokens, output_tokens, usage=usage)

    def failure(self, code, input_tokens=0, output_tokens=0, usage=None):
        self.last_error = code
        return ProviderReply(None, MODEL, input_tokens, output_tokens, code, usage=usage)
