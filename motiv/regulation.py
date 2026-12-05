"""Первая подтверждённая причина по регламенту МОТИВ."""

from dataclasses import dataclass

from .billing import BillingData, TariffStatus, MOBILE_DATA, RESTRICTED_DATA


@dataclass(frozen=True)
class Diagnosis:
    reason: int
    amount: int | None = None


class IncompleteBilling(Exception):
    pass


def required(value):
    if value is None:
        raise IncompleteBilling
    return value


def diagnose(billing: BillingData, tariff: TariffStatus | None = None) -> Diagnosis:
    if required(billing.allowlist):
        return Diagnosis(1)
    services = required(billing.services)
    if services & {2207, 2208}:
        return Diagnosis(2)
    if required(billing.data_mb) == 0:
        if tariff is None:
            raise IncompleteBilling
        if required(tariff.status) == 3:
            return Diagnosis(3, required(tariff.fee) - required(billing.balance) + 1)
        return Diagnosis(4)
    balance = required(billing.balance)
    if balance < 0:
        return Diagnosis(5, -balance + 1000)
    if MOBILE_DATA not in services:
        return Diagnosis(6)
    if RESTRICTED_DATA in services:
        return Diagnosis(7)
    return Diagnosis(8)


def rub(amount: int) -> str:
    sign = "−" if amount < 0 else ""
    whole, fraction = divmod(abs(amount), 100)
    return f"{sign}{whole:,}".replace(",", " ") + f",{fraction:02d} ₽"
