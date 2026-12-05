"""Подтверждённые поля профиля и регламент диагностики МОТИВ."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from typing import TypeVar

from .chat_diagnostics import record

MOBILE_DATA = 1244
RESTRICTED_DATA = 2027
COOLDOWN = frozenset({2207, 2208})
EXTRA_DATA = 1740
RELOAD_TARIFF = 1249


@dataclass(frozen=True)
class Service:
    id: int
    name: str
    price: int
    conditions: str
    is_active: bool
    can_activate: bool
    can_deactivate: bool

    def allows(self, action: str) -> bool:
        if action == "activate":
            return self.can_activate and not self.is_active
        if action == "deactivate":
            return self.can_deactivate and self.is_active
        return False


@dataclass(frozen=True)
class Operation:
    date: date
    title: str
    amount: int
    service_id: int | None = None


@dataclass(frozen=True)
class Profile:
    owner_number: str | None
    balance: int | None
    tariff_name: str | None
    next_charge: str | None
    fee: int | None
    packs: dict[str, Decimal]
    services: dict[int, Service]
    operations: tuple[Operation, ...] | None
    region_restricted: bool | None
    active_service_ids: frozenset[int] | None
    charge_status: int | None
    last_charge: str | None
    payments: tuple[tuple[date, int], ...] | None = None


@dataclass(frozen=True)
class Diagnosis:
    reason: int
    amount: int | None = None


class IncompleteBilling(Exception):
    """Профиля недостаточно для подтверждения первой причины."""


def decimal_value(value: object) -> Decimal | None:
    if type(value) not in (int, float, str, Decimal):
        return None
    if isinstance(value, str) and len(value) > 128:
        return None
    if isinstance(value, int) and value.bit_length() > 64:
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or len(result.as_tuple().digits) > 64:
        return None
    if not result:
        return Decimal(0)
    return result if -18 <= result.adjusted() <= 18 else None


def kopecks(value: object) -> int | None:
    amount = decimal_value(value)
    if amount is None:
        return None
    if not amount:
        return 0
    if not -2 <= amount.adjusted() <= 18:
        return None
    numerator, denominator = amount.as_integer_ratio()
    whole, fraction = divmod(numerator * 100, denominator)
    return whole if not fraction else None


def rub(amount: int) -> str:
    sign = "−" if amount < 0 else ""
    whole, fraction = divmod(abs(amount), 100)
    rubles = f"{whole:,}".replace(",", " ")
    return f"{sign}{rubles},{fraction:02d} ₽"


def _object(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _integer(value: object) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value):
        return int(value)
    return None


def _boolean(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def _date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    if re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", value):
        day, month, year = value.split(".")
        value = f"{year}-{month}-{day}"
    try:
        if "T" in value or " " in value:
            return datetime.fromisoformat(value).date()
        return date.fromisoformat(value)
    except ValueError:
        return None


def _display_date(value: object) -> str | None:
    parsed = _date(value)
    return parsed.strftime("%d.%m.%Y") if parsed else None


def _balance(rows: object) -> int | None:
    if not isinstance(rows, list) or not rows:
        return None
    amounts = [kopecks(_object(row).get("sum")) for row in rows]
    if any(amount is None for amount in amounts):
        return None
    return sum(amounts)


PACK_UNITS = {"гб": "ГБ", "мин": "Мин", "sms": "SMS"}


def _packs(rows: object) -> dict[str, Decimal]:
    if not isinstance(rows, list):
        return {}
    packs = {}
    missing = set()
    for raw_row in rows:
        row = _object(raw_row)
        name = _text(row.get("unit_name"))
        unit = PACK_UNITS.get(name.casefold()) if name else None
        if unit is None:
            continue
        remaining = decimal_value(row.get("volume"))
        if remaining is None or remaining < 0:
            missing.add(unit)
        else:
            packs[unit] = packs.get(unit, Decimal(0)) + remaining
    return {unit: remaining for unit, remaining in packs.items() if unit not in missing}


def _active_services(billing: dict) -> frozenset[int] | None:
    container = _object(billing.get("services"))
    services = container.get("service")
    tariff_services = container.get("ownTariffService", billing.get("ownTariffService", []))
    if not isinstance(services, list) or not isinstance(tariff_services, list):
        return None
    active = set()
    for item in services + tariff_services:
        row = _object(item)
        service_id = _integer(row.get("id"))
        blocked = _boolean(row.get("is_blocked", False))
        if service_id is None or service_id <= 0 or blocked is None:
            return None
        if not blocked:
            active.add(service_id)
    return frozenset(active)


def _available_services(rows: object) -> dict[int, Service]:
    if not isinstance(rows, list):
        return {}
    services = {}
    seen = set()
    for item in rows:
        row = _object(item)
        service_id = _integer(row.get("id"))
        if service_id is None or service_id <= 0 or service_id in COOLDOWN:
            continue
        if service_id in seen:
            services.pop(service_id, None)
            continue
        seen.add(service_id)
        name = _text(row.get("name"))
        price = kopecks(row.get("price_rub"))
        conditions = _text(row.get("conditions"))
        is_active = _boolean(row.get("is_active"))
        can_activate = _boolean(row.get("can_activate"))
        can_deactivate = _boolean(row.get("can_deactivate"))
        if price is None or price < 0 or None in (name, conditions, is_active, can_activate, can_deactivate):
            continue
        services[service_id] = Service(
            service_id, name, price, conditions, is_active, can_activate, can_deactivate,
        )
    return services


OPERATION_LABELS = {
    "fee": "Абонплата или платная услуга",
    "call": "Звонок",
    "sms": "SMS",
}


def _operations(rows: object, services: dict[int, Service]) -> tuple[Operation, ...] | None:
    if not isinstance(rows, list):
        return None
    operations = []
    for item in rows:
        row = _object(item)
        amount = kopecks(row.get("price"))
        if amount is None:
            return None
        if amount <= 0:
            continue
        service_id = _integer(row.get("service_id"))
        service = services.get(service_id)
        when = _date(row.get("date"))
        title = _text(row.get("title")) or _text(row.get("name")) or _text(row.get("description"))
        if title is None:
            title = service.name if service else OPERATION_LABELS.get(_text(row.get("type")), "Списание")
        if when is None:
            return None
        operations.append(Operation(when, title, amount, service_id))
    return tuple(sorted(operations, key=lambda operation: operation.date, reverse=True))


def _payments(rows: object) -> tuple[tuple[date, int], ...] | None:
    if not isinstance(rows, list):
        return None
    payments = []
    for item in rows:
        row = _object(item)
        raw_date = _text(row.get("date"))
        # История на официальном стенде использует формат (ДД.ММ.ГГ).
        if raw_date and (short_date := re.fullmatch(r"\((\d{2}\.\d{2})\.(\d{2})\)", raw_date)):
            raw_date = f"{short_date[1]}.20{short_date[2]}"
        when, amount = _date(raw_date), kopecks(row.get("sum"))
        if when is None or amount is None or amount <= 0:
            return None
        payments.append((when, amount))
    return tuple(sorted(payments, reverse=True))


def parse_profile(raw: dict) -> Profile:
    billing = _object(raw.get("billing"))
    plan = _object(_object(billing.get("tariff")).get("tariffPlan"))
    roaming = _object(raw.get("roaming"))
    constructor = _object(_object(roaming.get("tariff")).get("constructor"))
    owner = _object(raw.get("owner"))
    owner_number = owner.get("msisdn")
    services = _available_services(raw.get("available_services"))
    fee = kopecks(constructor.get("abon"))
    return Profile(
        owner_number=str(owner_number) if type(owner_number) is int else _text(owner_number),
        balance=_balance(billing.get("balance")),
        tariff_name=_text(plan.get("name")),
        next_charge=_display_date(plan.get("nextChargeDate")) or _display_date(roaming.get("charge_date")),
        fee=fee if fee is not None and fee >= 0 else None,
        packs=_packs(billing.get("resourcePack")),
        services=services,
        operations=_operations(_object(raw.get("detalization")).get("operations"), services),
        region_restricted=_boolean(raw.get("regional_restriction")),
        active_service_ids=_active_services(billing),
        charge_status=_integer(roaming.get("status_id", 0)) if isinstance(raw.get("roaming"), dict) else None,
        last_charge=_display_date(plan.get("lastChargeDate")),
        payments=_payments(billing.get("payment")),
    )


T = TypeVar("T")


def _required(value: T | None) -> T:
    if value is None:
        raise IncompleteBilling
    return value


def diagnose(profile: Profile) -> Diagnosis:
    record("profile_fields", intent="diagnose", fields=["region_restricted"])
    if _required(profile.region_restricted):
        return Diagnosis(1)
    record("profile_fields", intent="diagnose", fields=["active_service_ids"])
    active = _required(profile.active_service_ids)
    if active & COOLDOWN:
        return Diagnosis(2)
    record("profile_fields", intent="diagnose", fields=["packs.data"])
    if _required(profile.packs.get("ГБ")) == 0:
        record("profile_fields", intent="diagnose", fields=["charge_status"])
        if _required(profile.charge_status) == 3:
            record("profile_fields", intent="diagnose", fields=["fee", "balance"])
            return Diagnosis(3, _required(profile.fee) - _required(profile.balance) + 1)
        return Diagnosis(4)
    record("profile_fields", intent="diagnose", fields=["balance"])
    balance = _required(profile.balance)
    if balance < 0:
        return Diagnosis(5, -balance + 1000)
    if MOBILE_DATA not in active:
        return Diagnosis(6)
    if RESTRICTED_DATA in active:
        return Diagnosis(7)
    return Diagnosis(8)


def connection_signals(profile: Profile) -> tuple[tuple[int, ...], bool]:
    """Evaluate independent profile signals without changing diagnostic priority."""
    active = profile.active_service_ids
    data = profile.packs.get("ГБ")
    signals = {
        1: profile.region_restricted,
        2: bool(active & COOLDOWN) if active is not None else None,
        3: profile.charge_status == 3 if profile.charge_status is not None else None,
        4: data == 0 if data is not None else None,
        5: profile.balance < 0 if profile.balance is not None else None,
        6: MOBILE_DATA not in active if active is not None else None,
        7: RESTRICTED_DATA in active if active is not None else None,
    }
    return tuple(reason for reason, active in signals.items() if active), None in signals.values()
