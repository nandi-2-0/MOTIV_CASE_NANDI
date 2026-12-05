"""Проверка простого запроса и одного живого вызова на локальном стенде."""

import argparse
import json
import os
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PORTS = {"gigachat": 3002, "deepseek": 3001}


def smoke(provider):
    base = f"http://127.0.0.1:{PORTS[provider]}/api"
    key = f"{provider}_trial"
    token = os.environ.get("MOTIV_DIAGNOSTICS_TOKEN", "").strip()
    if not token:
        raise ValueError("Задайте отдельный MOTIV_DIAGNOSTICS_TOKEN для служебной диагностики")
    diagnostic_headers = {"Authorization": "Bearer " + token}

    def request(path, body=None, headers=None):
        req = Request(base + path, data=body, headers=headers or {})
        with urlopen(req, timeout=30) as response:
            return response.read().decode("utf-8")

    for attempt in range(25):
        try:
            status = json.loads(request("/internal/status", headers=diagnostic_headers))[key]
            break
        except URLError:
            if attempt == 24:
                raise
            time.sleep(1)

    login = json.loads(request("/oauth/token", urlencode({
        "grant_type": "password", "username": "9000000001", "password": "motiv2026",
    }).encode(), {"Authorization": "Basic ZGVtbzpkZW1v", "Content-Type": "application/x-www-form-urlencoded"}))
    headers = {"Authorization": "Bearer " + login["access_token"], "Content-Type": "application/json"}
    initial = status["attempted"]
    try:
        for prompt, delta in (("Какой у меня баланс?", 0), ("Сколько у меня кэша?", 1)):
            body = json.dumps({"message": prompt, "history": []}).encode()
            events = [json.loads(line[5:]) for line in request("/chat", body, headers).splitlines()
                      if line.startswith("data:")]
            health = json.loads(request("/internal/status", headers=diagnostic_headers))
            assert health[key]["attempted"] == initial + delta
            assert not health["last_chat"]["model_errors"], health["last_chat"]["model_errors"]
            if delta:
                assert health["last_chat"]["route"] == "strong", health["last_chat"]["route"]
            assert events[0]["type"] == "status"
            assert any(row["value"] == "133,54 ₽" for event in events for row in event.get("rows", [])), (
                health["last_chat"]["route"]
            )
        print(f"{health[key]['model']}: баланс подтверждён, выполнен один живой вызов.")
    finally:
        request("/session/logout", b"", headers)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=PORTS)
    smoke(parser.parse_args().provider)
