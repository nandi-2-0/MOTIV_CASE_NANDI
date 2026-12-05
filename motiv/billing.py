"""Внутренний контракт стенда. Все денежные поля в копейках."""

from dataclasses import dataclass, replace
from threading import RLock
from time import sleep
from typing import Literal, Protocol
from uuid import uuid4

Direction = Literal["activate", "deactivate"]


class BillingUnavailable(Exception):
    """Нет подтверждённого ответа стенда."""


class ServiceRejected(Exception):
    """Стенд подтвердил отказ без изменения услуги."""


class InvalidCode(ServiceRejected):
    pass


@dataclass(frozen=True)
class BillingData:
    tariff: str | None
    balance: int | None
    data_mb: int | None
    services: frozenset[int] | None
    allowlist: bool | None
    last_payment: tuple[int, str] | None = None


@dataclass(frozen=True)
class TariffStatus:
    fee: int | None
    status: int | None
    next_date: str | None


@dataclass(frozen=True)
class Operation:
    date: str
    title: str
    amount: int
    service: int | None = None


@dataclass(frozen=True)
class Service:
    code: int
    name: str
    price: int
    conditions: str


@dataclass(frozen=True)
class Owner:
    name: str
    region: str


class Billing(Protocol):
    def get_billing(self, subscriber: str) -> BillingData: ...
    def get_tariff_status(self, subscriber: str) -> TariffStatus: ...
    def get_owner(self, subscriber: str) -> Owner: ...
    def get_detalization(self, subscriber: str, days: int) -> tuple[Operation, ...]: ...
    def search_kb(self, topic: str) -> str | None: ...
    def get_service_offer(self, subscriber: str, code: int, direction: Direction) -> Service | None: ...
    def check_service_available(self, subscriber: str, code: int, direction: Direction) -> str: ...
    def activate_service(self, subscriber: str, code: int, challenge: str, sms: str) -> None: ...
    def deactivate_service(self, subscriber: str, code: int, challenge: str, sms: str) -> None: ...
    def payment_link(self, subscriber: str, amount: int) -> str: ...
    def handoff_to_operator(self, subscriber: str, summary: str) -> str: ...


# 90001 — внутренний ID симулятора. Реальное соответствие предоставит стенд.
EXTRA_DATA = 90001
MOBILE_DATA = 1244
RESTRICTED_DATA = 2027

SERVICES = {
    EXTRA_DATA: Service(EXTRA_DATA, "3 ГБ", 23000, "Разовое подключение. В демо пакет добавляется к остатку."),
    MOBILE_DATA: Service(MOBILE_DATA, "Мобильный интернет", 0, "Включает доступ к мобильному интернету."),
    RESTRICTED_DATA: Service(RESTRICTED_DATA, "Доступный интернет", 0, "Оставляет доступ к Госуслугам и ВКонтакте."),
}


class Simulator:
    def __init__(self, delay: float = 0, failures: frozenset[str] = frozenset()):
        self.delay = delay
        self.failures = failures
        self.lock = RLock()
        self.calls: list[tuple[str, str]] = []
        self.challenges: dict[str, tuple[str, int, Direction]] = {}
        self.profiles = {}
        self.operations = {}
        for profile in range(1, 9):
            services = {MOBILE_DATA}
            if profile == 2:
                services.add(2208)
            if profile == 6:
                services.remove(MOBILE_DATA)
            if profile == 7:
                services.add(RESTRICTED_DATA)
            balance = {3: 12550, 5: -3525}.get(profile, 78000)
            self.profiles[f"demo-{profile}"] = BillingData(
                "Мотив Демо", balance, 0 if profile in {3, 4} else 5120,
                frozenset(services), profile == 1, (50000, "2026-11-28"),
            )
            self.operations[f"demo-{profile}"] = [Operation("2026-11-30", "Абонплата по тарифу", 45000)]

    def called(self, method: str, subscriber: str = "") -> None:
        with self.lock:
            self.calls.append((method, subscriber))
        sleep(self.delay)
        if method in self.failures:
            raise BillingUnavailable(method)

    def get_billing(self, subscriber):
        self.called("get_billing", subscriber)
        with self.lock:
            return self.profiles[subscriber]

    def get_tariff_status(self, subscriber):
        self.called("get_tariff_status", subscriber)
        return TariffStatus(45000, 3 if subscriber == "demo-3" else 0, "2026-12-10")

    def get_owner(self, subscriber):
        self.called("get_owner", subscriber)
        return Owner(f"Тестовый абонент {subscriber[-1]}", "Свердловская область")

    def get_detalization(self, subscriber, days):
        self.called("get_detalization", subscriber)
        with self.lock:
            return tuple(self.operations[subscriber])

    def search_kb(self, topic):
        self.called("search_kb")
        return {
            "modem": "Проверьте, что в настройках точки доступа выбран профиль МОТИВ, и перезапустите устройство.",
            "roaming": "Перед поездкой проверьте доступность роуминга в настройках приложения.",
            "apn": "Проверьте настройки точки доступа: выберите профиль МОТИВ и перезапустите телефон.",
            "allowlist": "/demo-info#allowlist",
            "captcha": "/demo-info#captcha",
        }.get(topic)

    def get_service_offer(self, subscriber, code, direction):
        self.called("get_service_offer", subscriber)
        with self.lock:
            return self._offer(subscriber, code, direction)

    def _offer(self, subscriber, code, direction):
        data = self.profiles[subscriber]
        service = SERVICES.get(code)
        if service is None or data.services is None:
            return None
        if direction == "deactivate":
            if code not in data.services:
                return None
            return replace(service, price=0, conditions="Услуга перестанет действовать. Отключение бесплатное.")
        if code in data.services or data.balance is None or data.balance < service.price:
            return None
        return service

    def check_service_available(self, subscriber, code, direction):
        self.called("check_service_available", subscriber)
        with self.lock:
            if self._offer(subscriber, code, direction) is None:
                raise ServiceRejected()
            challenge = uuid4().hex
            self.challenges[challenge] = (subscriber, code, direction)
            return challenge

    def _change(self, subscriber, code, challenge, sms, direction):
        method = f"{direction}_service"
        self.called(method, subscriber)
        with self.lock:
            if self.challenges.get(challenge) != (subscriber, code, direction):
                raise ServiceRejected()
            if sms != "431927":
                raise InvalidCode()
            data = self.profiles[subscriber]
            services = set(data.services or ())
            offer = self._offer(subscriber, code, direction)
            if offer is None:
                raise ServiceRejected()
            del self.challenges[challenge]
            if direction == "activate":
                services.add(code)
            else:
                services.remove(code)
            data_mb = data.data_mb
            if direction == "activate" and code == EXTRA_DATA and data_mb is not None:
                data_mb += 3072
            balance = data.balance
            if direction == "activate":
                balance -= offer.price
                if offer.price:
                    self.operations[subscriber].insert(0, Operation(
                        "2026-12-05", offer.name, offer.price, code,
                    ))
            self.profiles[subscriber] = replace(
                data, services=frozenset(services), data_mb=data_mb, balance=balance,
            )
        if method + ":after" in self.failures:
            raise BillingUnavailable(method)

    def activate_service(self, subscriber, code, challenge, sms):
        self._change(subscriber, code, challenge, sms, "activate")

    def deactivate_service(self, subscriber, code, challenge, sms):
        self._change(subscriber, code, challenge, sms, "deactivate")

    def payment_link(self, subscriber, amount):
        self.called("payment_link", subscriber)
        return "/demo-info#payment"

    def handoff_to_operator(self, subscriber, summary):
        self.called("handoff_to_operator", subscriber)
        return "demo-" + uuid4().hex[:8]
