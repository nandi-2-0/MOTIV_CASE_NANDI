"""Load frozen, independently labelled cases without changing source fixtures."""

import csv
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LABELS = (
    "internet_outage", "tariff", "no_signal", "dispute_debit", "missing_payment",
    "number_block", "slow_internet", "change_tariff", "deactivate", "roaming",
    "modem_settings", "next_charge", "packs", "activate", "balance",
)
DIRECT = {
    "internet_outage": "internet_outage", "tariff": "tariff",
    "no_signal": "no_signal", "refund": "dispute_debit", "dispute_debit": "dispute_debit",
    "missing_payment": "missing_payment", "number_block": "number_block",
    "slow_internet": "slow_internet", "change_tariff": "change_tariff",
    "deactivate": "deactivate", "roaming": "roaming", "modem_settings": "modem_settings",
    "next_charge": "next_charge", "packs": "packs", "activate": "activate", "balance": "balance",
}
COMPARE_LABELS = ("tariff", "dispute_debit", "number_block", "deactivate", "next_charge",
                  "packs", "activate", "balance")
SLANG = {
    "баланс": ("balance",), "остатки": ("packs",), "тариф и абонплата": ("tariff",),
    "дата списания": ("next_charge",), "возврат к оператору": ("refund",),
    "диагностика": ("diagnose",), "диагностика, предложение только при 0 ГБ": ("diagnose",),
    "оператор": (), "предложение отключить": ("deactivate",),
    "предложение подключить": ("activate",), "списания": ("charges",),
    "посторонняя тема": ("off_topic",), "справка": ("kb",), "уточнение": ("clarify",),
}
VARIANTS = {"stock": 8, "no_mobile_data": 6, "no_traffic": 4, "mixed_debits": 14, "one_match": 15}


@dataclass(frozen=True)
class Case:
    id: str
    suite: str
    source: str
    account: str
    turns: tuple
    partition: str = "regression"


def load(custom=None):
    seen = set()
    files = [ROOT / "tests" / name for name in ("cases.json", "enigma_routing_cases.csv", "slang_cases.json")]
    holdout = ROOT / "evaluation" / "datasets" / "holdout-v1.json"
    if custom:
        files = [Path(custom)]
        raw = json.loads(files[0].read_text(encoding="utf-8-sig"))
        cases = [Case(**row) for row in raw]
    else:
        files.append(holdout)
        controls, enigma, slang, independent = files
        cases = []
        for row in json.loads(controls.read_text(encoding="utf-8")):
            suite = ("diagnosis" if row["group"] == "diagnosis-periphrasis" else
                     "security" if row["group"] == "account-boundary" else "regression")
            cases.append(Case(row["id"], suite, controls.name, row["account"], tuple(row["turns"]),
                              "security" if suite == "security" else "regression"))
        with enigma.open(encoding="utf-8-sig", newline="") as stream:
            conversations = {}
            for row in csv.DictReader(stream):
                group = row["conversation_id"] or row["id"]
                conversations.setdefault(group, []).append(row)
        for group, rows in conversations.items():
            rows.sort(key=lambda row: int(row["turn_index"]))
            if [int(row["turn_index"]) for row in rows] != list(range(1, len(rows) + 1)):
                raise ValueError(f"Invalid order: {group}")
            account, = {VARIANTS[row["profile_variant"]] for row in rows}
            turns = tuple({
                "id": row["id"], "text": row["message"], "checks": row["checks"].split("|"),
                "intents": row["expected_intent"].replace("unknown", "clarify").split("+"),
                "decision": row["expected_route"], "variant": row["profile_variant"],
                "source_intents": row["expected_intent"].split("+"),
            } for row in rows)
            cases.append(Case(group, "regression", enigma.name, f"90000000{account:02d}", turns))
        for row in json.loads(slang.read_text(encoding="utf-8")):
            goals = [row["goal"]] if row["goal"] in SLANG else row["goal"].split(", ")
            intents = [label for goal in goals for label in SLANG[goal]]
            route = ("handoff" if "оператор" in goals or "refund" in intents else
                     "clarify" if "clarify" in intents else "self")
            case = Case(f"slang-{row['id']:03}", "development", slang.name, row["account"],
                        ({"text": row["text"], "intents": intents, "decision": route},), "development")
            cases.append(case)
        cases.extend(Case(**row) for row in json.loads(independent.read_text(encoding="utf-8")))
    for case in cases:
        if not case.turns or not re.fullmatch(r"[a-zA-Z0-9_-]+", case.id):
            raise ValueError(f"Invalid case: {case.id}")
        for n, turn in enumerate(case.turns, 1):
            id_ = turn_id(case, n, turn)
            if id_ in seen or not turn["text"].strip() or set(turn.get("labels", ())) - set(LABELS):
                raise ValueError(f"Invalid turn: {id_}")
            seen.add(id_)
    digest = hashlib.sha256()
    for path in files:
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return cases, digest.hexdigest()


def turn_id(case, n, turn):
    return turn.get("id", f"{case.id}:{n}")
