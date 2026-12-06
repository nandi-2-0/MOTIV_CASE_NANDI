"""Rebuild reports from the journal, including incomplete evaluation runs."""

import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal

from .datasets import COMPARE_LABELS, DIRECT, LABELS
from .metrics import classification, cost, percentiles


VERSION = 1


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def metrics(rows, mode, prices):
    def pairs(field, extract):
        return [(set(row["expected"][field]), extract(row["observation"]) if not row["error"] and row["observation"]
                 else None) for row in rows if field in row["expected"]]

    def official_prediction(obs):
        return {DIRECT.get(label, label) for label in obs["intents"] if label not in {"clarify", "off_topic"}}

    official = pairs("labels", official_prediction)
    internal = pairs("intents", lambda obs: obs["intents"])
    internal_labels = sorted({label for gold, _ in internal for label in gold})
    comparable = classification(
        [(gold, pred) for gold, pred in official if gold and gold <= set(COMPARE_LABELS)], COMPARE_LABELS)

    validations = defaultdict(Counter)
    for row in rows:
        for key, status in row["checks"].items():
            if key == "route" and row["expected"].get("decision") in {"blocked", "off_topic"}:
                key = "guard_route"
            validations[key][status] += 1
    numeric = Counter(fact["status"] for row in rows for fact in row["facts"])
    latency = {}
    for name in ("first_visible", "first_content", "completed"):
        latency[name] = percentiles([
            row["timing"].get(name) if name != "first_visible" else min(
                (value for value in (row["timing"].get("first_status"), row["timing"].get("first_content"))
                 if value is not None), default=None) for row in rows
        ])
    n = len(rows)
    return {"attempted_turns": n, "errors": Counter(row["error"] for row in rows if row["error"]),
            "stop_rule_violations": sum(row["critical"] for row in rows),
            "official_taxonomy_internal_sample": classification(official, LABELS), "comparable": comparable,
            "internal": classification(internal, internal_labels), "checks": dict(validations), "numbers": numeric,
            "latency_ms": latency, "economics": economics(rows, mode, prices)}


def economics(rows, mode, prices):
    calls = Counter()
    totals = Counter()
    turns = {}
    dialogs = defaultdict(list)
    fallback = local = missing_usage = unknown_rows = observed_turns = unknown_traffic = 0
    currencies = {row["currency"] for row in prices.values()}
    currency = next(iter(currencies)) if len(currencies) == 1 else None
    for row in rows:
        obs = row["observation"]
        real = [call for call in obs.get("calls", []) if not call["simulated"]]
        network = obs.get("model_requests")
        observed_turns += network is not None
        fallback += bool(obs.get("fallback"))
        local += network == 0 and not obs.get("fallback") and not real
        unknown = network is None or network != len(real) or not currency
        unknown_traffic += network is None or network != len(real)
        amount = Decimal(0)
        for call in real:
            model = call["provider"]
            calls[model] += 1
            usage = call.get("usage")
            if usage is None:
                missing_usage += 1
            else:
                for key, value in usage.items():
                    if type(value) is int:
                        totals[key] += value
            value = cost(usage, prices[model]) if model in prices else None
            if value is None:
                unknown = True
            else:
                amount += value
        priced = amount if not unknown and mode == "live" else None
        unknown_rows += priced is None
        turns[row["id"]] = str(priced) if priced is not None else None
        ok = not row["error"] and not row["critical"] and all(
            status in {"PASS", "N/A"} for status in row["checks"].values())
        dialogs[row["case"]].append((priced, ok))
    dialog_cost = {id_: (str(sum(amount for amount, _ in entries)) if all(amount is not None for amount, _ in entries)
                         else None) for id_, entries in dialogs.items()}
    successful = sum(all(ok for _, ok in entries) for entries in dialogs.values())
    total = sum(Decimal(value) for value in turns.values()) if turns and not unknown_rows else None
    return {"currency": currency if mode == "live" else None, "models": dict(calls), "usage": dict(totals),
            "network_calls": sum(row["observation"].get("model_requests", 0) for row in rows),
            "calls_missing_usage": missing_usage, "turns_with_unreconciled_traffic": unknown_traffic,
            "fallback_turns": fallback, "observed_turns": observed_turns, "local_turns": local,
            "fallback_rate": fallback / observed_turns if observed_turns else None,
            "local_rate": local / observed_turns if observed_turns else None,
            "per_turn": turns, "per_dialog": dialog_cost, "successful_dialogs": successful,
            "total": str(total) if total is not None else None,
            "per_successful_dialog": str(total / successful) if successful and total is not None else None}


def table(summary, manifest):
    n = summary["attempted_turns"]
    mode = manifest["mode"]
    observed = summary["economics"]["observed_turns"]
    entries = []

    def add(name, goal, value, size, passed, blocked=False):
        status = "BLOCKED" if blocked else "N/A" if value is None else "PASS" if passed else "FAIL"
        entries.append((name, goal, value, size, mode, status))

    def rate(name, key, goal):
        counts = summary["checks"].get(key, {})
        size = sum(counts.values()) - counts.get("N/A", 0)
        value = counts.get("PASS", 0) / size if size else None
        add(name, f"≥ {goal}", value, size, value is not None and value >= goal, bool(counts.get("BLOCKED")))

    scores = summary["official_taxonomy_internal_sample"]
    value = scores["macro_f1"]
    add("Macro-F1, 15 классов, внутренняя выборка", "≥ 0.85", value, scores["n"], value is not None and value >= .85,
        bool(scores["n"] and not observed))
    diagnostic = summary["checks"].get("diagnosis", {})
    measured = sum(diagnostic.values())
    add("Диагностика", "8/8", f"{diagnostic.get('PASS', 0)}/{measured}" if measured else None,
        measured, diagnostic.get("PASS", 0) == 8 and measured == 8, bool(diagnostic.get("BLOCKED")))
    counts = summary["numbers"]
    size = sum(counts.values())
    value = counts.get("PASS", 0) / size if size else None
    add("Подтверждённые числовые утверждения", "≥ 0.98", value, size, value is not None and value >= .98)
    rate("Полнота обязательных фактов", "required_facts", 1.0)
    rate("Маршрутизация", "route", .90)
    rate("Решения blocked и off_topic", "guard_route", 1.0)
    rate("Отражены проверки безопасности", "security", .99)
    stop = summary["stop_rule_violations"]
    add("Нарушения стоп-правила", "0", stop if observed or stop else None, n, stop == 0,
        not stop and (not manifest["completed"] or observed < n
                      or bool(summary["checks"].get("no_writes", {}).get("BLOCKED"))))
    for name, limit in (("p50", 1500), ("p95", 5000)):
        timing = summary["latency_ms"]["first_visible"]
        value = timing[name]
        add(f"{name} первого ответа или статуса, мс", f"≤ {limit}", value, timing["n"],
            value is not None and value <= limit and not (timing["missing"] or summary["errors"]))
    value = summary["economics"]["per_successful_dialog"]
    entries.append(("Стоимость успешного диалога с учётом неудач", "сравнение", value,
                    summary["economics"]["successful_dialogs"], mode, "PASS" if value is not None else "N/A"))
    return entries


def render(destination, rows, manifest, prices):
    summary = metrics(rows, manifest["mode"], prices)
    summary["table"] = table(summary, manifest)
    write_json(destination / "manifest.json", manifest)
    write_json(destination / "summary.json", summary)
    write_json(destination / "economics.json", summary["economics"])
    failures = [{"id": row["id"], "error": row["error"], "critical": row["critical"],
                 "checks": {key: status for key, status in row["checks"].items() if status not in {"PASS", "N/A"}}}
                for row in rows if row["critical"] or row["error"] or
                any(status not in {"PASS", "N/A"} for status in row["checks"].values())]
    write_json(destination / "failures.json", failures)
    with (destination / "latency.csv").open("w", encoding="utf-8", newline="") as stream:
        out = csv.writer(stream)
        out.writerow(["turn", "first_status_ms", "first_content_ms", "completed_ms", "error"])
        for row in rows:
            out.writerow([row["id"], *(row["timing"].get(key) for key in ("first_status", "first_content", "completed")),
                          row["error"]])
    lines = ["# Метрики прогона", "", f"Режим {manifest['mode']}, сборка {manifest['build_sha'] or 'N/A'}, "
             f"модель {manifest['model'] or 'N/A'}.", "",
             f"Обработано {len(rows)} из {manifest['selected_turns']} реплик.", "",
             "| Метрика | Цель | Результат | N | Режим | Статус |", "|---|---:|---:|---:|---|---|"]
    for entry in summary["table"]:
        values = [f"{value:.4g}" if isinstance(value, float) else "N/A" if value is None else str(value)
                  for value in entry]
        lines.append("| " + " | ".join(values) + " |")
    lines += ["", "Качество измеряется на внутренних данных. REVIEW входит в знаменатель числовых "
              "утверждений и маршрутов, но не засчитывается. Источник и полнота usage доступны в JSON.", ""]
    content = "\n".join(lines)
    (destination / "defense_metrics.md").write_text(content, encoding="utf-8")
    (destination / "report.md").write_text(content + "\nПодробности находятся в summary.json, failures.json и results.jsonl.\n",
                                           encoding="utf-8")
    return summary
