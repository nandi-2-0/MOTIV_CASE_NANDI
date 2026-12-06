"""Verify a simulated subscriber journey through the running Compose WebView proxy."""

import argparse
import asyncio
import json
import re
from pathlib import Path

from .client import Client
from .report import write_json


async def smoke(url, checkpoint, after_restart):
    client = Client(url, "offline", 20, "")
    async with client.http:
        health = await client.get("health")
        if not (health.get("ok") and health.get("demo") and health.get("appeals")):
            raise RuntimeError("Smoke requires the synthetic Compose stack and PostgreSQL")
        anonymous = await client.http.get("profile")
        if anonymous.status_code != 401:
            raise RuntimeError("Profile is accessible without subscriber authentication")
        headers = await client.login("9000000006")
        try:
            appeals = (await client.get("appeals", headers))["results"]
            if after_restart:
                saved = json.loads(checkpoint.read_text(encoding="utf-8"))
                if saved["appeal_id"] not in {row["id"] for row in appeals}:
                    raise RuntimeError("Appeal was lost on restart")
                return

            old = await client.get("profile", headers)
            events, _, _, error = await client.chat("Какой у меня тариф и баланс?", headers)
            labels = {row["label"] for event in events if event["type"] == "card" for row in event["rows"]}
            if error or not {"Тариф", "Баланс", "Остаток", "Следующее списание"} <= labels:
                raise RuntimeError("Expected subscriber data card")
            events, _, _, error = await client.chat("Подключите услугу «Мобильный интернет»", headers)
            proposal = next((button for event in events for button in event.get("buttons", ())
                             if button.get("kind") == "service" and button.get("service_id") == 1244), None)
            if error or proposal is None or old != await client.get("profile", headers):
                raise RuntimeError("Expected a proposal with no automatic change")
            params = {name: proposal[name] for name in ("service_id", "action", "proposal_id")}
            result = await client.post("services/check", headers, json=params)
            if old != await client.get("profile", headers):
                raise RuntimeError("A service changed before SMS confirmation")
            inbox = await client.get("sms", headers)
            code = re.search(r"\b\d{6}\b", inbox["messages"][-1]["text"]).group()
            confirmed = await client.post("services/confirm", headers,
                                          json={"query_id": result["query_id"], "verify_code": code})
            new = await client.get("profile", headers)
            active = {row["id"] for row in new["billing"]["services"]["service"]}
            if not confirmed.get("ok") or 1244 not in active or old["billing"]["balance"] != new["billing"]["balance"]:
                raise RuntimeError("Expected the confirmed free service activation")

            history = (await client.get("appeals", headers))["results"]
            if not history:
                raise RuntimeError("Chat exchange is missing from the subscriber history")
            appeal_id = history[0]["id"]
            detail = await client.get(f"appeals/{appeal_id}", headers)
            if detail.get("id") != appeal_id:
                raise RuntimeError("Appeal detail does not match the listing")
            other = await client.login("9000000008")
            try:
                denial = await client.http.get(f"appeals/{appeal_id}", headers=other)
                if denial.status_code not in {403, 404}:
                    raise RuntimeError("An appeal was accessible to a second synthetic subscriber")
            finally:
                await client.post("session/logout", other)
            if checkpoint:
                checkpoint.parent.mkdir(parents=True, exist_ok=True)
                write_json(checkpoint, {"appeal_id": appeal_id})
        finally:
            await client.post("session/logout", headers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:3000/api")
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--after-restart", action="store_true")
    args = parser.parse_args()
    if args.after_restart and not args.checkpoint:
        parser.error("--after-restart requires --checkpoint")
    asyncio.run(smoke(args.url, args.checkpoint, args.after_restart))
    print("Synthetic Compose journey verified")


if __name__ == "__main__":
    main()
