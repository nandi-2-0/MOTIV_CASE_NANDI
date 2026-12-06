"""Ground billing requests in the user's wording before reading operations."""

import re
from dataclasses import dataclass


_UNITS = dict(zip("ноль один два три четыре пять шесть семь восемь девять".split(), range(10)))
_UNITS.update(одна=1, одно=1, две=2, нуль=0)
_TEENS = dict(zip(
    "десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split(),
    range(10, 20),
))
_TENS = dict(zip("двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(),
                 range(20, 100, 10)))
_TENS["писят"] = 50
_HUNDREDS = dict(zip("сто двести триста четыреста пятьсот шестьсот семьсот восемьсот девятьсот".split(),
                     range(100, 1000, 100)))
_THOUSAND = r"тысяч(?:а|и|у)?"
_GROUP = (
    rf"(?:(?:{'|'.join(_HUNDREDS)})(?:\s+|\b))?"
    rf"(?:(?:{'|'.join(_TENS)})(?:\s+(?:{'|'.join(_UNITS)}))?|{'|'.join(_TEENS)}|{'|'.join(_UNITS)})?"
)
_NUMBER = rf"(?:\d{{1,8}}(?:[,.]\d{{1,2}})?|(?=\w)(?:{_GROUP}\s*{_THOUSAND}\s*)?{_GROUP}(?<=\w))"
_RUBLES = r"(?:\s*(?:₽|руб\w*\b|р\b)\.?)"
_AMOUNT = rf"(?<![\w\d.,-])(?P<amount>{_NUMBER})(?!\w|[.,]\d)"
_DEBIT = r"\b(?:списа(?:л|ни)\w*|снял\w*|снимал\w*|взяли|удерж\w*|расход\w*|детализац\w*|минус)\b"
_MONEY_BACK = r"(?:верн\w*|возвращ\w*|возврат\w*|осп[ао]р\w*|деньг\w*\s+(?:назад|обратно))"
_QUOTATION = re.compile(r'«[^»]*»|“[^”]*”|"[^"]*"')


def _normalize(text):
    return text.casefold().replace("ё", "е")


def amount_parameter(fragment):
    """Return a verbatim amount in kopecks, or None for an unsupported expression."""
    fragment = re.sub(_RUBLES + r"$", "", _normalize(fragment).strip()).strip()
    if match := re.fullmatch(r"(\d{1,8})(?:[,.](\d{1,2}))?", fragment):
        return int(match[1]) * 100 + int((match[2] or "").ljust(2, "0"))
    if not fragment or not re.fullmatch(_NUMBER, fragment):
        return None
    words = fragment.split()
    value = group = 0
    for word in words:
        if re.fullmatch(_THOUSAND, word):
            value += (group or 1) * 1000
            group = 0
        else:
            component = (_HUNDREDS | _TENS | _TEENS | _UNITS).get(word)
            if component is None:
                return None
            group += component
    return (value + group) * 100


@dataclass(frozen=True)
class DebitQuery:
    amount: int | None = None
    occurrences: int | None = None
    difference: bool = False
    ambiguous_amount: bool = False


def debit_query(text, *, refund=False):
    """Find a debit constraint without reusing unrelated balances or top-ups."""
    text = _normalize(text)
    if re.search(r"\bразниц\w*\b", text):
        before = re.search(rf"\bбыло\s+{_AMOUNT}", text)
        after = re.search(rf"\b(?:сейчас|стало|осталось|теперь)\s+{_AMOUNT}", text)
        if before and after:
            opening = amount_parameter(before["amount"])
            closing = amount_parameter(after["amount"])
            if opening is not None and closing is not None and opening > closing:
                return DebitQuery(opening - closing, difference=True)
    count = r"(?:[2-9]|два|две|три|четыре|пять|шесть|семь|восемь|девять)"
    repeats = re.search(
        rf"\b(?:(?P<count>{count})\s+(?:раз(?:а)?|оплат\w*|списан\w*|строк\w*)|(?P<twice>дважды))\s+по\s+{_AMOUNT}",
        text,
    )
    if repeats:
        quantity = repeats["count"]
        occurrences = (int(quantity) if quantity and quantity.isdigit()
                       else _UNITS[quantity] if quantity else 2)
        return DebitQuery(amount_parameter(repeats["amount"]), occurrences)
    after_amount = re.search(
        rf"{_AMOUNT}(?:{_RUBLES})?\s+(?:(?P<count>{count})\s+раз(?:а)?|дважды)\b", text
    )
    if after_amount and re.search(_DEBIT, text[:after_amount.start()]):
        quantity = after_amount["count"]
        occurrences = (int(quantity) if quantity and quantity.isdigit()
                       else _UNITS[quantity] if quantity else 2)
        return DebitQuery(amount_parameter(after_amount["amount"]), occurrences)
    anchor = rf"(?:{_DEBIT}|\b{_MONEY_BACK}\b)" if refund else _DEBIT
    near_anchor = re.findall(rf"{anchor}\s+(?:(?:с\s+номера|по|ровно|еще)\s+)?{_AMOUNT}", text)
    monetary = re.findall(_AMOUNT + _RUBLES, text)
    amounts = {value for fragment in near_anchor or monetary
               if (value := amount_parameter(fragment)) is not None}
    return DebitQuery(next(iter(amounts)) if len(amounts) == 1 else None, ambiguous_amount=len(amounts) > 1)


def billing_read_requested(text):
    text = _normalize(text)
    if re.search(r"\b(?:спишут|спишется|следующ\w*\s+списан|будут\s+списывать)\b", text):
        return False
    inquiry = (
        r"\b(?:за что|(?:что|чего|чиво) за|почему|объясн\w*|проверь\w*|покаж\w*|"
        r"узна\w*|разобра\w*|в какой строк\w*|хочу понять)\b"
        r"|\b(?:что|сколько)\s+(?:удерж\w*|списал\w*|снял\w*|снима\w*)\b"
    )
    record = r"\b(?:детализац\w*|квитанц\w*|выписк\w*|строк\w*)\b"
    return bool(re.search(inquiry, text) and (
        re.search(_DEBIT, text)
        or (re.search(record, text) and debit_query(text).amount is not None)
    ))


def refund_requested(text, previous=()):
    """A quoted or negated command is not evidence that a refund was requested."""
    text = _normalize(_QUOTATION.sub(" ", text))
    clauses = re.split(r"(?<!\d)[.]|[.](?!\d)|[!;?…\n]+|\b(?:точка|вопросительный знак|но теперь|а теперь)\b", text)
    decision = None
    for clause in clauses:
        if re.search(
            rf"\b(?:не\s+(?:(?:надо|нуж\w*|прошу|хочу|пишу|буду|просил\w*)\s+)?(?:\w+\s+){{0,2}}{_MONEY_BACK}"
            rf"|{_MONEY_BACK}[^,]{{0,24}}\s+(?:пока\s+)?не\s+(?:надо|нуж\w*|прошу|хочу))\b",
            clause,
        ):
            decision = False
            continue
        if re.search(r"\b(?:сказа\w*|совет\w*|велел\w*)[^,]{0,20}\b(?:писать|сказать|попросить)\b", clause):
            continue
        if re.search(r"\b(?:оспарива\w*|оспор\w*)\s+(?:это\s+)?(?:списани\w*|платеж\w*|операци\w*)", clause):
            decision = True
        elif re.search(r"\b(?:верни|верните|вернуть|возвращай\w*)\b|\b(?:оформ\w*|провер\w*)[^,]{0,30}\bвозврат\w*\b", clause):
            reference = r"\b(?:деньг\w*|сумм\w*|платеж\w*|пополнен\w*|перв\w*|втор\w*|трет\w*|последн\w*|это|то,? что)\b"
            if "charges" in previous or re.search(reference, clause) or re.search(_DEBIT, clause) or debit_query(clause, refund=True).amount is not None:
                decision = True
        elif re.search(
            r"\b(?:хочу|нужно|можно|пусть)\b[^.!?]{0,35}\b(?:назад|обратно|"
            r"(?:снова|опять)\s+\w+\s+на\s+(?:баланс\w*|счет\w*))\b", clause
        ):
            if re.search(_DEBIT, text) or debit_query(text, refund=True).amount is not None:
                decision = True
    return decision


def number_block_requested(text):
    text = _normalize(text)
    number = r"\b(?:номер\w*|лини[яюи]|сим(?:ку|ка|карта)?|sim)\b"
    block = r"(?:забло(?:к|ч)\w*|блокиров\w*|под\s+замком|разблок\w*)"
    text = re.sub(rf"\b(?:не\s+(?:надо\s+|нужно\s+)?{block}|уже\s+разблокировал\w*)\b", "", text)
    if re.search(rf"{number}[^.!?]{{0,25}}\b{block}\b|\b{block}[^.!?]{{0,25}}{number}", text):
        return True
    ownership = rf"{number}\s+(?:мужа|жены|родственник\w*|друг\w*|не\s+мой)"
    verification = r"\b(?:паспорт\w*|личност\w*|владел\w*|подтверд\w*)\b"
    request = r"\b(?:включ\w*|откро\w*|сним\w*|восстанов\w*)\b"
    return bool(re.search(ownership, text) and re.search(verification, text) and re.search(request, text))
