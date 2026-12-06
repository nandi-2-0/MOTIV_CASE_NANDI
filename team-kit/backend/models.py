"""Автономные адаптеры классификации и синтеза с проверкой ответов."""

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from time import perf_counter
from typing import Protocol

from .billing_queries import billing_read_requested, debit_query, number_block_requested, refund_requested
from .chat_diagnostics import record
from .intent_graph import retrieve_intent


INTENTS = frozenset({
    "balance", "coverage", "tariff", "packs", "next_charge", "charges", "payments", "topup", "diagnose",
    "activate", "deactivate", "refund", "operator", "kb", "clarify", "off_topic",
    "service_price", "service_options", "debt", "connection_blockers", "number_block",
    "nearest_office",
    "service_price", "service_options", "service_help", "operator_contacts", "debt", "connection_blockers", "number_block",
})
ACTION_INTENTS = {"activate", "deactivate"}
READ_PARAMETERS = {
    "charges": {"period", "amount", "target"},
    "refund": {"period", "amount", "target"},
    "payments": {"period", "amount", "mode"},
    "topup": {"amount"},
    "operator": {"period", "amount", "reason"},
    "packs": {"data", "minutes", "sms"},
    "service_price": {"target"},
    "service_options": {"target", "condition", "scope"},
    "clarify": {"target"},
}


PAYMENT_MODES = frozenset({"history", "verify"})
OPERATOR_REASONS = frozenset({"person", "missing_payment"})
CATALOG_SCOPES = frozenset({"catalog", "active", "data_packs"})
ROAMING_SETUP_TOPIC = "роуминг настройки интернета"


@dataclass(frozen=True)
class ModelCall:
    provider: str
    task: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    error: str | None = None
    simulated: bool = True
    price: float | None = None
    validation_error: str | None = None
    usage: dict | None = None


@dataclass(frozen=True)
class ProviderReply:
    payload: object
    provider: str
    input_tokens: int
    output_tokens: int
    error: str | None = None
    simulated: bool = False
    usage: dict | None = None


@dataclass(frozen=True)
class Route:
    intents: tuple[str, ...]
    yesterday: bool
    service_query: str
    source: str
    calls: tuple[ModelCall, ...]
    retries: int
    service_queries: tuple[tuple[str, str], ...] = ()
    kb_query: str = ""
    date_mentioned: date | None = None
    amount_mentioned: int | None = None
    classified_intents: tuple[str, ...] = ()
    horizon_days: int | None = None
    unresolved: bool = False
    parameters: dict[str, dict[str, str]] | None = None
    model_plan: dict | None = None


@dataclass(frozen=True)
class Synthesis:
    facts: tuple[str, ...]
    source: str
    calls: tuple[ModelCall, ...]
    retries: int = 0


class RoutingProvider(Protocol):
    async def classify(self, message: str, previous: tuple[str, ...]) -> object: ...


class StrongProvider(RoutingProvider, Protocol):
    async def synthesize(self, message: str, facts: tuple[str, ...]) -> object: ...


def _normalize(text: str) -> str:
    return text.casefold().replace("ё", "е")


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


DAY_WORDS = {"один": 1, "два": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6,
             "семь": 7, "восемь": 8, "девять": 9, "десять": 10}


def requested_horizon(text: str) -> int | None:
    values = set()
    if _has(r"\bдо завтра\b", _normalize(text)):
        values.add(1)
    for token in re.findall(r"\b(\d{1,3}|" + "|".join(DAY_WORDS) + r")\s+(?:дня|дней|день|суток|сутки)\b", _normalize(text)):
        value = int(token) if token.isdigit() else DAY_WORDS[token]
        if 1 <= value <= 366:
            values.add(value)
    return next(iter(values)) if len(values) == 1 else None


def coverage_requested(text: str, previous: tuple[str, ...] = ()) -> bool:
    text = _normalize(text)
    goal = _has(r"хват\w*|протян\w*|достаточ\w*|покро\w*|на сколько дней|лишн\w*|переплат\w*", text)
    subject = _has(r"баланс|средств|денег|деньги|абонплат|плат[уы]\s+(?:за|по)|очередн\w*\s+плат", text)
    money_context = bool(set(previous) & {"balance", "coverage"}) and not _has(
        r"\b(?:гб|гигабайт\w*|минут\w*|смс|sms)\b", text
    )
    return goal and (subject or money_context) or (
        "coverage" in previous and bool(re.fullmatch(
            r"(?:а )?(?:учт\w* (?:то что )?(?:уже )?на сч[её]те|"
            r"(?:мне )?(?:нужна |покажи\w* |назови\w* )?(?:только )?итогов(?:ая|ую) сумм[ау])[?!.]*",
            re.sub(r",\s*", " ", text),
        ))
    ) or (
        money_context and requested_horizon(text) is not None
        and bool(re.fullmatch(r"(?:а\s+)?на\s+\w+\s+(?:дня|дней|день|суток|сутки)[?!.]*", text))
    )


_REFUND = r"возврат|оспор|деньги назад|верн\w*[^.!?]{0,40}(?:деньг|платеж|снял|списа|сумм|средств|пополн)"
_REFUND_REFERENCE = r"\b(?:перв(?:ое|ую)|втор(?:ое|ую)|трет(?:ье|ью)|последн(?:ее|юю)|это|ее|его|то,? что)\b"
_PAYMENT_PROBLEM = (
    r"\b(?:пополнил|оплатил)\w*[^.!?]{0,65}\bне\s+(?:приш|зачис|поступ|дош)\w*|"
    r"\b(?:пополнил|оплатил)\w*[^.!?]{0,35}[.!]\s*(?:но\s+)?деньги\s+не\s+(?:приш|зачис|поступ|дош)\w*|"
    r"\b(?:платеж|пополн)\w*[^.!?]{0,35}\bне\s+(?:приш|зачис|поступ|дош)\w*"
)
_HUMAN = r"(?:оператор\w*|(?:жив\w*\s+)?человек\w*|сотрудник\w*\s+поддержк\w*|специалист\w*)"
_HUMAN_HELP = (
    rf"\b(?:нуж\w*|хочу|можно|дайте|позов\w*|соедин\w*|перевед\w*|переключ\w*|поговор\w*)\b[^.!?]{{0,34}}\b{_HUMAN}\b"
    r"|\bпереда\w*\s+(?:(?:мое|это)\s+)?обращени\w*\b|\bживой человек\b"
)
_OPERATOR_REQUEST = (
    rf"\b(?:позов\w*|позва\w*|вызов\w*|соедин\w*|перевед\w*|перевест\w*|переключ\w*|дайте)"
    rf"(?:[\s,]+(?:меня|пожалуйста|тогда|к|с|со|на)){{0,5}}[\s,]+{_HUMAN}\b"
    rf"|\b(?:нуж\w*|хочу|можно)\s+(?:мне\s+)?{_HUMAN}\b"
    rf"|\b(?:давайте|давай|лучше|предпочитаю|хочу|можно)\s+"
    rf"(?:(?:все\s+же|сразу|сначала|мне|поговорить|пообщаться)\s+){{0,3}}(?:с|со)\s+{_HUMAN}\b"
    rf"|\b(?:поговорить|пообщаться)\s+(?:с|со)\s+{_HUMAN}\b"
    r"|\bпереда(?:й|йте|ть)\s+(?:(?:мое|это)\s+)?обращени\w*\b"
)
_QUOTED_SPEECH = re.compile(r'«[^»]*»|“[^”]*”|„[^“]*“|"[^"]*"')
_OPERATOR_CLAUSES = re.compile(r"[.!?;\n]+|,\s*а\s+|(?:\s*,\s*|\s+)\b(?:но|однако|зато)\b\s+")
_REPORTED_SPEECH = (
    r"\b(?:говорил\w*|сказал\w*|слышал\w*|прочитал\w*|советовал\w*|посоветовал\w*|рекомендовал\w*|попросил\w*)\b"
)
_OPERATOR_DECLINE = (
    rf"\b{_HUMAN}\s+(?:(?:мне|сейчас|пока)\s+)*не\s+нуж\w*"
    rf"|\b(?:не\s+(?:(?:надо|нужно|хочу|прошу)\s+)?(?:нужен|зов\w*|позов\w*|переда\w*|перевод\w*|соедин\w*|переключ\w*|связыва\w*)|без)"
    rf"[^.!?]{{0,34}}\b{_HUMAN}\b"
    rf"|\bне\s+(?:хочу|прошу),?\s+(?:чтобы\s+)?[^.!?]{{0,25}}\b{_HUMAN}\b"
    rf"|\bне\s+(?:давайте|давай|предпочитаю)\s+(?:\w+\s+){{0,3}}(?:с|со)\s+{_HUMAN}\b"
    r"|\bне\s+переда\w*\s+(?:мое\s+)?обращен"
)
_OPERATOR_CONTACT = (
    rf"\b(?:как|где|помогите|подскажите)\s+(?:мне\s+)?(?:поговорить|связаться|соединиться|найти|дозвониться)\b"
    rf"[^.!?]{{0,34}}\b(?:{_HUMAN}|сотрудник\w*)\b"
    r"|(?:^\s*|\b(?:какой|где|дайте|нужен|подскаж\w*|скаж\w*)\s+(?:мне\s+)?)"
    r"(?:номер|контакт\w*|телефон)\s+(?:службы\s+)?(?:оператор\w*|поддержк\w*)\b"
)
_OPERATOR = (
    r"\bоператор(?:а|у|ом)?\b|" + _HUMAN_HELP + r"|(?:перенос|перенес|перенест)\w*[^.!?]{0,35}номер|"
    r"(?:не\s+(?:приш|зачис|поступ)|пропал)\w*[^.!?]{0,35}(?:платеж|пополн)|"
    r"(?:платеж|пополн)\w*[^.!?]{0,35}(?:не\s+(?:приш|зачис|поступ)|пропал)|"
    r"разблок\w*|(?:заблок|блокиров)\w*[^.!?]{0,30}(?:номер|сим|sim)|"
    r"(?:смен|поменя|перейти|измен)\w*[^.!?]{0,25}тариф"
)
_PAYMENT_CONTEXT = r"\b(?:платеж\w*|пополн\w*|сбп|перев[ео][лд]\w*|зачислен\w*)\b"
_PAYMENT_ITEM = r"\b(?:платеж\w*|пополнен\w*|поступлен\w*|зачислен\w*|перевод\w*)\b"
_PAYMENT_HISTORY = r"\b(?:истори\w*|последн\w*|недавн\w*|свеж\w*|какие|сколько)\b"
_PAYMENT_QUERY = (
    rf"\b(?:проверь\w*|покаж\w*|видно|виден|видна|есть\s+ли)\b[^.!?,;]{{0,28}}{_PAYMENT_CONTEXT}"
    rf"|{_PAYMENT_CONTEXT}[^.!?,;]{{0,32}}\b(?:видно|виден|видна|есть\s+ли)\b"
)
_PAYMENT_ARRIVAL = r"\b(?:пришел|пришла|поступил\w*|зачислил\w*|дошел|дошла)\b"
_PAYMENT_REFERENCE = r"\b(?:свеж\w*|нов\w*|сегодняшн\w*|вчерашн\w*)\b"
_RECOVERY_VERB = r"(?:заработал\w*|восстановил\w*|наладил\w*|снова\s+работа\w*)\b"
_RECOVERED = (
    r"\b(?:интернет\w*|инет\w*|связь|сеть|доступ\w*)\s+(?:(?!не\b)\w+\s+){0,3}"
    + _RECOVERY_VERB
)
_RECOVERY_CONTINUATION = (
    r"\b(?:уже|теперь|сегодня|сейчас)\s+(?:(?:уже|все|снова|нормально)\s+)*"
    rf"(?:{_RECOVERY_VERB}|(?:работа|груз|загруз|открыва|лов)\w*)\b(?!\s*,?\s*(?:не\b|нет\b))"
)
_OUTAGE_CONTINUATION = r"\b(?:сегодня|сейчас|теперь)\s+(?:уже\s+)?(?:нет\b|не\s+(?:работ|груз|открыва|лов)\w*)"
_PAST_SYMPTOM = r"\b(?:вчера|раньше|прежде)\b"
_OTHER_OWNER = r"\bу\s+(?:коллег\w*|друг(?:а|их|ой|ого)|подруг\w*|сосед\w*|мам\w*|пап\w*|жен\w*|муж\w*)\b"
_TRAFFIC = r"(?:гиг\w*|гб|трафик\w*|пакет\w*(?:\s+интернет\w*)?)"
TRAFFIC_EXHAUSTED = (
    rf"(?:если|только\s+когда|при\s+условии,?\s+что)\s+(?:там\s+)?"
    rf"(?:(?:ноль|0)\s+{_TRAFFIC}|{_TRAFFIC}\s+(?:(?:за)?кончи\w*|исчерпа\w*|ноль|0))\b"
    rf"|только\s+при\s+нулевом\s+остатке(?:\s+{_TRAFFIC})?\b"
)
_TRAFFIC_OFFER = r"\b(?:предлож|посовет|порекоменд)\w*[^.!?,;]{0,30}\b(?:тр[её]шк\w*|3\s*гб|три\s+гига\w*)\b"
_DIAGNOSTIC_RETRY = r"\b(?:я\s+)?(?:это\s+)?уже\s+(?:это\s+)?(?:делал\w*|провер\w*|попроб\w*|настро\w*)\b"
_OWN_OUTAGE_CONTRAST = (
    r"\b(?:интернет\w*|инет\w*|связь|сеть|мобильн\w*\s+данн\w*)\s+"
    r"(?:\w+\s+){0,3}(?:работа\w*|есть|ловит)\s*,?\s*(?:а|но)\s+"
    r"(?:у\s+меня|на\s+моем\s+номер\w*)\s+(?:\w+\s+){0,3}(?:нет\b|не\b)"
)
_DIAGNOSE = (
    r"\b(?:нет\s+(?:связи|сети|сигнала|интернет\w*)|не\s+лов\w*|звонки\s+не)\b|"
    r"\bмобила\s+(?:перестала|не)\s+(?:за)?груз\w*|"
    r"\b(?:интернет\w*|инет\w*|сет[ьи]|мобильн\w*\s+данн\w*|передач\w*\s+данн\w*)[^.!?]{0,40}"
    r"(?:\bне\s+(?:за)?гру[зж]|\bне\s+(?:открыва|работ|заработ|лов|доступ|включ|подключ)|недоступ|"
    r"пропал|исчез|отвалил|переста|умер|\bлег\b|тормоз|медлен|плох\w*)|"
    r"\b(?:нет\s+доступа|не\s+(?:за)?гру[зж]|не\s+(?:открыва|работ|подключ|лов|доступ)|недоступ|переста|"
    r"пропа[лд]|исчез|тормоз|медлен|плох)\w*[^.!?]{0,40}"
    r"(?:интернет|инет|сет[ьи]|мобильн\w*\s+данн\w*|передач\w*\s+данн\w*)|"
    r"(?:сайт|страниц)\w*[^.!?]{0,25}(?:не\s+(?:за)?гру[зж]|не\s+открыва|переста\w*\s+(?:за)?гру[зж]|"
    r"переста\w*\s+открыва)|(?:не\s+(?:за)?гру[зж]|не\s+открыва)\w*[^.!?]{0,25}(?:сайт|страниц)|"
    r"скорост\w*[^.!?]{0,16}(?:упала|низк)|(?:низк\w*|упала)\s+скорост|еле\s+груз|"
    r"\b(?:нет|пропал\w*|исчез\w*)\s+доступ\w*\s+(?:в\s+сеть|к\s+интернет)"
)
_INTERNET_UNITS = r"(?:интернет\w*|инет\w*|гб|гигабайт\w*|гиг(?:ов|а|и)?|трафик\w*|мобильн\w*\s+данн\w*)"
_MINUTE_UNITS = r"(?:минут\w*|(?:на\s+)?звонк\w*|проговор\w*|разговар\w*)"
_SMS_UNITS = r"(?:смс|sms)"
_UNITS = rf"(?:{_INTERNET_UNITS}|{_MINUTE_UNITS}|{_SMS_UNITS})"
_PACKS = (
    r"\bостатк\w*|\bостаток(?!\s+(?:денег|на\s+сч))|\bисчерпан\w*|"
    r"(?:пакет|гигабайт|трафик)\w*[^.!?]{0,16}(?:законч|кончил|остал)|"
    r"\bсколько[^.!?]{0,30}\b(?:гб|гигабайт\w*|минут\w*|смс|sms|трафик\w*)\b"
    rf"|\bсколько\s+(?:(?:у меня|сейчас|еще|осталось)\s+)*{_INTERNET_UNITS}\b"
    rf"|\bостал\w*[^.!?]{{0,24}}\b{_UNITS}\b"
)
_FEE_DATE = (
    r"(?:когда|дат\w*|через сколько дней)[^.!?]{0,36}(?:спиш|абонплат|списан|сним\w*\s+плат|"
    r"обнов\w*\s+(?:тариф|пакет))|"
    r"следующ\w*\s+(?:списани|абонплат)|"
    r"(?:когда|на какой день)[^.!?]{0,25}(?:тариф|пакет)\w*[^.!?]{0,15}обнов"
)
_CHARGE_SHORTHAND = (
    r"\b(?:почему|за\s+что)\b[^.!?]{0,32}\b(?:дважды|два\s+раза)\s+по\s+(\d{1,8})(?:[,.](\d{1,2}))?\b"
)
_CHARGES = r"\bсписа(?:л|ни)\w*|(?:сняли|снима\w*)\s+(?:\d|деньг)|(?:сколько|за\s+что|почему|вчера|что)\b[^.!?]{0,36}\b(?:сняли|снимали)\b|детализац|" + _CHARGE_SHORTHAND
_BALANCE = r"\bбал{1,2}анс\w*|сколько\s+(?:денег|бабок)|остаток\s+(?:денег|на\s+сч)|денег\s+на\s+сч"
_BALANCE_REQUEST = (
    r"\b(?:покаж\w*|проверь\w*|скажи\w*|какой|каков|сколько|есть\s+ли)\b[^.!?,;]{0,35}"
    r"\b(?:бал{1,2}анс\w*|денег|деньги|бабок|на\s+сч[её]т\w*)\b"
)
_BALANCE_BACKGROUND = (
    r"(?:деньг\w*|бабк\w*|средств\w*)\s+(?:на\s+\w+\s+)?(?:вроде\s+)?(?:есть|на месте)"
    r"|баланс\w*\s+(?:вроде\s+)?положительн\w*|на\s+балансе\s+(?:деньг\w*|средств\w*)\s+есть"
)
_KB = r"роуминг|за\s+границ|режим\w*\s+модем|модем|\bapn\b|точк\w*\s+доступ|бел\w*\s+списк|\bразда\w*\s+(?:мобильн\w*\s+)?интернет"
_MOTIV = r"\bмотив\w*\b|\bсим-карт\w*|тариф|абонент|абонплат|платеж|связь|интернет|\bуслуг\w*"
_OFF_TOPIC = (
    r"погод\w*|фильм\w*|сериал\w*|рецепт\w*|\bстих(?:и|отворен\w*)?\b|"
    r"футбол\w*|анекдот\w*|столиц\w*|домашнее задание|как приготовить|курс\s+(?:доллара|евро)|"
    r"\b(?:weather|movie|recipe)\b"
)
_ACTIVATE = r"\b(?:подключ|докуп|добав|активир|включ|перезагру|накин|докин|вруб)\w*"
_DEACTIVATE = r"\b(?:отключ|деактивир|выключ|выруб|отмен[ия])\w*|\b(?:убер|сними|снимите)\w*"
_READ_INSTEAD = r"\b(?:передумал\w*|погоди\w*|стоп|пока не буду|сам решу)\b"
_CHANGE_SERVICE = (
    r"услуг|подписк|пакет|\d+\s*(?:гб|gb)|\bгиг\w*|мобильн\w*\s+интернет|"
    r"доступн\w*\s+интернет|роуминг|перезагру"
)
_NEGATION = r"(?:не(?:\s+(?:нужно|надо|хочу|удается|получается))?|нельзя|невозможно)(?:\s+(?:пока|ничего))?\s*$"
_SERVICE_HOLD = r"\b(?:подписк\w*|услуг\w*|пакет\w*)\s+(?:пока\s+)?не\s+(?:трогай\w*|меняй\w*)"
_SERVICE_DECLINE_CLAUSE = (
    r"(?:только\s+)?(?:(?:ничего|пакет\w*|услуг\w*|подписк\w*)\s+)?"
    r"(?:пока\s+)?не\s+(?:подключ|отключ|активир|меняй|трогай)\w*"
    r"(?:\s+(?:пакет\w*|услуг\w*|подписк\w*))?"
)
_SEGMENTS = re.compile(
    r"[;!?\n]+|(?<!\d)\.|\.(?!\d)|,\s*(?=(?:и\s+)?(?:а\s+)?(?:какой|какая|какие|за\s+что|почему|как|сколько|когда|"
    r"проверь|покаж|подключ|отключ|активир|деактивир))|"
    r"(?<=списание)\s+и\s+(?=за\s+что)|"
    r"\s+(?:и|а\s+еще|еще)\s+(?=(?:какой|какая|какие|почему|как|сколько|когда|"
    r"проверь|покаж|подключ|отключ|активир|деактивир))",
    re.I,
)

_DIRECT_PREFIX = re.compile(
    r"^(?:(?:привет|здравствуйте|добрый (?:день|вечер)|доброе утро)[,!]?\s+)?"
    r"(?:(?:и\s+)?заодно\s+)?"
    r"(?:(?:подскажи(?:те)?|скажи(?:те)?|покажи(?:те)?|проверь(?:те)?)[,.]?\s+)?"
    r"(?:только\s+)?"
    r"(?:пожалуйста[,]?\s+)?"
)
_BALANCE_WORD = r"бал{1,2}анс"
_DIRECT_PATTERNS = {
    "operator": rf"(?:{_HUMAN_HELP}|{_HUMAN})",
    "balance": (
        rf"(?:(?:какой|каков) )?(?:(?:у меня|мой|текущий|сейчас) )*{_BALANCE_WORD}"
        r"(?: (?:у меня|сейчас|на (?:счет[уе]|телефоне|номере)))?"
        rf"|сколько (?:(?:у меня|сейчас) )*(?:(?:денег|бабок)(?: (?:у меня|осталось))?(?: на (?:{_BALANCE_WORD}е|счет[уе]|телефоне))?"
        rf"|на (?:{_BALANCE_WORD}е|счет[уе]|телефоне))"
        r"|остаток (?:денег|на счете)"
    ),
    "tariff": r"(?:(?:какой|как называется) )?(?:(?:мой|у меня|текущий) )*тариф(?: у меня)?",
    "packs": (
        rf"сколько (?:(?:у меня|сейчас|еще|осталось) )*{_UNITS}(?: и {_UNITS})?(?: у меня)?(?: осталось)?"
        rf"|остал(?:ось|ись) ли (?:у меня )?{_UNITS}"
        rf"|остат(?:ок|ки)(?: {_UNITS}| пакетов?| по пакету)?"
    ),
    "next_charge": (
        r"(?:дата|когда) (?:следующее |следующего )?списани[ея](?: (?:по тарифу|абонплаты))?"
        r"|когда (?:спиш(?:ут|ется)|снимут) (?:абонплату|плату(?: по тарифу)?|деньги по тарифу)"
        r"|следующее списание(?: по тарифу)?"
    ),
    "diagnose": (
        r"(?:(?:почему|у меня) )?(?:(?:не работает|пропал|тормозит) (?:мобильный )?(?:интернет|инет)"
        r"|(?:мобильный )?(?:интернет|инет) (?:не работает|пропал|тормозит)|нет (?:связи|интернета|инета))"
    ),
}


def direct_profile_route(message: str) -> Route | None:
    """Однозначные запросы чтения и явная просьба соединить с человеком."""
    text = " ".join(_normalize(message).split())
    local_intent = retrieve_intent(message)
    if local_intent:
        return Route((local_intent,), False, "", "rules", (), 0)
    if re.fullmatch(r"проверь(?:те)? (?:мой )?(?:мобильный интернет|связь)[.!?]*", text):
        return Route(("diagnose",), False, "", "rules", (), 0)
    text = _DIRECT_PREFIX.sub("", text, count=1).strip(" .?!")
    text = re.sub(r",? пожалуйста[.?!]*$", "", text)
    if not text:
        return None
    # Shared interrogatives apply to every coordinated object.
    remaining = re.fullmatch(
        r"(?:сколько\s+|какие\s+(?:у меня\s+)?(?:еще\s+)?остатки\s+)(.+?)"
        r"\s*(?:осталось|остались|есть|доступно)?", text
    )
    if remaining:
        objects = re.sub(r"\b(?:у меня|мне|еще|сейчас|теперь|по|осталось|остались|есть|доступно)\b", "", remaining[1])
        parts = re.split(r"\s+и\s+|\s*,\s*", " ".join(objects.split()))
        labels = []
        for part in parts:
            if re.fullmatch(r"денег|деньгам|средств|рублей|денежных средств", part.strip()):
                labels.append("balance")
            elif re.fullmatch(_UNITS, part.strip()):
                labels.append("packs")
            else:
                break
        else:
            if labels:
                return Route(tuple(dict.fromkeys(labels)), False, "", "rules", (), 0)

    def match(query):
        query = _DIRECT_PREFIX.sub("", query.strip(" ,.!?"), count=1)
        return next((intent for intent, pattern in _DIRECT_PATTERNS.items()
                     if re.fullmatch(pattern, query)), None)

    single = match(text)
    if single and (single != "operator" or operator_handoff_preference(message) is True):
        return Route((single,), False, "", "rules", (), 0)
    parts = [part for part in re.split(r"\s+и\s+|[;?!,]+\s*|\.\s+", text)
             if not re.fullmatch(_SERVICE_DECLINE_CLAUSE, part)]
    if not parts:
        return None
    intents = tuple(match(part) for part in parts)
    if all(intents) and ("operator" not in intents or operator_handoff_preference(message) is True):
        return Route(tuple(dict.fromkeys(intents)), False, "", "rules", (), 0)
    return None


def roaming_followup_question(message: str) -> bool:
    return bool(re.fullmatch(
        r"а в [а-я-]+(?: [а-я-]+){0,2}\s*[?!.]*"
        r"(?:\s*и сколько (?:с меня )?(?:возьмут там|там возьмут|возьмут|стоит)"
        r" (?:за )?(?:гиг\w*|гб|интернет|трафик)\s*[?!.]*)?",
        " ".join(_normalize(message).split()),
    ))


def direct_roaming_followup(message: str, previous_topic: str) -> Route | None:
    destination_question = roaming_followup_question(message)
    cost_followup = re.fullmatch(
        r"(?:а )?(?:интернет|входящие(?: звонки)?(?: платные)?|"
        r"(?:точные )?(?:цены|тарифы) (?:есть|известны)|сколько это стоит)[?!.]*",
        " ".join(_normalize(message).split()),
    )
    if previous_topic == "роуминг" and (destination_question or cost_followup):
        return Route(("kb",), False, "", "rules", (), 0, kb_query="роуминг")
    if destination_question:
        return Route(("clarify",), False, "", "rules", (), 0)
    return None


def _service_actions(segment: str, *, require_target: bool = True) -> list[str]:
    actions = []
    for intent, pattern in (("activate", _ACTIVATE), ("deactivate", _DEACTIVATE)):
        for match in re.finditer(pattern, segment):
            before, after = segment[:match.start()], segment[match.end():]
            past_or_noun = match.group().endswith(("л", "ла", "ли", "ло", "чение", "чения", "ция", "ции"))
            existing_state = bool(re.fullmatch(r"подключен(?:а|о|ы|н\w*)?", match.group()))
            speaker_action = _has(r"\b(?:сам|сама|самостоятельно)\s+$", before)
            declined = _has(_NEGATION, before) or _has(r"\bне\s+(?:прошу|хочу)\s+(?:вас\s+)?(?:ничего\s+)?$", before)
            if past_or_noun or existing_state or speaker_action or declined:
                continue
            if match.group().startswith("отмен") and re.match(
                r"\s+(?:\w+\s+){0,2}(?:списани\w*|операци\w*|платеж\w*)\b", after
            ):
                continue
            if not require_target or _has(_CHANGE_SERVICE, segment) or re.fullmatch(pattern, segment):
                actions.append(intent)
                break
    return actions


def service_changes_declined(text: str) -> bool:
    text = _normalize(text)
    if _has(r"\b(?:ничего\s+(?:пока\s+)?не\s+меня\w*|менять\s+ничего\s+не\s+(?:надо|нужно))\b", text):
        return True
    if _has(rf"\b(?:{_ACTIVATE}|{_DEACTIVATE})\b\s+(?:пока\s+)?(?:ничего\s+)?не\s+(?:надо|нужно|прошу|хочу)\b", text):
        return True
    if _has(_READ_INSTEAD, text) and _has(r"\b(?:цен\w*|стоимост\w*|стои\w*|обойд\w*|только)\b", text):
        return True
    if _has(_SERVICE_HOLD, text):
        return True
    return any(_has(_NEGATION, text[:match.start()]) for pattern in (_ACTIVATE, _DEACTIVATE)
               for match in re.finditer(pattern, text))


def _service_clauses(message: str) -> list:
    return [segment for part in _SEGMENTS.split(message) if (segment := part.strip())]


def operator_handoff_preference(message: str) -> bool | None:
    """Return whether the current speaker requests or rules out a transfer."""
    text = _normalize(message)
    unquoted = _QUOTED_SPEECH.sub(" ", text)
    quoted_request = any(_has(_HUMAN, quote) or _has(_HUMAN_HELP, quote) for quote in _QUOTED_SPEECH.findall(text))
    preference = False if quoted_request else None
    conditional = False
    for clause in _OPERATOR_CLAUSES.split(unquoted):
        if not clause.strip():
            continue
        conditional = _has(r"\b(?:если|в случае|при условии)\b", clause) or (
            conditional and _has(r"^\s*то\b", clause)
        )
        if _has(_OPERATOR_DECLINE, clause):
            preference = False
        elif _has(_OPERATOR_REQUEST, clause) or re.fullmatch(rf"\s*{_HUMAN}(?:,?\s+пожалуйста)?\s*", clause):
            preference = not (conditional or _has(_REPORTED_SPEECH, clause) or _has(_OPERATOR_CONTACT, clause))
        elif _has(_OPERATOR_CONTACT, clause) or (
            _has(_HUMAN, clause) and (conditional or _has(_REPORTED_SPEECH, clause))
        ):
            preference = False
    return preference


def self_service_deactivation_requested(message: str) -> bool:
    text = _QUOTED_SPEECH.sub(" ", _normalize(message))
    for clause in _OPERATOR_CLAUSES.split(text):
        if not _has(r"\b(?:подписк\w*|услуг\w*|сервис\w*)\b", clause):
            continue
        if not _has(_DEACTIVATE, clause) and not _has(r"\b(?:убрать|снять)\b", clause):
            continue
        if _has(r"\b(?:как|где|сам|сама|самому|самой|самостоятельно)\b", clause) and not _has(_REPORTED_SPEECH, clause):
            return True
    return False


def operator_contacts_requested(message: str) -> bool:
    text = _QUOTED_SPEECH.sub(" ", _normalize(message))
    return any(_has(_OPERATOR_CONTACT, clause) and not _has(_REPORTED_SPEECH, clause)
               for clause in _OPERATOR_CLAUSES.split(text))


def _diagnostic_status(text: str) -> bool | None:
    current = None
    own_context = False
    for clause in re.split(r"[,;.!?]\s*|\s+(?:а|но)\s+(?=(?:у|сейчас|сегодня|теперь)\b)", text):
        outage = re.search(_DIAGNOSE, clause)
        recovery = re.search(_RECOVERED, clause)
        if _has(_OTHER_OWNER, clause) and not _has(r"\bу меня\b", clause):
            if outage and current is None:
                current = False
            continue
        if _has(r"^(?:(?:а|но)\s+)?(?:у меня|на моем номер\w*)\b", clause) and _has(_OWN_OUTAGE_CONTRAST, text):
            current = True
        if recovery and (not outage or recovery.start() > outage.start()):
            current = False
        elif own_context and _has(_OUTAGE_CONTINUATION, clause):
            current = True
        elif _has(_RECOVERY_CONTINUATION, clause) and (own_context or not outage):
            current = False
        elif outage:
            current = not _has(_PAST_SYMPTOM, clause)
        own_context |= bool(outage) or (
            _has(_PAST_SYMPTOM, clause) and _has(r"\b(?:работа|пропа[лд])\w*", clause)
        )
    return current


def diagnosis_requested(text: str) -> bool:
    return _diagnostic_status(text) is True


def traffic_balance_requested(text: str) -> bool:
    return requested_pack_units(text) == ("ГБ",)


def requested_pack_units(text: str, parameters: dict[str, str] | None = None) -> tuple[str, ...]:
    patterns = {"data": ("ГБ", _INTERNET_UNITS), "minutes": ("Мин", _MINUTE_UNITS), "sms": ("SMS", _SMS_UNITS)}
    if parameters and any(key in parameters for key in patterns):
        return tuple(unit for key, (unit, _) in patterns.items() if key in parameters)
    text = _normalize(text)
    return tuple(unit for unit, pattern in patterns.values() if _has(rf"\b{pattern}\b", text))


def diagnostic_retry(text: str) -> bool:
    return _has(_DIAGNOSTIC_RETRY, _normalize(text)) or _has(
        r"^(?:все\s+)?(?:не\s+помог|по-прежнему\s+не)", _normalize(text)
    )


def requested_traffic_offer(text: str) -> bool:
    text = _normalize(text)
    return _has(TRAFFIC_EXHAUSTED, text) and _has(_TRAFFIC_OFFER, text)


def direct_traffic_offer(text: str) -> bool:
    return bool(re.fullmatch(
        rf"(?:{TRAFFIC_EXHAUSTED})\s*[,—–-]?\s*{_TRAFFIC_OFFER}"
        r"(?:\s*[,;]?\s*(?:но\s+)?(?:только\s+)?(?:(?:ничего\s+)?не\s+(?:подключ|активир)\w*))?[.!?]*",
        _normalize(text),
    ))


def catalog_scope_requested(text: str) -> str | None:
    target = r"\b(?:услуг\w*|пакет\w*|вариант\w*|дополнительн\w*\s+(?:гигабайт\w*|интернет\w*))\b"
    availability = r"\b(?:доступ\w*|выбрат\w*|докуп\w*|можно\s+взят\w*)\b"
    for clause in _service_clauses(_normalize(text)):
        if not (_has(target, clause) and _has(r"\b(?:какие|какой|что|покаж\w*|подскажи\w*|предлож\w*)\b", clause)):
            continue
        state = r"(?:подключен(?:а|о|ы|н\w*)?|активн\w*)"
        if _has(rf"\bне\s+{state}\b", clause):
            return "catalog"
        if _has(rf"\b{state}\b", clause):
            return "active"
        if _has(availability, clause):
            return "data_packs" if _has(r"\b(?:пакет|гигабайт|трафик)\w*\b", clause) else "catalog"
    return None


def catalog_options_requested(text: str) -> bool:
    return catalog_scope_requested(text) is not None


def refund_reference(text: str) -> bool:
    return _has(_REFUND_REFERENCE, _normalize(text))


def direct_refund_reference(text: str) -> bool:
    reference = r"(?:перв(?:ое|ую)|втор(?:ое|ую)|трет(?:ье|ью)|последн(?:ее|юю)|это|ее|его)"
    target = rf"{reference}(?:\s+(?:списани\w*|операци\w*))?"
    return bool(re.fullmatch(rf"(?:верн(?:и|ите)\s+{target}|{target}\s+верн(?:и|ите))[.!?]*", _normalize(text)))


def payment_problem(text: str) -> bool:
    return _has(_PAYMENT_PROBLEM, _normalize(text))


def payment_read_declined(text: str) -> bool:
    read = r"(?:провер[яи]ть|смотреть|посмотреть|выводить|показывать)"
    refusal = r"не\s+(?:хочу|надо|нужно|требуется)"
    declined = (rf"\b(?:{refusal}(?:\s+\w+){{0,3}}\s+{read}|{read}\s+{refusal}|"
                r"не\s+(?:проверяйте|показывайте))\b")
    clauses = [clause for clause in _service_clauses(_normalize(text))
               if _has(_PAYMENT_ITEM, clause)
               and any(_has(pattern, clause) for pattern in (_PAYMENT_HISTORY, _PAYMENT_QUERY, declined))]
    return bool(clauses) and all(_has(declined, clause) for clause in clauses)


def payment_history_query(text: str) -> str:
    clauses = _service_clauses(text)
    candidates = [clause for clause in clauses if _has(_PAYMENT_ITEM, _normalize(clause))]
    if candidates and any(billing_read_requested(clause) or direct_profile_route(clause)
                          for clause in clauses if clause not in candidates):
        return "\n".join(candidates)
    return text


def explicit_payment_history(text: str) -> bool:
    return any(
        _has(_PAYMENT_ITEM, clause)
        and _has(r"\b(?:какие|покаж\w*\s+историю|последн\w*\s+пополнен\w*)\b", clause)
        for clause in _service_clauses(_normalize(text))
    )


def payment_verification_requested(text: str) -> bool:
    """A specific transfer to check, independent of filters on an incoming history list."""
    text = _normalize(text)
    if explicit_payment_history(text):
        return False
    transfer = r"\b(?:перев[ео]л|пополнил|оплатил|отправил|закинул)\w*\b"
    singular = r"\b(?:платеж|перевод|пополнение|он|оно|деньги)(?=\s|[.!?]|$)"
    for clause in _service_clauses(text):
        if _has(_PAYMENT_ARRIVAL, clause) and (_has(singular, clause) or _has(_PAYMENT_REFERENCE, clause)):
            return True
    return _has(transfer, text) and any(
        _has(_PAYMENT_QUERY, clause) and (
            not _has(_PAYMENT_HISTORY, clause) or _has(r"\b(?:запись|запис[ьи]|этот|этого)\b", clause)
        )
        for clause in _service_clauses(text)
    )


def payment_lookup(text: str) -> bool:
    text = _normalize(text)
    if incoming_history_only(text):
        return True
    if payment_problem(text):
        return False
    if any(_has(_PAYMENT_ITEM, clause) and _has(_PAYMENT_HISTORY, clause) for clause in _service_clauses(text)):
        return True
    if not _has(_PAYMENT_CONTEXT, text):
        return False
    return _has(_PAYMENT_QUERY, text) or _has(
        r"\bвходящ\w+\s+\d+\s*(?:₽|руб)|\bпришло на номер\b", text
    ) or any(
        _has(_PAYMENT_ARRIVAL, clause) and (_has(_PAYMENT_REFERENCE, clause) or _has(_PAYMENT_CONTEXT, clause))
        for clause in _service_clauses(text)
    )


def incoming_history_only(text: str) -> bool:
    text = _normalize(text)
    incoming = r"\b(?:поступлен\w*|пополнен\w*|зачислен\w*|входящ\w+\s+(?:операц|платеж)\w*|пришл[ои]\s+на\s+(?:номер|счет|баланс)\w*)\b"
    return bool(_has(incoming, text) and _has(r"\b(?:без\s+списан\w*|только\b)", text))


def _yesterday(text: str) -> bool:
    return _has(r"\bвчера\b", re.sub(r"\bне\s+вчера\b", "", text))


def _explicit_service_queries(message: str):
    """Сохраняет явные просьбы, когда модель путает действие с проверкой остатка."""
    for segment in _service_clauses(message):
        yield from ((action, segment) for action in _service_actions(_normalize(segment)))


def handoff_grounded(text: str, previous: tuple[str, ...], intent: str) -> bool:
    if intent == "refund":
        decision = refund_requested(text, previous)
        if decision is not None:
            record("handoff_grounding", intent=intent, allowed=decision, rule="refund_request")
            return decision
    normalized = _normalize(text)
    if intent == "operator":
        preference = operator_handoff_preference(text)
        if preference is not None:
            record("handoff_grounding", intent=intent, allowed=preference,
                   rule="explicit_operator_request" if preference else "operator_request_not_authorized")
            return preference
    if intent == "operator" and _has(
        r"\b(?:нуж\w*|получ\w*|выда\w*|замен\w*|восстанов\w*)\b[^.!?]{0,30}"
        r"\b(?:нов\w*\s+сим[ -]?карт\w*|замен\w*\s+сим[ -]?карт\w*|дубликат\w*\s+сим[ -]?карт\w*)\b",
        normalized,
    ):
        record("handoff_grounding", intent=intent, allowed=True, rule="sim_replacement")
        return True
    if intent != "operator" and any(
        intent in _known_intents(_normalize(segment), previous) for segment in _service_clauses(text)
    ):
        record("handoff_grounding", intent=intent, allowed=True, rule="known_clause_intent")
        return True
    if intent == "operator":
        if payment_problem(normalized):
            record("handoff_grounding", intent=intent, allowed=True, rule="payment_problem")
            return True
        if _follow_up(normalized, previous)[0] == "operator":
            record("handoff_grounding", intent=intent, allowed=True, rule="operator_followup")
            return True
    record("handoff_grounding", intent=intent, allowed=False, rule="no_match")
    return False


def _topup_command(text):
    return re.fullmatch(
        r"(?:(?:я\s+)?(?:хочу|мне\s+нужно|можно)\s+)?(?:пополн(?:и(?:те)?|ить)\s*"
        r"(?:(?:мне|мой)\s+)?(?:баланс|сч[её]т)?|(?:закинь|положи)\w*\s+(?:деньги\s+)?на\s+сч[её]т)"
        r"(?:\s*[,—]?\s*(?:на\s+)?(?P<amount>\d{1,8}(?:[.,]\d{1,2})?)\s*(?:₽|руб\w*\.?)?)?"
        r"(?:\s*[,—-]?\s*(?:я хз|не знаю сколько|сумму еще не выбрал[аи]?))?[.!?]*",
        _normalize(text).strip(),
    )


def topup_requested(text):
    return _topup_command(text) is not None


def explicit_topup_amount(text):
    """Recognize only a standalone command with a literal amount."""
    match = _topup_command(text)
    return match["amount"] if match else None


def _known_intents(segment: str, previous: tuple[str, ...]) -> list[str]:
    labels = []
    proposed_refund = refund_requested(segment, previous)
    refund = proposed_refund if proposed_refund is not None else (
        _has(_REFUND, segment) and not re.search(r'[«»“”"]', segment)
    )
    fee_date = _has(_FEE_DATE, segment)
    action_labels = _service_actions(segment)
    operator = _has(_OPERATOR, segment) or payment_problem(segment)
    if refund:
        labels.append("refund")
    elif fee_date:
        labels.append("next_charge")
    elif _has(_CHARGES, segment) or billing_read_requested(segment):
        labels.append("charges")
    if diagnosis_requested(segment):
        labels.append("diagnose")
    if _has(_PACKS, segment) and not action_labels:
        labels.append("packs")
    if _has(_BALANCE, segment) and ("сколько денег" not in segment or not {"charges", "refund"} & set(labels)):
        labels.append("balance")
    if _has(r"тариф|тарифн\w*\s+план", segment) and not (fee_date or action_labels or operator):
        labels.append("tariff")
    if _has(_KB, segment) and not action_labels:
        labels.append("kb")
    if operator and not refund:
        labels.append("operator")
    if _has(_OFF_TOPIC, segment):
        labels.append("off_topic")
    if _has(r"\b(?:офис\w*|салон\w*)\b", segment) and _has(
        r"ближайш\w*|поблизости|рядом|ближе|\bко мне\b|где\s+(?:находит\w*|есть|можно)|адрес", segment
    ):
        labels.append("nearest_office")
    labels.extend(action_labels)
    return labels


def recover_read_tasks(text, intents, parameters):
    """Keep independently grounded reads when the classification is incomplete."""
    normalized = _normalize(text)
    tasks = set()
    if "packs" in parameters or _has(
        rf"\b(?:сколько|оста(?:л|вш)\w*|остат\w*|есть\s+ли)\b[^.!?]{{0,62}}\b{_UNITS}\b"
        rf"|\b{_UNITS}\b[^.!?]{{0,30}}\bостал\w*\b", normalized
    ):
        if not _has(r"\b(?:как|почему)\b[^.!?]{0,20}\b(?:не получается|не пускает)", normalized):
            tasks.add("packs")
    if _has(r"\b(?:долг|в минус|минус\w*)\b", normalized) and _has(
        r"\b(?:сколько|на сколько)\b[^.!?]{0,45}\b(?:не хватает|минус|долг\w*)\b|\bдо нуля\b",
        normalized,
    ) and not _has(r"\bабонплат|\bочередн\w*\s+плат", normalized):
        tasks.add("debt")
    if "connection_blockers" in intents and not _has(
        r"\b(?:если|после\s+того|после\s+оплат\w*|остан\w*|еще что|другое ограничение)\b", normalized
    ):
        tasks.add("diagnose")
    return tasks


def ambiguous_fault(text, previous=()):
    normalized = _normalize(text)
    if "diagnose" in previous or diagnosis_requested(normalized) or (
        "packs" in previous and re.fullmatch(r"(?:у меня\s+)?ничего\s+не\s+работает[?!.]*", normalized)
    ):
        return False
    vague = (r"\b(?:не\s+(?:работа\w*|фурыч\w*|идет)|что-то\s+сломал\w*|вот так"
             r"|что\s+(?:мне\s+)?делать|как\s+быть"
             r"|если\s+(?:дело|причина|проблема)\s+в\s+[\w-]+\s+услуг\w*)\b")
    topic = (rf"\b(?:{_INTERNET_UNITS}|вай[ -]?фай|wi[ -]?fi|сет[ьи]|связь|звонк\w*|смс|sms"
             r"|сайт\w*|страниц\w*|браузер\w*|приложен\w*|мессенджер\w*|сим-карт\w*|номер\w*"
             r"|тариф\w*|платеж\w*|списан\w*|пополнен\w*)\b")
    return bool(_has(vague, normalized) and not _has(topic, normalized))


def conditional_network_check(text):
    normalized = _normalize(text)
    if not _has(r"\b(?:каку\w*|что)\b[^.!?]{0,24}\bнастрой\w*\b|\bкак\s+настро\w*\b", normalized):
        return False
    if not _has(r"\b(?:мобильн\w*\s+сет\w*|мобильн\w*\s+данн\w*|apn|интернет\w*)\b", normalized):
        return False
    return _has(
        r"\bесли\b[^,.!?]{0,55}\b(?:тариф\w*|профил\w*|счет\w*|номер\w*)\b[^,.!?]{0,32}"
        r"\b(?:в порядке|все хорош\w*|все нормально|нет ограничен\w*|работает нормально)\b",
        normalized,
    )


def service_cause_check(text):
    normalized = _normalize(text)
    cause = r"\b(?:дело|причина|проблема)\b[^.!?]{0,30}\b(?:услуг\w*|опци\w*)\b"
    inquiry = r"\b(?:проверь\w*|скажи\w*|назови\w*|покажи\w*)\b[^.!?]{0,30}\b(?:названи\w*|какая|какую|ее|его)\b"
    return _has(cause, normalized) and _has(inquiry, normalized)


def asks_for_connection_cause(text):
    normalized = _normalize(text)
    return _has(
        r"\b(?:что|какое\s+ограничен\w*|какая\s+услуг\w*)\b[^,.!?]{0,40}"
        r"\b(?:меша\w*|блокиру\w*|ограничива\w*)\b[^,.!?]{0,40}"
        r"\b(?:мобильн\w*\s+(?:связ\w*|сет\w*|интернет\w*|данн\w*)|интернет\w*)\b",
        normalized,
    )


def schedule_followup(text: str, previous: tuple[str, ...]) -> str | None:
    if _has(r"^(?:а\s+)?(?:когда\s+(?:будет\s+)?следующ\w*|следующ\w*\s+когда)(?:\s+тогда)?[?!.]*$", text):
        return "next_charge" if {"tariff", "next_charge"} & set(previous) and "charges" not in previous else "clarify"
    return None


def _follow_up(text: str, previous: tuple[str, ...]) -> tuple[str, str]:
    if re.fullmatch(r"(?:а\s+)?сколько\s+(?:еще\s+)?осталось[?!.]*", text):
        referents = set(previous) & {"balance", "packs"}
        return (next(iter(referents)), "") if len(referents) == 1 else ("clarify", "")
    if re.fullmatch(r"(?:у меня\s+)?ничего\s+не\s+работает[?!.]*", text):
        return ("diagnose", "") if set(previous) & {"diagnose", "packs"} else ("clarify", "")
    if intent := schedule_followup(text, previous):
        return intent, ""
    if "charges" in previous and re.fullmatch(
        r"(?:ок(?:ей)?[,.]?\s+)?(?:а\s+)?(?:за\s+)?(?:вчера|сегодня)(?:\s+что там)?[?!.]*", text
    ):
        return "charges", ""
    if "kb" in previous and _has(r"^(?:а\s+)?в\s+[а-я][а-я\s-]*[?.!]*$", text):
        return "kb", "роуминг"
    if "diagnose" in previous and diagnostic_retry(text):
        return "operator", ""
    return "clarify", ""


def _charge_parameters(message: str, previous: tuple[str, ...]) -> tuple[date | None, int | None]:
    dates = set()
    amounts = set()
    for segment in filter(None, (part.strip() for part in _SEGMENTS.split(message))):
        text = _normalize(segment)
        if not {"charges", "refund"} & set(_known_intents(text, previous)):
            if _follow_up(text, previous)[0] != "charges":
                continue
        for value in re.findall(r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})(?!\d)", text, re.ASCII):
            try:
                dates.add(datetime.strptime(value, "%d.%m.%Y").date() if "." in value else date.fromisoformat(value))
            except ValueError:
                continue
        for whole, fraction in re.findall(
            r"(?<![\d.,])(\d{1,8})(?:[,.](\d{1,2}))?\s*(?:₽|руб\w*\b)", text,
        ):
            amounts.add(int(whole) * 100 + int(fraction.ljust(2, "0")))
        if match := re.search(_CHARGE_SHORTHAND, text):
            amounts.add(int(match[1]) * 100 + int((match[2] or "").ljust(2, "0")))
        for whole, fraction in re.findall(
            r"(?:сняли|списали)\s+(\d{1,8})[,.](\d{1,2})(?!\d)", text,
        ):
            amounts.add(int(whole) * 100 + int(fraction.ljust(2, "0")))
    return (
        next(iter(dates)) if len(dates) == 1 else None,
        next(iter(amounts)) if len(amounts) == 1 else None,
    )


def _classify(message: str, previous: tuple[str, ...], *, broad: bool) -> dict:
    text = _normalize(message)
    intents = []
    services = []
    kb_query = ""
    for segment in filter(None, (part.strip() for part in _SEGMENTS.split(message))):
        normalized = _normalize(segment)
        direct = direct_profile_route(segment)
        labels = list(direct.intents) if direct else ["topup"] if topup_requested(segment) else [
            intent for intent in _known_intents(normalized, previous) if intent != "diagnose"
        ]
        intents.extend(labels)
        services.extend([intent, segment] for intent in labels if intent in ACTION_INTENTS)
        if "kb" in labels:
            kb_query = "роуминг" if _has(r"роуминг|за\s+границ", normalized) else (
                "белые списки" if "списк" in normalized else "настройки APN режим модема"
            )
    if coverage_requested(text, previous):
        intents = [intent for intent in intents if intent not in {"balance", "next_charge", "tariff", "clarify"}]
        intents.append("coverage")
    if diagnosis_requested(text):
        intents.insert(0, "diagnose")
    if payment_lookup(text) and "refund" not in intents:
        intents.append("payments")
    refund_decision = refund_requested(message, previous)
    if refund_decision is False:
        intents = [intent for intent in intents if intent != "refund"]
    if refund_decision is True:
        intents.append("refund")
    elif billing_read_requested(text):
        intents.append("charges")
    if operator_handoff_preference(text) is True or (
        _has(_HUMAN_HELP, text) and handoff_grounded(text, previous, "operator")
    ):
        intents.append("operator")
    if not intents:
        intent, kb_query = _follow_up(text, previous)
        if intent == "clarify" and broad and _has(_MOTIV, text):
            intent = "operator"
        intents.append(intent)
    return {
        "intents": list(dict.fromkeys(intents)),
        "yesterday": _has(r"\bвчера\b", text),
        "services": services,
        "kb_query": kb_query,
        "needs_review": not broad and intents == ["clarify"] and _has(_MOTIV, text),
    }


class OfflineLight:
    def __init__(self, *, review_unknown=False):
        self.review_unknown = review_unknown

    async def classify(self, message: str, previous: tuple[str, ...]) -> object:
        route = _classify(message, previous, broad=False)
        if self.review_unknown:
            def covered(clause):
                return bool(
                    direct_profile_route(clause)
                    or re.fullmatch(r"(?:(?:сегодня|теперь|сейчас|уже)\s+)*" + _RECOVERED, clause)
                    or re.fullmatch(r"(?:ладно[, ]+)?\w+\s+потом", clause)
                    or ("diagnose" in route["intents"] and re.fullmatch(_BALANCE_BACKGROUND, clause))
                )

            explicit = all(
                covered(_normalize(clause)) or all(covered(part) for part in re.split(
                    r",\s+(?!(?:а|но)\b)|\s+и\s+", _normalize(clause)
                ))
                for clause in _service_clauses(message)
            )
            # A broad lexical match is a fallback. Only fully covered read requests
            # can short-circuit the provider.
            route["needs_review"] = not (explicit and set(route["intents"]) <= {
                "diagnose", "balance", "tariff", "packs", "next_charge",
            })
        return route


class OfflineStrong:
    async def classify(self, message: str, previous: tuple[str, ...]) -> object:
        return _classify(message, previous, broad=True)

    async def synthesize(self, message: str, facts: tuple[str, ...]) -> object:
        return {"fact_order": list(range(len(facts)))}


def _validate_route(payload: object, message: str) -> None:
    if not isinstance(payload, dict) or set(payload) - {"horizon_days", "parameters", "cancelled"} != {
        "intents", "yesterday", "services", "kb_query", "needs_review",
    }:
        raise ValueError("classification schema")
    horizon = payload.get("horizon_days")
    if horizon is not None and (type(horizon) is not int or horizon != requested_horizon(message)):
        raise ValueError("ungrounded horizon")
    intents = payload["intents"]
    if (
        not isinstance(intents, list) or not intents or len(intents) > len(INTENTS)
        or any(not isinstance(intent, str) or intent not in INTENTS for intent in intents)
        or len(set(intents)) != len(intents)
    ):
        raise ValueError("classification intents")
    if type(payload["yesterday"]) is not bool or type(payload["needs_review"]) is not bool:
        raise ValueError("classification flags")
    if payload["yesterday"] != _has(r"\bвчера\b", _normalize(message)):
        raise ValueError("ungrounded date")
    if not isinstance(payload["kb_query"], str) or len(payload["kb_query"]) > 120:
        raise ValueError("classification KB topic")
    services = payload["services"]
    if not isinstance(services, list) or len(services) > 20:
        raise ValueError("classification service fragments")
    for item in services:
        if (
            not isinstance(item, list) or len(item) != 2 or not isinstance(item[0], str)
            or item[0] not in ACTION_INTENTS or item[0] not in intents
            or not isinstance(item[1], str) or not item[1] or item[1] not in message
        ):
            raise ValueError("ungrounded service fragment")
    if ACTION_INTENTS & set(intents) != {intent for intent, _ in services}:
        raise ValueError("missing service fragment")


def grounded_parameters(payload, message):
    raw = payload.get("parameters")
    parameters = {}
    if not isinstance(raw, dict):
        return parameters
    aliases = {"internet": "data", "calls": "minutes", "date": "period", "service": "target"}
    # Older providers sometimes flatten fields. Interpret them only with one possible owner.
    parameter_intents = [intent for intent in payload["intents"] if intent in READ_PARAMETERS]
    if len(parameter_intents) == 1 and raw and all(isinstance(value, str) for value in raw.values()):
        raw = {parameter_intents[0]: raw}
    for intent, fields in raw.items():
        if intent not in READ_PARAMETERS or not isinstance(fields, dict):
            continue
        grounded = {}
        for key, fragment in fields.items():
            field = aliases.get(key, key)
            if field not in READ_PARAMETERS[intent] or not isinstance(fragment, str) or not 1 <= len(fragment) <= 160:
                continue
            choices = {
                ("payments", "mode"): PAYMENT_MODES,
                ("operator", "reason"): OPERATOR_REASONS,
                ("service_options", "scope"): CATALOG_SCOPES,
            }.get((intent, field))
            if choices is not None:
                if fragment in choices:
                    grounded[field] = fragment
                continue
            pattern = re.escape(fragment)
            if fragment[0].isdigit():
                pattern = r"(?<![\d.,])" + pattern
            if fragment[-1].isdigit():
                pattern += r"(?!\d|[.,]\d)"
            match = re.search(pattern, message, re.I) if fragment.strip() else None
            if match and intent == "packs" and not _has(
                {"data": _INTERNET_UNITS, "minutes": _MINUTE_UNITS, "sms": _SMS_UNITS}[field],
                _normalize(match[0]),
            ):
                continue
            if match:
                grounded[field] = match[0]
            elif field in {"period", "amount", "target", "condition"} and intent != "clarify":
                # The executor must ask instead of widening a request with an ungrounded filter.
                grounded[field] = ""
        if grounded:
            parameters[intent] = grounded
    return parameters


def grounded_kb_topic(topic, message):
    text = _normalize(message)
    if _has(r"\bроуминг\w*\b", text) and _has(r"\b(?:настро\w*|настрой\w*|включ\w*|apn)\b", text):
        if not _has(r"\b(?:модем\w*|разда\w*)\b", text):
            return ROAMING_SETUP_TOPIC
    if topic in {"роуминг", "белые списки", "настройки APN режим модема", "режим модема"}:
        return topic
    if _has(r"\b(?:роуминг|за границ)", text):
        return "роуминг"
    if _has(r"бел\w*\s+спис", text):
        return "белые списки"
    if _has(r"модем|разда\w*\s+интернет", text):
        return "режим модема"
    if _has(r"\bapn\b|точк\w*\s+доступ", text):
        return "настройки APN режим модема"
    return topic.strip() if topic.strip() and _normalize(topic.strip()) in text else ""


def _validate_order(payload: object, facts: tuple[str, ...]) -> None:
    if not isinstance(payload, dict) or set(payload) != {"fact_order"}:
        raise ValueError("synthesis schema")
    order = payload["fact_order"]
    if (
        not isinstance(order, list) or len(order) != len(facts)
        or any(type(index) is not int for index in order)
        or set(order) != set(range(len(facts)))
    ):
        raise ValueError("synthesis loses or invents facts")


COMPOSITION_LINES = frozenset({
    "Вот что удалось проверить.",
    "По вашему запросу доступны следующие данные.",
    "Вот что видно в детализации.",
    "По сумме и по отдельным операциям.",
})


def _validate_composition(payload, keys):
    if not isinstance(payload, dict) or set(payload) != {"answer"} or not isinstance(payload["answer"], str):
        raise ValueError("answer schema")
    lines = payload["answer"].splitlines()
    rendered = [line for line in lines if line in keys]
    framing = [line for line in lines if line not in keys]
    if tuple(rendered) != keys:
        raise ValueError("answer changes the order or set of displayed facts")
    if len(framing) > 1 or any(line not in COMPOSITION_LINES for line in framing):
        raise ValueError("unsupported answer text")


def _estimated_tokens(content: str) -> int:
    """Грубая оценка для фиктивных вызовов, без токенизатора конкретной модели."""
    return sum((len(piece) + 2) // 3 for piece in re.findall(r"\w+|[^\s\w]", content))


class ModelRouter:
    def __init__(
        self, mode: str = "cascade", light: RoutingProvider | None = None,
        strong: StrongProvider | None = None, timeout: float = 1.0,
    ):
        if mode not in {"cascade", "strong"} or timeout <= 0:
            raise ValueError("invalid model routing configuration")
        self.mode = mode
        self.light = light if light is not None else OfflineLight()
        self.strong = strong if strong is not None else OfflineStrong()
        self.timeout = timeout

    async def _invoke(self, provider, name, task, args, validate, *, deadline=None, method=None):
        start = perf_counter()
        payload = None
        output_tokens = 0
        error = None
        validation_error = None
        usage = None
        simulated = True
        input_tokens = _estimated_tokens(json.dumps(args, ensure_ascii=False))
        try:
            timeout = self.timeout if deadline is None else min(self.timeout, deadline - perf_counter())
            if timeout <= 0:
                error = "turn_deadline"
            else:
                payload = await asyncio.wait_for((method or getattr(provider, task))(*args), timeout)
        except TimeoutError:
            error = "timeout"
        except Exception:
            error = "provider_error"
        else:
            if isinstance(payload, ProviderReply):
                reply = payload
                name, simulated = reply.provider, reply.simulated
                input_tokens, output_tokens = reply.input_tokens, reply.output_tokens
                usage = reply.usage
                payload, error = reply.payload, reply.error
            else:
                output_tokens = _estimated_tokens(json.dumps(payload, ensure_ascii=False))
            if error is None:
                try:
                    validate(payload)
                except (TypeError, ValueError, RecursionError) as exc:
                    error = "invalid_output"
                    # Validators raise fixed schema labels, never customer input.
                    validation_error = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        call = ModelCall(
            name, task, input_tokens, output_tokens,
            (perf_counter() - start) * 1000, error, simulated, validation_error=validation_error, usage=usage,
        )
        record("model_result", provider=name, task=task, simulated=simulated,
               status=error or "ok", validation_error=validation_error,
               intents=payload["intents"] if task == "classify" and error is None else [],
               needs_review=payload["needs_review"] if task == "classify" and error is None else None,
               proposed_kb=bool(payload["kb_query"]) if task == "classify" and error is None else False)
        return (None if error else payload), call

    async def route(self, message: str, previous: tuple[str, ...] = (), *, context=(), deadline=None) -> Route:
        if number_block_requested(message):
            return Route(("number_block",), False, "", "rules", (), 0)
        calls = []
        retries = 0
        payload = None
        source = "strong"
        classify = getattr(self.strong, "classify_with_context", None) if context else None
        strong_args = (message, previous, context) if classify else (message, previous)
        if self.mode == "cascade":
            payload, call = await self._invoke(
                self.light, "light", "classify", (message, previous),
                lambda result: _validate_route(result, message), deadline=deadline,
            )
            calls.append(call)
            source = "light"
            retries = int(payload is None)
        if payload is None or payload["needs_review"]:
            reason = "strong_mode" if self.mode == "strong" else (
                "light_failed" if payload is None else "light_requested_review"
            )
            record("model_escalation", reason=reason)
            payload, call = await self._invoke(
                self.strong, "strong", "classify", strong_args,
                lambda result: _validate_route(result, message), deadline=deadline, method=classify,
            )
            calls.append(call)
            source = "strong"
            if call.error in {"invalid_output", "invalid_json", "incomplete_output"} and getattr(
                self.strong, "retry_invalid", 0,
            ):
                payload, call = await self._invoke(
                    self.strong, "strong", "classify", strong_args,
                    lambda result: _validate_route(result, message), deadline=deadline, method=classify,
                )
                calls.append(call)
                retries += 1
        model_plan = payload if source == "strong" and not calls[-1].simulated else None
        if model_plan is not None:
            intents = tuple(payload["intents"])
            services = tuple((intent, fragment) for intent, fragment in payload["services"])
            parameters = grounded_parameters(payload, message)
            kb_query = payload["kb_query"].strip() if "kb" in intents else ""
            if kb_query not in {
                "роуминг", ROAMING_SETUP_TOPIC, "белые списки", "настройки APN режим модема", "режим модема",
            } and _normalize(kb_query) not in _normalize(message):
                kb_query = ""
            record("router_selection", source=source, proposed=list(intents), selected=list(intents),
                   kb_grounding="accepted" if kb_query else "not_proposed")
            return Route(
                intents, payload["yesterday"], services[0][1] if services else "",
                source, tuple(calls), retries, services, kb_query,
                classified_intents=intents, horizon_days=requested_horizon(message) if "coverage" in intents else None,
                parameters={intent: fields for intent, fields in parameters.items() if intent in intents},
                model_plan=model_plan,
            )
        # Local rules decide intent only if the provider did not produce an accepted plan.
        if payload is None or payload["needs_review"]:
            record("model_fallback", reason="provider_failed" if payload is None else "provider_requested_review")
            payload = _classify(message, previous, broad=True)
            source = "fallback"
        intents = list(payload["intents"])
        parameters = grounded_parameters(payload, message)
        services = list(dict.fromkeys((intent, fragment) for intent, fragment in payload["services"]))
        for action, clause in _explicit_service_queries(message):
            if not any(verb == action and fragment in clause for verb, fragment in services):
                services.append((action, clause))
            if action not in intents:
                intents.append(action)
        if services and "packs" in intents and not _has(
            r"\b(?:сколько|остат(?:ок|ки)|осталось|есть ли)\b", _normalize(message)
        ):
            intents.remove("packs")
        if services and "clarify" in intents:
            intents.remove("clarify")
        clauses = [_normalize(clause) for clause in _service_clauses(message)]
        normalized = _normalize(message)
        requested_fields = set()
        for clause in clauses:
            direct = direct_profile_route(clause)
            if direct:
                requested_fields.update(set(direct.intents) & {"balance", "packs", "tariff", "next_charge"})
        if re.fullmatch(r"(?:у меня\s+)?ничего\s+не\s+работает[?!.]*", normalized):
            intents = ["diagnose"] if set(previous) & {"diagnose", "packs"} else ["clarify"]
        coverage = coverage_requested(message, previous)
        if coverage:
            intents = [intent for intent in intents if intent not in {"balance", "next_charge", "tariff", "clarify"}]
            intents.append("coverage")
        if _has(r"\b(?:офис\w*|салон\w*)\b", normalized) and _has(
            r"ближайш\w*|поблизости|рядом|ближе|\bко мне\b|где\s+(?:находит\w*|есть|можно)|адрес", normalized
        ):
            intents = [intent for intent in intents if intent not in {"clarify", "kb", "off_topic"}]
            if "nearest_office" not in intents:
                intents.append("nearest_office")
        diagnostic_status = _diagnostic_status(normalized)
        if "diagnose" in intents and diagnostic_status is False:
            intents.remove("diagnose")
        if "diagnose" in intents or diagnostic_status is True:
            balance_requested = "balance" in requested_fields or any(
                _has(_BALANCE_REQUEST, clause) or re.fullmatch(_DIRECT_PATTERNS["balance"], clause)
                for clause in clauses
            )
            incidental = {"clarify"} if balance_requested else {"clarify", "balance"}
            intents = ["diagnose", *(intent for intent in intents if intent not in incidental | {"diagnose"})]
            if balance_requested and "balance" not in intents:
                intents.append("balance")
        refund_decision = refund_requested(message, previous)
        if refund_decision is False or ("refund" in intents and not handoff_grounded(message, previous, "refund")):
            intents = [intent for intent in intents if intent != "refund"]
        if "refund" not in intents and handoff_grounded(message, previous, "refund"):
            intents = [intent for intent in intents if intent not in {"clarify", "operator"}]
            intents.append("refund")
        if _has(_CHARGE_SHORTHAND, normalized) and "charges" not in intents:
            intents = [intent for intent in intents if intent not in {"clarify", "off_topic"}]
            intents.append("charges")
        if payment_problem(normalized) and "refund" not in intents:
            incidental = {"clarify"}
            if not any(_has(_BALANCE_REQUEST, clause) for clause in clauses):
                incidental.add("balance")
            intents = [intent for intent in intents if intent not in incidental | {"operator", "payments"}]
            intents.append("operator")
        elif payment_lookup(normalized) and "refund" not in intents:
            incidental = {"clarify", "off_topic", "payments"}
            if not any(_has(_BALANCE_REQUEST, clause) for clause in clauses):
                incidental.add("balance")
            if not _has(_OPERATOR, normalized):
                incidental.add("operator")
            intents = [intent for intent in intents if intent not in incidental | {"payments"}]
            intents.append("payments")
        incoming_only = incoming_history_only(message)
        if incoming_only:
            intents = [intent for intent in intents if intent != "charges"]
        if not incoming_only and billing_read_requested(message) and "refund" not in intents:
            incidental = {"payments", "operator", "diagnose", "balance", "tariff", "packs"}
            if payment_problem(normalized) or payment_lookup(normalized):
                incidental.discard("payments")
            if handoff_grounded(message, previous, "operator") or "payments" not in incidental:
                incidental.discard("operator")
            if diagnostic_status is True:
                incidental.discard("diagnose")
            for label, pattern in {
                "balance": _BALANCE_REQUEST,
                "tariff": r"\b(?:какой|названи\w*|как называется)\b[^.!?]{0,24}\bтариф\w*\b",
                "packs": r"\b(?:сколько|остал\w*)\b[^.!?]{0,40}\b" + _UNITS + r"\b",
            }.items():
                if label in requested_fields or any(_has(pattern, clause) for clause in clauses):
                    incidental.discard(label)
            intents = [intent for intent in intents if intent not in incidental]
            if "charges" not in intents:
                intents = [intent for intent in intents if intent != "clarify"]
                intents.append("charges")
        if operator_handoff_preference(message) is True or (
            _has(_HUMAN_HELP, normalized) and handoff_grounded(message, previous, "operator")
        ):
            intents = [intent for intent in intents if intent not in {"clarify", "off_topic"}]
            intents.append("operator")
            if "refund" in intents and not handoff_grounded(message, previous, "refund"):
                intents.remove("refund")
        requested = recover_read_tasks(message, intents, parameters)
        if "diagnose" in requested and "connection_blockers" in intents:
            intents.remove("connection_blockers")
        if requested and set(intents) <= {"clarify", "off_topic", "operator"} and not (
            "operator" in intents and handoff_grounded(message, previous, "operator")
        ):
            intents = []
        intents.extend(sorted(requested - set(intents)))
        if service_changes_declined(message):
            intents = [intent for intent in intents if intent not in ACTION_INTENTS]
            services = []
        if catalog_options_requested(message) and not ACTION_INTENTS.intersection(intents):
            intents = [intent for intent in intents if intent not in {"clarify", "off_topic"}]
            intents.append("service_options")
        if refund_decision is True and "refund" in intents:
            intents = [intent for intent in intents if intent not in {"balance", "charges", "payments", "packs", "clarify"}
                       or intent in requested_fields or (intent == "charges" and billing_read_requested(message))]
        intents = [intent for intent in intents if intent != "number_block"]
        if ambiguous_fault(message, previous) and (not intents or set(intents) <= {"diagnose", "kb", "operator", "clarify"}):
            if not handoff_grounded(message, previous, "operator"):
                intents = ["clarify"]
        if intents == ["operator"] and not handoff_grounded(message, previous, "operator"):
            intents = ["clarify"]
        if conditional_network_check(message):
            settings_only = payload["kb_query"] in {"", "настройки APN режим модема"}
            incidental = {"tariff", "clarify"} | ({"kb"} if settings_only else set())
            intents = ["diagnose", *(intent for intent in intents if intent not in incidental | {"diagnose"})]
        elif asks_for_connection_cause(message):
            intents = ["diagnose", *(intent for intent in intents if intent not in {"clarify", "diagnose"})]
        elif service_cause_check(message):
            intents = ["diagnose", *(intent for intent in intents if intent not in {"clarify", "diagnose"})]
        operation_date, amount = (None, None)
        if requested_fields:
            intents = [intent for intent in intents if intent != "clarify"]
            intents.extend(sorted(requested_fields - set(intents)))
        if {"charges", "refund"} & set(intents):
            operation_date, amount = _charge_parameters(message, previous)
            parsed_amount = debit_query(message, refund="refund" in intents and "charges" not in intents).amount
            if parsed_amount is not None:
                amount = parsed_amount
        kb_query = grounded_kb_topic(payload["kb_query"], message)
        record("router_selection", source=source, proposed=payload["intents"],
               selected=list(dict.fromkeys(intents or ["clarify"])),
               kb_grounding="accepted" if kb_query else "rejected" if payload["kb_query"] else "not_proposed")
        return Route(
            tuple(dict.fromkeys(intents or ["clarify"])), _yesterday(normalized), services[0][1] if services else "",
            source, tuple(calls), retries, tuple(services), kb_query, operation_date, amount,
            tuple(payload["intents"]), requested_horizon(message) if coverage or "coverage" in intents else None,
            source == "fallback" and not (coverage or requested) and not (
                _diagnostic_status(normalized) is False
                and any(direct_profile_route(clause) for clause in clauses)
            ),
            {intent: fields for intent, fields in parameters.items() if intent in intents},
        )

    async def synthesize(self, message: str, facts: tuple[str, ...], *, deadline=None, labels=()) -> Synthesis:
        if not facts:
            return Synthesis((), "template", ())
        compose = getattr(self.strong, "compose", None)
        if compose is not None:
            keys = tuple(f"{{fact_{index}}}" for index in range(len(facts)))
            payload, call = await self._invoke(
                self.strong, "strong", "synthesize", (message, keys, labels or ("verified_fact",) * len(keys)),
                lambda result: _validate_composition(result, keys), deadline=deadline, method=compose,
            )
            if payload is None:
                record("model_fallback", reason="composition_failed")
                return Synthesis(facts, "fallback", (call,))
            verified = dict(zip(keys, facts, strict=True))
            return Synthesis(tuple(verified.get(line, line) for line in payload["answer"].splitlines()),
                             "strong", (call,))
        if not hasattr(self.strong, "synthesize"):
            return Synthesis(facts, "template", ())
        payload, call = await self._invoke(
            self.strong, "strong", "synthesize", (message, facts),
            lambda result: _validate_order(result, facts), deadline=deadline,
        )
        if payload is None:
            record("model_fallback", reason="synthesis_failed")
            return Synthesis(facts, "fallback", (call,))
        return Synthesis(tuple(facts[index] for index in payload["fact_order"]), "strong", (call,))
