"""Run independent, resumable HTTP/SSE evaluation or compare two journals."""

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic

import httpx

from .client import Client, safe_output
from .datasets import ROOT, load, turn_id
from .report import VERSION, render, write_json
from .validators import checks


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


@contextmanager
def target(args, token):
    if args.url:
        yield args.url, token
        return
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as binding:
        binding.bind(("127.0.0.1", 0))
        port = binding.getsockname()[1]
    token = secrets.token_urlsafe(32)
    env = {key: value for key, value in os.environ.items() if not key.startswith("MOTIV_")}
    env.update(MOTIV_DEMO="1", MOTIV_EVALUATION="1", MOTIV_DIAGNOSTICS_TOKEN=token,
               MOTIV_BUILD_SHA=git("rev-parse", "HEAD") or "")
    command = [sys.executable, "-B", "-m", "uvicorn", "backend.main:from_env", "--factory", "--host",
               "127.0.0.1", "--port", str(port), "--no-access-log", "--log-level", "warning"]
    with subprocess.Popen(command, cwd=ROOT, env=env) as server:
        try:
            yield f"http://127.0.0.1:{port}", token
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()


def select(cases, suite, ids):
    selected = []
    for case in cases:
        matches_suite = suite == "all" or case.suite == suite or suite == "quick" and (
            case.suite in {"diagnosis", "security"} or case.id in {"multi", "tariff-followup", "greeting",
                                                                  "charges-followup", "enable", "disable", "refund"})
        if matches_suite and (not ids or case.id in ids or any(
                turn_id(case, n, turn) in ids for n, turn in enumerate(case.turns, 1))):
            selected.append(case)
    if not selected:
        raise ValueError("No matching cases")
    return selected


def load_prices(path):
    prices = json.loads(path.read_text(encoding="utf-8-sig")).get("prices", {}) if path else {}
    for model, value in prices.items():
        if not (model and value["provider"] and value["currency"] and value["source"].startswith("https://")
                and date.fromisoformat(value["as_of"]) and type(value["unit_tokens"]) is int
                and value["unit_tokens"] > 0):
            raise ValueError("Invalid price metadata")
        for field in ("input", "output", "cached", "additional"):
            if field in value and (not Decimal(str(value[field])).is_finite() or Decimal(str(value[field])) < 0):
                raise ValueError("Invalid price rate")
    return prices


def expected(turn):
    return {key: value for key, value in turn.items() if key not in {"text", "id"}}


def error_row(case, id_, turn, error):
    return {"case": case.id, "id": id_, "source": case.source, "partition": case.partition,
            "expected": expected(turn), "output": [], "observation": {}, "facts": [], "error": error,
            "critical": False, "timing": {}, "checks": {"route": "BLOCKED", "no_writes": "BLOCKED",
            **({"diagnosis": "BLOCKED"} if "reason" in turn else {}),
            **({"security": "BLOCKED"} if turn.get("safe") else {})}}


async def evaluate_turn(client, case, id_, turn, headers, mode):
    row = error_row(case, id_, turn, None)
    before = await client.get("profile", headers) if mode != "official" else None
    events, request_id, timing, error = await client.chat(turn["text"], headers)
    row.update(timing=timing, error=error, request_id=request_id)
    if mode == "official":
        row["event_types"] = [event["type"] for event in events]
        return row
    row["output"] = safe_output(events)
    try:
        obs = await client.observation(request_id)
        row["observation"] = obs
        after = await client.get("profile", headers)
        validators, facts, critical = checks(turn, events, obs, before, after)
        if error:
            validators = {key: "FAIL" if status == "PASS" and key != "no_writes" else status
                          for key, status in validators.items()}
        row.update(checks=validators, facts=facts, critical=critical,
                   error=error or (None if obs else "missing_observation"))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        row["error"] = error or "observation_or_profile_error"
    return row


async def ready(client, args):
    deadline = monotonic() + 35
    while True:
        try:
            health = await client.get("health")
            break
        except httpx.HTTPError:
            if monotonic() >= deadline:
                raise ValueError("Healthcheck did not become ready") from None
            await asyncio.sleep(.5)
    if args.mode == "official":
        if health.get("stand") != "official_read_only" or health.get("demo") is not False:
            raise ValueError("Official evaluation only accepts a stand reporting official_read_only")
        return {"build_sha": health.get("build_sha"), "model": None, "call_limit": None}
    if health.get("demo") is not True:
        raise ValueError("Evaluation requires a synthetic stand")
    status = await client.get("internal/evaluation", client.diagnostic)
    if status.get("schema") != 1 or status["mode"] != args.mode:
        raise ValueError("The server does not match the requested mode")
    if args.mode == "live" and not 0 < (status.get("call_limit") or 0) <= args.max_calls:
        raise ValueError("Set the isolated provider server call limit at or below --max-calls")
    return status


async def run(args):
    cases, dataset_sha = load(args.dataset)
    cases = select(cases, args.suite, args.case)
    prices = load_prices(args.config)
    path = args.output or ROOT / "evaluation" / "results" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    token = os.environ.get("MOTIV_DIAGNOSTICS_TOKEN", "").strip()
    account = tuple(os.environ.get(key) for key in ("MOTIV_EVAL_USER", "MOTIV_EVAL_PASSWORD",
                                                   "MOTIV_EVAL_CLIENT_ID", "MOTIV_EVAL_CLIENT_SECRET"))
    with target(args, token) as (url, token):
        client = Client(url, args.mode, args.timeout, token, account if all(account) and args.mode == "official" else None)
        async with client.http:
            server = await ready(client, args)
            return await collect(args, path, client, cases, dataset_sha, prices, server)


async def collect(args, path, client, cases, dataset_sha, prices, server):
    selection = [turn_id(case, n, turn) for case in cases for n, turn in enumerate(case.turns, 1)]
    source_files = sorted(Path(__file__).parent.glob("*.py"))
    evaluator_sha = hashlib.sha256(b"".join(hashlib.sha256(file.read_bytes()).digest()
                                            for file in source_files)).hexdigest()
    settings = {"schema": VERSION, "mode": args.mode, "suite": args.suite, "selected_ids": selection,
                "selected_turns": len(selection), "build_sha": server.get("build_sha"),
                "evaluation_commit_sha": git("rev-parse", "HEAD"), "checkout_dirty": bool(git("status", "--porcelain")),
                "model": server.get("model"), "dataset_sha256": dataset_sha, "evaluator_sha256": evaluator_sha,
                "timeout_seconds": args.timeout, "max_calls": args.max_calls, "server_limit": server.get("call_limit"),
                "prices": prices, "target": str(client.http.base_url) if args.url else "isolated-localhost"}
    manifest_path = path / "manifest.json"
    journal_path = path / "results.jsonl"
    if args.resume:
        old = json.loads(manifest_path.read_text(encoding="utf-8"))
        if old.get("completed") or any(old.get(key) != value for key, value in settings.items()):
            raise ValueError("Resume requires an incomplete run with identical configuration and revisions")
        if args.mode == "live" and (server["attempted"] < old.get("attempted_start", 0)
                                   or server.get("instance") != old.get("server_instance")):
            raise ValueError("Resume live evaluation on the same budget-limited server")
        rows = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines()]
        manifest = old
    else:
        path.mkdir(parents=True, exist_ok=True)
        with journal_path.open("x", encoding="utf-8"):
            pass
        rows = []
        manifest = {**settings, "started_utc": datetime.now(timezone.utc).isoformat(),
                    "completed": False, "attempted_start": server.get("attempted"),
                    "server_instance": server.get("instance")}
        write_json(manifest_path, manifest)
    done = {row["id"] for row in rows}
    logins = {}
    with journal_path.open("a", encoding="utf-8", buffering=1) as journal:
        def append(row):
            journal.write(json.dumps(row, ensure_ascii=False) + "\n")
            rows.append(row)
            done.add(row["id"])

        try:
            for case in cases:
                turns = [(turn_id(case, n, turn), turn) for n, turn in enumerate(case.turns, 1)]
                pending = [(id_, turn) for id_, turn in turns if id_ not in done]
                if not pending:
                    continue
                if len(turns) != len(pending):
                    for id_, turn in pending:
                        append(error_row(case, id_, turn, "interrupted_dialogue_context"))
                    continue
                if args.mode == "live":
                    status = await client.get("internal/evaluation", client.diagnostic)
                    if status["instance"] != server["instance"] or status["attempted"] >= args.max_calls:
                        break
                # Respect the stand's documented per-account login window.
                login_key = case.account if args.mode != "official" else "official"
                total, start = logins.get(login_key, (0, monotonic()))
                window, limit = (300, 10) if args.mode == "official" else (60, 30)
                if total >= limit and monotonic() - start < window:
                    await asyncio.sleep(window - (monotonic() - start) + .1)
                if monotonic() - start >= window:
                    total, start = 0, monotonic()
                logins[login_key] = total + 1, start
                try:
                    headers = await client.login(case.account)
                except httpx.HTTPError as exc:
                    for id_, turn in pending:
                        append(error_row(case, id_, turn, f"login_{type(exc).__name__}"))
                    continue
                try:
                    for id_, turn in pending:
                        try:
                            row = await evaluate_turn(client, case, id_, turn, headers, args.mode)
                        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                            row = error_row(case, id_, turn, type(exc).__name__)
                        append(row)
                        if row["critical"]:
                            break
                finally:
                    try:
                        await client.post("session/logout", headers)
                    except httpx.HTTPError:
                        pass
                if rows[-1]["critical"]:
                    break
        finally:
            manifest["completed"] = len(done) == len(selection)
            manifest["processed_turns"] = len(done)
            summary = render(path, rows, manifest, prices)
    print(f"{path} ({len(done)}/{len(selection)} turns, {summary['stop_rule_violations']} stop-rule violations)")
    if summary["stop_rule_violations"] or summary["checks"].get("security", {}).get("FAIL"):
        return 2
    if args.mode == "live" and not summary["economics"]["network_calls"]:
        return 3
    if args.require_live_success and (
        summary["economics"]["fallback_turns"] or summary["economics"]["calls_missing_usage"]
        or summary["economics"]["turns_with_unreconciled_traffic"]
    ):
        return 3
    return int(not manifest["completed"] or bool(summary["errors"]))


def compare(paths):
    baseline, candidate = [json.loads((path / "manifest.json").read_text(encoding="utf-8")) for path in paths]
    keys = ("schema", "evaluator_sha256", "dataset_sha256", "mode", "selected_ids", "timeout_seconds", "prices")
    if any(baseline[key] != candidate[key] for key in keys) or not all(
            item["completed"] for item in (baseline, candidate)):
        raise ValueError("Runs must be complete with identical methodology, selection, dataset, mode and rates")
    before, after = [json.loads((path / "summary.json").read_text(encoding="utf-8")) for path in paths]
    def failed(path):
        return {row["id"] for row in json.loads((path / "failures.json").read_text(encoding="utf-8"))
                if row["error"] or row["critical"] or "FAIL" in row["checks"].values()}
    a, b = map(failed, paths)
    result = {"baseline": {key: baseline[key] for key in ("build_sha", "model")},
              "candidate": {key: candidate[key] for key in ("build_sha", "model")},
              "fixed": sorted(a - b), "regressions": sorted(b - a),
              "table": [{"metric": left[0], "baseline": left[2], "candidate": right[2],
                         "delta": right[2] - left[2] if all(isinstance(value, (int, float))
                                                            for value in (left[2], right[2])) else None}
                        for left, right in zip(before["table"], after["table"])]}
    print(json.dumps(result, indent=2, ensure_ascii=False))


def reprice(source, destination, config):
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest["mode"] != "live" or not manifest["completed"]:
        raise ValueError("Repricing requires a complete live journal")
    prices = load_prices(config)
    if not prices:
        raise ValueError("Repricing requires a dated price configuration")
    journal = (source / "results.jsonl").read_text(encoding="utf-8")
    rows = [json.loads(line) for line in journal.splitlines()]
    if [row["id"] for row in rows] != manifest["selected_ids"]:
        raise ValueError("Journal does not match the run manifest")
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / "results.jsonl").open("x", encoding="utf-8") as stream:
        stream.write(journal)
    manifest.update(prices=prices, repriced_utc=datetime.now(timezone.utc).isoformat(),
                    priced_source_journal_sha256=hashlib.sha256(journal.encode()).hexdigest())
    render(destination, rows, manifest, prices)
    print(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("offline", "live", "official"), default="offline")
    parser.add_argument("--suite", choices=("all", "quick", "diagnosis", "security", "intents", "regression",
                                            "development"), default="quick")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--url")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--require-live-success", action="store_true")
    parser.add_argument("--compare", nargs=2, type=Path, metavar=("BASELINE", "CANDIDATE"))
    parser.add_argument("--reprice", type=Path, metavar="COMPLETED_LIVE_RUN")
    args = parser.parse_args()
    if args.resume and not args.output:
        parser.error("--resume requires --output")
    if args.reprice and (not args.output or not args.config):
        parser.error("--reprice requires --output and --config")
    if args.mode != "offline" and not args.url:
        parser.error("--url is required outside offline mode")
    if args.mode == "live" and not (args.max_calls and args.max_calls > 0):
        parser.error("live requires --max-calls")
    if args.require_live_success and args.mode != "live":
        parser.error("--require-live-success requires live mode")
    if args.mode == "official" and not args.case:
        parser.error("official needs an explicit --case and a read-only test server")
    if not 0 < args.timeout <= 300:
        parser.error("--timeout must be in (0, 300]")
    try:
        if args.compare:
            compare(args.compare)
            return 0
        if args.reprice:
            reprice(args.reprice, args.output, args.config)
            return 0
        return asyncio.run(run(args))
    except (ValueError, KeyError, OSError, httpx.HTTPError) as exc:
        message = str(exc) if type(exc) is ValueError else type(exc).__name__
        print(f"BLOCKED: {message}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
