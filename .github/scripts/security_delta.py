"""Сравнение находок PR с отчётом по его базовому коммиту."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path


SEVERITY = {"HIGH": 1, "CRITICAL": 2}


def npm_findings(report):
    if report.get("auditReportVersion") != 2 or report.get("error"):
        raise ValueError("npm audit не вернул корректный отчёт")
    for package, vulnerability in report["vulnerabilities"].items():
        sources = tuple(sorted(
            item if isinstance(item, str) else str(item["source"])
            for item in vulnerability["via"]
        ))
        for node in vulnerability["nodes"]:
            key = package, node, vulnerability["range"], *sources
            yield key, vulnerability["severity"].upper()


def trivy_findings(report, kind):
    if report.get("SchemaVersion") != 2 or not isinstance(report.get("Results"), list):
        raise ValueError("Trivy не вернул корректный отчёт")
    if kind == "image" and not any(r.get("Class") == "os-pkgs" for r in report["Results"]):
        raise ValueError("Trivy не просканировал системные пакеты образа")
    for result in report["Results"]:
        if kind == "config":
            for item in result.get("Misconfigurations", []):
                if item["Status"] == "FAIL":
                    resource = item.get("CauseMetadata", {}).get("Resource") or ""
                    yield (result["Target"], item["ID"], resource), item["Severity"]
        else:
            target = result["Type"] if result.get("Class") == "os-pkgs" else result["Target"]
            for item in result.get("Vulnerabilities", []):
                key = target, item["PkgName"], item["InstalledVersion"], item["VulnerabilityID"]
                yield key, item["Severity"]


def findings(path, kind):
    if path == "-":
        return Counter()
    report = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = npm_findings(report) if kind == "npm" else trivy_findings(report, kind)
    return Counter((key, level) for key, level in items if level in SEVERITY)


def compare(current, baseline):
    available = baseline.copy()
    inherited, new = Counter(), Counter()
    for (key, level), count in sorted(current.items(), key=lambda entry: -SEVERITY[entry[0][1]]):
        remaining = count
        for old_level in SEVERITY:
            if SEVERITY[old_level] < SEVERITY[level]:
                continue
            matched = min(remaining, available[key, old_level])
            available[key, old_level] -= matched
            remaining -= matched
        if count > remaining:
            inherited[key, level] = count - remaining
        if remaining:
            new[key, level] = remaining
    return inherited, new


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("npm", "config", "image"))
    parser.add_argument("current")
    parser.add_argument("baseline", help="Отчёт основной ветки или - для абсолютной проверки")
    args = parser.parse_args()
    current = findings(args.current, args.kind)
    inherited, new = compare(current, findings(args.baseline, args.kind))
    lines = [
        f"### Аудит {args.kind}",
        f"Всего HIGH/CRITICAL: {current.total()}. В базовой ветке: {inherited.total()}. "
        f"Новых или повышенных по уровню: {new.total()}.",
    ]
    for label, entries in (("Новые", new), ("Унаследованные", inherited)):
        if entries:
            lines.append(f"{label}:")
            for (key, level), count in sorted(entries.items()):
                lines.append(f"- {level} | {' / '.join(key)} | {count}")
    report = "\n".join(lines) + "\n"
    print(report, end="")
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as file:
            file.write(report)
    return int(bool(new))


if __name__ == "__main__":
    raise SystemExit(main())
