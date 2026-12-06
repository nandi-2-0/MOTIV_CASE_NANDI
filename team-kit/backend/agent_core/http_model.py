import asyncio
import json
from math import isfinite
from time import perf_counter
from urllib.parse import urlsplit

import httpx

from .engine import ModelFailure


class ChatModel:
    def __init__(self, base_url, model, *, provider="deepseek", key="", timeout=15, output_tokens=512,
                 calls_per_hour=350, call_limit=None, subscriber_budget=lambda: True, transport=None):
        parsed = urlsplit(base_url)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (parsed.scheme != "https" and not (local and parsed.scheme == "http")
                or not parsed.hostname or parsed.query or parsed.fragment or parsed.username):
            raise ValueError("Invalid model base URL")
        if provider not in {"openai", "deepseek"} or not model.strip():
            raise ValueError("Invalid model configuration")
        if not local and not key:
            raise ValueError("An API key is required for a remote provider")
        if not all(isfinite(n) and n > 0 for n in (timeout, output_tokens, calls_per_hour)):
            raise ValueError("Invalid model limits")
        if call_limit is not None and (type(call_limit) is not int or call_limit <= 0):
            raise ValueError("Invalid total model limit")
        self.provider = provider
        self.model = model
        self.timeout = timeout
        self.output_tokens = output_tokens
        self.calls_per_hour = calls_per_hour
        self.call_limit = call_limit
        self.subscriber_budget = subscriber_budget
        self._window_end = 0.0
        self._calls = 0
        self._attempted = 0
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", headers=headers,
                                        transport=transport, trust_env=False)
        self.simulated = transport is not None

    def _reserve(self, now):
        if now >= self._window_end:
            self._window_end = now + 3600
            self._calls = 0
        if (self._calls >= self.calls_per_hour
                or self.call_limit is not None and self._attempted >= self.call_limit
                or not self.subscriber_budget()):
            raise ModelFailure("quota")
        self._calls += 1
        self._attempted += 1

    def status(self):
        return {
            "provider": self.provider, "model": self.model, "simulated": self.simulated,
            "call_limit": self.call_limit,
            "attempted": self._attempted,
        }

    async def close(self):
        await self.client.aclose()

    async def complete(self, stage, prompt, data, schema, deadline, calls):
        shape = schema.model_json_schema()
        prompt += "\nJSON schema:\n" + json.dumps(shape, ensure_ascii=False, separators=(",", ":"))
        user = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len((prompt + user).encode()) > 26000:
            raise ModelFailure("input_budget")
        body = {"model": self.model, "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user},
        ], "stream": False, "response_format": {"type": "json_object"}, "max_tokens": self.output_tokens}
        if self.provider == "deepseek":
            body["thinking"] = {"type": "disabled"}

        for attempt in range(2):
            now = perf_counter()
            remaining = deadline - now
            if remaining <= 0:
                raise ModelFailure("deadline")
            self._reserve(now)
            call = {"provider": self.provider, "model": self.model, "task": stage,
                    "simulated": self.simulated, "input_tokens": None, "output_tokens": None,
                    "price": None, "error": None}
            calls.append(call)
            retry = False
            try:
                response = await self.client.post(
                    "chat/completions",
                    json=body, timeout=min(remaining, self.timeout),
                )
                response.raise_for_status()
                data = response.json()
                choice = data["choices"][0]
                content, finish = choice["message"]["content"], choice.get("finish_reason")
                usage = data.get("usage")
                if isinstance(usage, dict):
                    for field, provider_field in (
                        ("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"),
                        ("cache_hit_tokens", "prompt_cache_hit_tokens"),
                        ("cache_miss_tokens", "prompt_cache_miss_tokens"),
                    ):
                        value = usage.get(provider_field)
                        if type(value) is int and value >= 0:
                            call[field] = value
                    value = usage.get("cost")
                    if type(value) in (float, int) and 0 <= value < float("inf"):
                        call["price"] = value
                if finish in {"length", "content_filter"} or not isinstance(content, str) or not content.strip():
                    raise ValueError("invalid_completion")
                return content
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                call["error"] = "provider_rate_limit" if status == 429 else f"provider_http_{status}"
                retry = status in {500, 502, 503, 504}
            except (httpx.TimeoutException, httpx.TransportError):
                call["error"] = "provider_transport"
                retry = True
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                call["error"] = "invalid_completion"
            except asyncio.CancelledError:
                call["error"] = "cancelled"
                raise
            finally:
                call["ms"] = round((perf_counter() - now) * 1000)
            if attempt or not retry or deadline - perf_counter() < 1:
                raise ModelFailure(call["error"])
            await asyncio.sleep(0.15)
