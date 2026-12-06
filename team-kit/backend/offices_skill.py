"""Ближайший салон: геопозиция из чата или адрес, который назвал абонент."""

import json
import math
import re
from datetime import datetime
from pathlib import Path


_OFFICES = json.loads((Path(__file__).parent / "data" / "offices.json").read_text(encoding="utf-8"))
_COORDINATES = re.compile(r"(?<!\d)([4-7]\d\.\d{2,})\s*[, ]\s*([3-9]\d\.\d{2,})(?!\d)")
_ADDRESS_WORD = re.compile(
    r"\b(?:ул(?:иц\w*)?|проспект\w*|пр-кт|переул\w*|шоссе|площад\w*|дом\w*|город\w*|"
    r"нахожус\w*|я на|адрес\w*|по\s+адресу)\b",
    re.IGNORECASE,
)
_OFFICE_QUESTION = re.compile(
    r"(?i)где\s+ближайш\w*\s+(?:\w+\s+){0,4}(?:офис\w*|салон\w*)\s*(?:мотив\w*)?\s*[?!.]?\s*",
)
_OTHER_TASK = re.compile(
    r"\b(?:баланс\w*|тариф\w*|интернет\w*|списан\w*|оператор\w*|абонент\w*|пакет\w*)\b",
    re.IGNORECASE,
)
_ASK = (
    "Могу найти ближайший салон. Разрешите геопозицию или напишите улицу и город, "
    "например: Репина, Екатеринбург."
)


def office_requested(text: str) -> bool:
    folded = text.casefold().replace("ё", "е")
    has_place = re.search(r"\b(?:офис\w*|салон\w*)\b", folded)
    has_near = re.search(r"ближайш\w*|поблизости|рядом|ближе|\bко мне\b|где\s+(?:находит\w*|есть|можно)|адрес", folded)
    return bool(has_place and has_near)


def location_followup(text: str, previous: tuple[str, ...]) -> bool:
    if "nearest_office" not in previous or office_requested(text):
        return False
    if _OTHER_TASK.search(text):
        return False
    return bool(_COORDINATES.search(text) or _ADDRESS_WORD.search(text) or _known_city(text))


_STREET_STOP = frozenset({
    "улица", "улице", "улицу", "проспект", "проспекте", "переулок", "шоссе", "город", "городе",
    "рядом", "офис", "салон", "ближайший", "ближайшая", "ближайшее", "нахожусь", "мотива", "мотив",
    "салона", "офиса", "адрес", "адресу", "какой", "какая", "какое", "где",
})


def _known_city(text: str):
    folded = text.casefold().replace("ё", "е")
    found = []
    seen = set()
    for office in _OFFICES:
        city = office["city"]
        key = city.casefold().replace("ё", "е")
        if key in seen:
            continue
        seen.add(key)
        if re.search(rf"(?<!\w){re.escape(key)}(?!\w)", folded):
            found.append(city)
    if not found:
        return None
    return max(found, key=len)


def _local_point(text: str):
    city = _known_city(text)
    if city is None:
        return None
    folded = text.casefold().replace("ё", "е")
    city_key = city.casefold().replace("ё", "е")
    tokens = [
        token for token in re.findall(r"[0-9a-zа-я-]{4,}", folded)
        if token not in _STREET_STOP and token != city_key
    ]
    if not tokens:
        return None
    matches = []
    seen = set()
    for office in _OFFICES:
        if office["city"] != city or office["id"] in seen:
            continue
        street = _street(office).casefold().replace("ё", "е")
        if any(token in street for token in tokens):
            seen.add(office["id"])
            matches.append(office)
    if len(matches) != 1:
        return None
    office = matches[0]
    return office["lat"], office["lon"]


def _coordinates(text: str):
    match = _COORDINATES.search(text)
    if not match:
        return None
    return float(match.group(1)), float(match.group(2))


def _distance_km(lat1, lon1, lat2, lon2):
    earth = 6371
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_lat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    return 2 * earth * math.asin(min(1, math.sqrt(a)))


def _street(office):
    city = office["city"].casefold().replace("ё", "е")
    kept = []
    for part in office["address"].split(","):
        text = part.strip().casefold().replace("ё", "е")
        text = re.sub(r"^(г|село|пгт|поселок)\s+", "", text)
        if text == city or text.endswith(" " + city):
            continue
        if re.search(r"область|\bобл\b|округ|автономн|район|\bр-н\b|\bао\b", text):
            continue
        kept.append(part.strip())
    return ", ".join(kept) or office["address"]


def _open_label(office, now):
    slot = office["hours"][now.weekday()]
    if slot.get("closed") or not slot.get("open"):
        return "сегодня выходной"
    current = now.hour * 60 + now.minute

    def minutes(value):
        hour, minute = value.split(":")
        return int(hour) * 60 + int(minute)

    if current < minutes(slot["open"]):
        return f"откроется в {slot['open']}"
    if slot.get("breakStart") and minutes(slot["breakStart"]) <= current < minutes(slot["breakEnd"]):
        return f"сейчас перерыв до {slot['breakEnd']}"
    if current >= minutes(slot["close"]):
        return "уже закрыт"
    return f"открыт до {slot['close']}"


def _format_km(km):
    if km < 1:
        return f"{max(1, round(km * 1000))} м"
    if km < 10:
        return f"{km:.1f}".replace(".", ",") + " км"
    return f"{round(km)} км"


def _nearest(lat, lon):
    return min(_OFFICES, key=lambda office: _distance_km(lat, lon, office["lat"], office["lon"]))


def _describe(office, origin, now):
    km = _distance_km(origin[0], origin[1], office["lat"], office["lon"])
    distance = "" if km < 0.05 else f", около {_format_km(km)}"
    text = (
        f"Ближайший салон — {_street(office)}, {office['city']}. "
        f"{_open_label(office, now).capitalize()}{distance}."
    )
    route = (
        "https://yandex.ru/maps/?rtext="
        f"{origin[0]},{origin[1]}~{office['lat']},{office['lon']}&rtt=auto"
    )
    return text, route


def _geocode_query(text: str) -> str | None:
    """Достаёт адрес для геокодера из фразы целиком (не весь вопрос про офис)."""
    city = _known_city(text)
    match = re.search(r"по\s+адресу\s+([^?!.]+)", text, re.IGNORECASE)
    if match:
        street = re.sub(r"(?i)\b(?:пожалуйста|спасибо)\b", "", match.group(1)).strip(" ,.;")
        if not street:
            return None
        if city:
            city_key = city.casefold().replace("ё", "е")
            if city_key not in street.casefold().replace("ё", "е"):
                return f"{street}, {city}"
        return street

    match = re.search(r"нахожус\w*\s+(?:в\s+)?([^?!.]+)", text, re.IGNORECASE)
    if match:
        place = re.sub(r"(?i)^в\s+", "", match.group(1).strip(" ,.;"))
        place = re.sub(r"(?i)по\s+адресу\s+", "", place).strip(" ,.;")
        if place:
            return place

    if not (city or _ADDRESS_WORD.search(text)):
        return None
    cleaned = _OFFICE_QUESTION.sub("", text)
    cleaned = re.sub(r"(?i)я\s+нахожус\w*\s+(?:в\s+)?", "", cleaned)
    cleaned = re.sub(r"(?i)по\s+адресу\s+", "", cleaned)
    cleaned = cleaned.strip(" ?!.,;")
    if not cleaned:
        return None
    if city:
        city_key = city.casefold().replace("ё", "е")
        if city_key not in cleaned.casefold().replace("ё", "е"):
            return f"{cleaned}, {city}"
    return cleaned


async def _geocode(query: str):
    import httpx

    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
            response = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "ru"},
                headers={"User-Agent": "motiv-local-stand/1.0 (office-skill)"},
            )
        response.raise_for_status()
        rows = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if not rows:
        return None
    return float(rows[0]["lat"]), float(rows[0]["lon"])


async def answer_nearest_office(text: str, *, geocode=_geocode, now=None):
    now = now or datetime.now()
    point = _coordinates(text)
    query = None if point is not None else _geocode_query(text)
    if point is None and query:
        point = await geocode(query)
        if point is None:
            point = _local_point(text)
    if point is None:
        return [{
            "type": "message",
            "text": _ASK,
            "buttons": [{"kind": "location", "label": "Разрешить геопозицию"}],
        }]
    office = _nearest(*point)
    text, route = _describe(office, point, now)
    return [{
        "type": "message",
        "text": text,
        "buttons": [{"kind": "route", "label": "Маршрут", "url": route}],
    }]
