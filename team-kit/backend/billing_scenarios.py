"""Look up a standalone read handler for a narrowly scoped billing question."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BillingCandidate:
    intent: str
    reason: str


_DATE_GOAL = re.compile(
    r"\b(?:когда|число|какого\s+(?:числа|дня)|в\s+како[йю]\s+(?:день|дату)|дат[ауеы])\b"
)
_SCHEDULE = re.compile(
    r"\b(?:спиш\w*|списан\w*|списыва\w*|сним\w*|возьм\w*|берут|очередн\w*|ближайш\w*|следующ\w*)\b"
)
_PAST = re.compile(r"\b(?:вчера\w*|позавчера|сегодня\w*|только\s+что)\b")
_PAST_DEBIT = re.compile(
    r"\b(?:списал\w*|снял\w*|удержал\w*|ушл[иоа]|дел(?:ись|ось|ась)|пропал\w*)\b"
)
_EXPLANATION_GOAL = re.compile(r"\b(?:куда|почему|за\s+что|из-за\s+чего|объясн\w*)\b")
_FUNDS = re.compile(r"\b(?:деньг\w*|денег|средств\w*|сумм\w*)\b")
_MONEY = re.compile(r"\b(?:деньг\w*|денег|баланс\w*|счет[ауе]?|кошельк\w*|средств\w*)\b")
_TARIFF_FEE = re.compile(
    r"\b(?:абонплат\w*|абонентск\w+\s+плат\w*)\b"
    r"|\b(?:плат\w*|списан\w*|деньг\w*)\s+(?:по|за|с)\s+(?:(?:мой|моему|моего)\s+)?тариф\w*\b"
)
_COVERAGE_GOAL = re.compile(
    r"\b(?:достан\w*|дотян\w*|потян\w*|смогу\s+ли\s+оплатить)\b"
)
_OUT_OF_SCOPE = re.compile(
    r'[«»“”"\d;\n]|[.!?]+\s+\S'
    r"|\b(?:и|или|но|зато|если|не|минут\w*|гиг\w*|гб|смс|sms|подписк\w*|пакет\w*|"
    r"банк\w*|карт\w*|оператор\w*|отключ\w*|подключ\w*|верн\w*|возврат\w*|"
    r"зачис\w*|пополн\w*|перевод\w*|огранич\w*|запрет\w*|советова\w*|сказал\w*)\b"
)
_HISTORICAL_DATE = re.compile(
    r"\b(?:вчера\w*|позавчера|прошл\w*|предыдущ\w*|последн\w*|был\w*|"
    r"списал\w*|снял\w*|удержал\w*|ушл[иоа])\b"
)


def search_billing_scenario(message: str) -> BillingCandidate | None:
    """Return one registered read handler, or leave the request to normal routing."""
    text = message.casefold().replace("ё", "е").strip()
    if _OUT_OF_SCOPE.search(text):
        return None

    candidates = []
    if (
        _DATE_GOAL.search(text) and _TARIFF_FEE.search(text) and _SCHEDULE.search(text)
        and not _HISTORICAL_DATE.search(text)
    ):
        candidates.append(BillingCandidate("next_charge", "date_of_scheduled_tariff_fee"))
    if (
        _EXPLANATION_GOAL.search(text) and _PAST.search(text)
        and _PAST_DEBIT.search(text) and _FUNDS.search(text)
    ):
        candidates.append(BillingCandidate("charges", "explain_dated_debit"))
    if (
        _COVERAGE_GOAL.search(text) and _MONEY.search(text) and _TARIFF_FEE.search(text)
        and not _HISTORICAL_DATE.search(text)
    ):
        candidates.append(BillingCandidate("coverage", "funds_for_tariff_fee"))
    return candidates[0] if len(candidates) == 1 else None
