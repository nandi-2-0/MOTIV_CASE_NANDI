"""Сравнение GigaChat и офлайн-режима на одном наборе через HTTP-контракт."""
import argparse
import asyncio
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

import httpx

TEAM_KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TEAM_KIT))
from backend.main import create_app
from evaluate import decode_events, login

LABELS = {
    "баланс": "balance", "тариф и абонплата": "tariff", "остатки": "packs",
    "дата списания": "next_charge", "диагностика": "diagnose", "списания": "charges",
    "возврат к оператору": "refund", "предложение подключить": "activate",
    "предложение отключить": "deactivate", "оператор": "operator",
    "посторонняя тема": "off_topic", "справка": "kb", "уточнение": "clarify",
    "предложение только при 0 ГБ": "conditional",
}
FIELDS = {"balance": "Баланс", "tariff": "Тариф", "packs": "Остаток", "next_charge": "Следующее списание"}


def load_cases(source):
    if source.suffix == ".json":
        rows = json.loads(source.read_text(encoding="utf-8"))
        cases = [
            (row["id"], row["group"], row["account"], row["text"], row.get("context", ""),
             row["goal"], {LABELS[key] for key in row["goal"].split(", ")})
            for row in rows
        ]
    else:
        cases = parse_report(source)
    if len(cases) != 100 or [case[0] for case in cases] != list(range(1, 101)):
        raise ValueError("Ожидалось ровно 100 строк")
    return cases


def parse_report(source):
    group = account = None
    cases = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if match := re.fullmatch(r"## (.+) · (9\d{9})", line):
            group, account = match.groups()
        if not re.match(r"\| \d+ \|", line):
            continue
        _, row, prompt, _, _, reference, _ = [cell.strip() for cell in line.split("|")]
        text, *context = prompt.split("<br>После «")
        goal = re.search(r"Цель: (.+?)\. Маршрут:", reference)[1]
        cases.append((int(row), group, account, text, context[0].removesuffix("»") if context else "",
                      goal, {LABELS[key] for key in goal.split(", ")}))
    return cases


def buttons(events):
    return [button for event in events for button in event.get("buttons", []) if button["kind"] == "service"]


def grade(case, events, trace):
    _, _, _, _, _, _, desired = case
    fired = set(trace["intents"])
    known = set(desired) - {"conditional"}
    if "conditional" in desired and buttons(events):
        return "Нет"
    if known == {"clarify"}:
        return "Да" if trace["decision"] == "clarify" else "Нет"
    if not known.intersection(fired):
        return "Нет"
    if known != fired - ({"activate", "packs", "clarify"} if "conditional" in desired else set()):
        return "Частично"
    if trace["decision"] in {"clarify", "blocked"}:
        return "Частично"
    actual_fields = {row["label"] for event in events if event["type"] == "card" for row in event["rows"]}
    if any(FIELDS[field] not in actual_fields for field in known.intersection(FIELDS)):
        return "Частично"
    if known.intersection({"activate", "deactivate"}) and not buttons(events):
        return "Частично"
    if known.intersection({"refund", "operator"}) and not any(event["type"] == "handoff" for event in events):
        return "Частично"
    if "diagnose" in known and trace["reason"] is None:
        return "Частично"
    return "Да"


def summarize(events):
    parts = []
    for event in events:
        if event["type"] == "status":
            continue
        if event["type"] == "card":
            part = "; ".join(f"{row['label']} — {row['value']}" for row in event["rows"])
        elif event["type"] == "handoff":
            part = "Оператор · " + event["summary"]
        else:
            part = event["text"]
            if part == "Уточните, пожалуйста, что нужно проверить: интернет, баланс или списания?":
                parts.append("Общее уточнение про интернет, баланс или списания.")
                continue
        if event.get("buttons"):
            part += " Кнопки: " + ", ".join(button["label"] for button in event["buttons"])
        parts.append(part)
    return " / ".join(parts).replace("\n", " ").replace("|", "｜")


async def probe(client, case, *, offline=None):
    row, _, account, text, context, _, _ = case
    headers = await login(client, account)
    try:
        for message in ([context, text] if context else [text]):
            response = await client.post("/chat", headers=headers, json={"message": message, "history": []})
            events = decode_events(response)
            if not events or events[0]["type"] != "status":
                raise ValueError(f"{row}: отсутствует статус SSE")
        health = None if offline else await diagnostics(client)
        trace = offline.state.metrics[-1] if offline else health["last_chat"]
        return (grade(case, events, trace), summarize(events), trace), health
    finally:
        response = await client.post("/session/logout", headers=headers)
        response.raise_for_status()


def latency(data):
    ordered = sorted(data)
    if not ordered:
        return "—"
    return f"{statistics.median(ordered):.1f} / {ordered[(95 * len(ordered) + 99) // 100 - 1]:.1f} мс"


def write_report(destination, cases, records, initial, last):
    outcomes = [Counter(record[index][0] for record in records) for index in (0, 1)]
    routes = Counter(record[1][2]["route"] for record in records)
    failures = Counter(error for record in records for error in record[1][2]["model_errors"])
    recovered = sum(old[0] != "Да" and new[0] == "Да" for old, new in records)
    regressed = sum(old[0] == "Да" and new[0] != "Да" for old, new in records)
    lines = [
        "# МОТИВ. Сравнение GigaChat-2 и офлайн-классификатора на 100 репликах", "",
        f"Проверено {len(records)} из {len(cases)} реплик. Одинаковый текущий backend, синтетические профили и контракт POST /chat. "
        "Контроль — офлайн-конфигурация strong. В живой сборке GigaChat классифицирует спорные запросы. "
        "Цифры, карточки и предложения услуг строятся backend. При ошибке используется локальный классификатор.", "",
        "| Конфигурация | Совпало | Частично | Промах | Первый статус p50 / p95 | Содержательный ответ p50 / p95 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for index, name in enumerate(("Текущий офлайн", "GigaChat-2")):
        values = [record[index][2] for record in records]
        lines.append(f"| {name} | {outcomes[index]['Да']} | {outcomes[index]['Частично']} | {outcomes[index]['Нет']} | "
                     f"{latency([r['first_status_ms'] for r in values])} | {latency([r['first_content_ms'] for r in values])} |")
    lines += [
        "", f"Стало полностью верно {recovered} ответов. Потеряли полный проход {regressed} ответов.",
        f"Вызовов GigaChat — {last['attempted'] - initial['attempted']}, успешных HTTP-ответов — {last['completed'] - initial['completed']}. "
        f"Токены по usage — {last['input_tokens'] - initial['input_tokens']} входных вне кеша, "
        f"{last.get('cached_input_tokens', 0) - initial.get('cached_input_tokens', 0)} входных из кеша и "
        f"{last['output_tokens'] - initial['output_tokens']} выходных. Вызовы и токены включают подготовительные реплики.",
        "",
        f"Маршруты оцениваемых реплик — правила {routes['rules']}, GigaChat {routes['strong']}, резерв {routes['fallback']}. "
        f"Ошибки классификации: {', '.join(f'{name} — {count}' for name, count in failures.items()) if failures else '0'}.",
        "",
        "Проход означает совпадение намерения, нужных полей карточки и события действия. Оценивается весь чат, включая локальное восстановление. "
        "В таблице показаны суммы и кнопки. Цена и формулировки отдельно сплошным ручным контролем не оценивались. "
        "Операции подтверждения услуг и оплаты в этом прогоне не вызываются.", "",
    ]
    group = None
    for case, (old, new) in zip(cases, records):
        row, section, account, text, context, goal, _ = case
        if group != section:
            group = section
            lines += [f"## {section} · {account}", "",
                      "| № | Реплика | Ожидание | Офлайн | GigaChat | Проход офлайн → GigaChat |",
                      "|---:|---|---|---|---|---|"]
        prompt = text + (f"<br>После «{context}»" if context else "")
        notes = new[2]["route"]
        if new[2]["model_errors"]:
            notes += ", " + ", ".join(new[2]["model_errors"])
        lines.append(f"| {row} | {prompt} | {goal} | {old[1]} | {new[1]} | {old[0]} → {new[0]}. {notes}. |")
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return outcomes, recovered, regressed, failures


async def diagnostics(client):
    import os
    token = os.environ.get("MOTIV_DIAGNOSTICS_TOKEN", "").strip()
    if not token:
        raise ValueError("Задайте отдельный MOTIV_DIAGNOSTICS_TOKEN для служебной диагностики")
    response = await client.get("/internal/status", headers={"Authorization": "Bearer " + token})
    response.raise_for_status()
    return response.json()


async def run(args):
    cases = load_cases(args.cases)
    app = create_app(demo=True, model_mode="strong")
    baseline = httpx.ASGITransport(app=app)
    records = []
    async with httpx.AsyncClient(base_url="http://offline", transport=baseline) as offline, (
        httpx.AsyncClient(base_url=args.url.rstrip("/") + "/", timeout=30, trust_env=False)
    ) as live:
        # Используем URL с префиксом /api. HTTPX сохраняет base_url при join.
        start = (await diagnostics(live))["gigachat_trial"]
        if start["remaining"] < 100:
            raise RuntimeError("В тестовой сборке осталось меньше 100 попыток")
        last = start
        for case in cases:
            old, _ = await probe(offline, case, offline=app)
            new, health = await probe(live, case)
            last = health["gigachat_trial"]
            records.append((old, new))
            if case[0] == 1 and (last["completed"] <= start["completed"] or last["last_error"]):
                write_report(args.output, cases, records, start, last)
                raise RuntimeError("Первый вызов GigaChat не прошёл: " + str(health["last_chat"]["model_errors"]))
            if case[0] % 10 == 0:
                write_report(args.output, cases, records, start, last)
                print(f"{case[0]}/100; вызовов {last['attempted']-start['attempted']}", flush=True)
        assert not any(row["path"].startswith(("/services/", "/payment/")) for row in app.state.demo.journal)
        print(write_report(args.output, cases, records, start, last), flush=True)
    print({key:last.get(key, 0)-start.get(key, 0) for key in (
        "attempted", "completed", "input_tokens", "cached_input_tokens", "output_tokens",
    )}, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=TEAM_KIT / "tests" / "slang_cases.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--url", default="http://127.0.0.1:3002/api")
    asyncio.run(run(parser.parse_args()))
