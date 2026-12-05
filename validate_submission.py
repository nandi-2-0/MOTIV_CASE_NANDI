"""Validate the Enigma Hack submission package against the published format."""

import argparse
import csv
import re
import sys
from collections import Counter
from pathlib import Path


HEADER = ["id", "intent_id", "decision"]
EXPECTED_IDS = {f"m{number:03d}" for number in range(1, 151)}
INTENTS = {str(number) for number in range(16)}
DECISIONS = {"self", "clarify", "handoff"}
RISK_LIMIT = 1000


def read_csv(path, errors, *, check_labels):
    ids = Counter()
    try:
        with path.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.reader(source, delimiter=",", strict=True)
            if next(reader, None) != HEADER:
                errors.append(f"{path.name}: ожидался заголовок {','.join(HEADER)}")
                return ids

            for row in reader:
                location = f"{path.name}:{reader.line_num}"
                if len(row) != len(HEADER):
                    errors.append(f"{location}: ожидалось три поля, получено {len(row)}")
                    continue

                message_id, intent, decision = row
                ids[message_id] += 1
                if check_labels and intent not in INTENTS:
                    errors.append(f"{location} ({message_id}): недопустимый intent_id {intent!r}")
                if check_labels and decision not in DECISIONS:
                    errors.append(f"{location} ({message_id}): недопустимый decision {decision!r}")
    except (OSError, UnicodeError, csv.Error) as error:
        errors.append(f"{path.name}: ошибка чтения CSV — {error}")
    return ids


def check_ids(path, ids, expected, errors):
    duplicates = sorted(message_id for message_id, count in ids.items() if count > 1)
    missing = sorted(expected - ids.keys())
    extra = sorted(ids.keys() - expected)
    for description, items in (
        ("дубликаты ID", duplicates),
        ("пропущенные ID", missing),
        ("посторонние ID", extra),
    ):
        if items:
            errors.append(f"{path.name}: {description} — {', '.join(map(repr, items))}")


def check_answer(path, errors):
    try:
        answer = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        errors.append(f"{path.name}: ошибка чтения текста — {error}")
        return None

    risk, heading, method = answer.partition("\n\nМетод разметки\n")
    if not heading or not method.strip():
        errors.append(f"{path.name}: заполни раздел «Метод разметки» после двух сценариев")

    headings = re.findall(r"^№\s*(\d+)\.", risk, flags=re.MULTILINE)
    if len(headings) != 2 or len(set(headings)) != 2 or any(
        number not in INTENTS - {"0"} for number in headings
    ):
        errors.append(f"{path.name}: ожидаются два разных намерения с номерами от 1 до 15")

    size = len(risk.rstrip("\n"))
    if size > RISK_LIMIT:
        errors.append(f"{path.name}: {size} знаков в сценариях при лимите {RISK_LIMIT}")
    return size


def main():
    parser = argparse.ArgumentParser(description="Проверить комплект Enigma Hack × МОТИВ.")
    parser.add_argument(
        "--directory",
        type=Path,
        default=Path(__file__).resolve().parent / "enigma-submission",
        help="папка с submission.csv и answer.txt",
    )
    parser.add_argument("--template", type=Path, help="путь к sample_submission.csv организаторов")
    args = parser.parse_args()

    errors = []
    submission = args.directory / "submission.csv"
    submission_ids = read_csv(submission, errors, check_labels=True)
    check_ids(submission, submission_ids, EXPECTED_IDS, errors)

    if args.template is not None:
        template_ids = read_csv(args.template, errors, check_labels=False)
        check_ids(args.template, template_ids, EXPECTED_IDS, errors)
        if submission_ids.keys() != template_ids.keys():
            errors.append("Наборы ID в submission.csv и шаблоне различаются")

    risk_size = check_answer(args.directory / "answer.txt", errors)
    if errors:
        print("Ошибки проверки:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print(f"submission.csv — {len(submission_ids)} уникальных ID, формат и значения проверены.")
    print(f"answer.txt — два намерения, {risk_size} из {RISK_LIMIT} знаков в сценариях.")
    if args.template is not None:
        print("Набор ID совпадает с шаблоном организаторов.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
