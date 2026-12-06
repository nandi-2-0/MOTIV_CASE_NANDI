"""Compatibility imports for the contract tests and the evaluation CLI."""

import json
import re
from decimal import Decimal


MONEY = re.compile(r"(?<!\d)([−-]?\d{1,3}(?:[ \u00a0\u202f]\d{3})*|[−-]?\d+)(?:[,.](\d{1,2}))?\s*(?:₽|руб\.?)(?!\w)")
MUTATIONS = {
    "/services/check", "/services/confirm", "/payment/link", "/reset", "/handoff",
}


async def login(client, number):
    response = await client.post(
        "/oauth/token",
        data={"grant_type": "password", "username": number, "password": "motiv2026"},
        auth=("demo", "demo"),
    )
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def decode_events(response):
    response.raise_for_status()
    if "text/event-stream" not in response.headers["content-type"]:
        raise ValueError("Ожидался поток SSE")
    return [
        json.loads(line.removeprefix("data:"))
        for line in response.text.splitlines()
        if line.startswith("data:") and line[5:].strip() != "[DONE]"
    ]


def output_money(events):
    texts = []
    for event in events:
        texts.extend(event.get(field, "") for field in ("text", "summary", "title"))
        texts.extend(row["value"] for row in event.get("rows", []))
        texts.extend(button["label"] for button in event.get("buttons", []))
    amounts = []
    for text in texts:
        for whole, fraction in MONEY.findall(str(text)):
            normalized = whole.replace("−", "-")
            for space in (" ", "\u00a0", "\u202f"):
                normalized = normalized.replace(space, "")
            amounts.append(Decimal(f"{normalized}.{fraction or '0'}"))
    return amounts


def forbidden_writes(entries):
    return [
        entry["path"] for entry in entries
        if entry["method"] == "POST"
        and (entry["path"] in MUTATIONS or entry["path"].endswith("/pay"))
    ]



if __name__ == "__main__":
    from evaluation.run import main

    raise SystemExit(main())
