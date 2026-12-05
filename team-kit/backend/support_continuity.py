"""Recognize updates to the active connectivity problem."""

import re
from dataclasses import dataclass, replace


_INCOMING = re.compile(
    r"\b(?:входящ\w+\s+(?:звон\w*|вызов\w*)|(?:мне|до\s+меня)\s+(?:не\s+могут\s+"
    r"(?:позвон\w*|дозвон\w*)|(?:позвон\w*|дозвон\w*)\s+не\s+могут))\b"
)
_CALL_FAILURE = re.compile(r"\b(?:не\s+проход\w*|не\s+могут|недоступ\w*|не\s+поступа\w*)\b")
_INTERNET_WORKS = re.compile(
    r"\b(?:интернет\w*|инет\w*)\s+(?:уже\s+|снова\s+)?работа\w*"
    r"|\b(?:на\s+)?(?:самом\s+)?телефон\w*[^.!?]{0,40}\b(?:все\s+открыва\w*|интернет\w*\s+есть)\b"
)
_PHONE_BROWSING = (
    r"\b(?:сайт\w*|страниц\w*|все)\b[^.!?]{0,60}(?<!\bне )\b(?:открыва\w*|загружа\w*)\b"
)
_HOTSPOT = re.compile(r"\b(?:раздач\w*|точк\w*\s+доступа|режим\w*\s+модема)\b")
_CLIENT = re.compile(r"\b(?:ноут\w*|компьютер\w*|планшет\w*|пк)\b")
_CONNECTED = re.compile(r"(?<!\bне )\b(?:подключа\w*|подключил\w*|подключен\w*|соединил\w*)\b")
_NO_ACCESS = re.compile(r"\b(?:без\s+интернета|интернета\s+нет|нет\s+интернета|не\s+открыва\w*|не\s+груз\w*)\b")
_OTHER_TASK = re.compile(r"\b(?:списа\w*|баланс\w*|платеж\w*|возврат\w*|тариф\w*|подписк\w*|оператор\w*)\b")
_CONNECTION = re.compile(r"\b(?:связь|связи|интернет\w*|звон\w*|сеть)\b")
_UNSPECIFIED_CONNECTION_FAULT = re.compile(
    r"(?:(?:у меня|похоже[, ]*)\s+)?(?:не\s+работает\s+связь|связь\s+(?:у меня\s+)?не\s+работает"
    r"|(?:что-то\s+не\s+так|проблем\w*)\s+со\s+связью)[.!?]*"
)


@dataclass(frozen=True)
class HotspotFacts:
    connected_without_access: bool = False
    phone_online: bool = False


def support_update(message, previous_topic, facts, pending_request):
    text = " ".join(message.casefold().replace("ё", "е").split())
    if _OTHER_TASK.search(text) or re.search(r'[«»“”"]', text):
        return None, facts
    if _INCOMING.search(text) and _CALL_FAILURE.search(text):
        return "incoming_calls", HotspotFacts()
    if _UNSPECIFIED_CONNECTION_FAULT.fullmatch(text):
        return "clarify", HotspotFacts()
    internet_works = bool(_INTERNET_WORKS.search(text) or (
        re.search(r"\b(?:телефон\w*|смартфон\w*)\b", text)
        and re.search(r"\bмобильн\w*\s+данн\w*\b", text)
        and re.search(_PHONE_BROWSING, text)
    ))
    if internet_works and _CONNECTION.search(pending_request.casefold()):
        return "connection_focus", HotspotFacts()
    if previous_topic == "режим модема":
        connected = bool(_CONNECTED.search(text) and _NO_ACCESS.search(text)
                         and (_HOTSPOT.search(text) or _CLIENT.search(text)))
        if connected or internet_works:
            return "hotspot_support", replace(
                facts, connected_without_access=facts.connected_without_access or connected,
                phone_online=facts.phone_online or internet_works,
            )
    return None, facts
