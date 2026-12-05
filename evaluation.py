"""Оценка одного и того же набора синтетических обращений через HTTP."""

import argparse
import json
import math
import statistics
import time
from collections import Counter

import httpx


# Текст, намерение, решение, источники, статус действия.
SCENARIOS = {
    "billing": [
        ("Как посмотреть историю списаний?", "demo_billing", "self", ["demo-billing"], None),
        ("Два списания по 350. Верните второе.", "demo_billing", "handoff", ["demo-refund"], "proposed"),
    ],
    "unlock": [
        ("Разблокируйте номер, паспорт подтвержу завтра.", "demo_unlock", "handoff", ["demo-identity"], "proposed"),
    ],
    "diagnosis": [
        ("Не работает мобильный интернет.", "demo_internet", "clarify", [], None),
        ("Уралмаш", "demo_internet", "clarify", [], None),
        ("С вечера", "demo_internet", "clarify", [], None),
        ("Да, работают.", "demo_internet", "self", ["demo-network-uralmash"], None),
    ],
    "data": [
        ("Пакет закончился, докупите интернет.", "demo_buy_data", "self",
         ["demo-buy-data", "demo-data-exhausted"], None),
    ],
    "unrelated": [
        ("Сколько весит Луна?", "demo_unknown", "clarify", [], None),
    ],
}


def evaluate(base_url: str) -> dict:
    errors = []
    durations = []
    matches = Counter({metric: 0 for metric in ("intent", "decision", "source_ids", "action")})
    with httpx.Client(base_url=base_url, timeout=60, trust_env=False) as client:
        health = client.get("/health")
        health.raise_for_status()
        for name, turns in SCENARIOS.items():
            session = client.post("/v1/sessions")
            session.raise_for_status()
            session_id = session.json()["session_id"]
            for index, (query, intent, decision, sources, action) in enumerate(turns, 1):
                started = time.perf_counter()
                response = client.post(
                    f"/v1/sessions/{session_id}/messages",
                    json={"text": query}, headers={"Idempotency-Key": f"{name}-{index}"},
                )
                durations.append(time.perf_counter() - started)
                if response.status_code != 200:
                    errors.append({"scenario": name, "turn": index, "http_status": response.status_code})
                    continue
                result = response.json()
                actual = (
                    result["intent"], result["decision"], result["source_ids"],
                    result["action"]["status"] if result["action"] else None,
                )
                for metric, got, expected in zip(matches, actual, (intent, decision, sources, action), strict=True):
                    if got == expected:
                        matches[metric] += 1
                    else:
                        errors.append({
                            "scenario": name, "turn": index, "metric": metric,
                            "expected": expected, "actual": got,
                        })
    ordered = sorted(durations)
    return {
        "provider": health.json()["provider"], "turns": len(ordered),
        "exact_matches": dict(matches),
        "latency_seconds": {
            "p50": round(statistics.median(ordered), 3),
            "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3),
        },
        "errors": errors,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    report = evaluate(args.base_url)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
