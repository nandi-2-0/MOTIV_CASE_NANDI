"""Синтетические ответы стенда для локальной демонстрации."""

from datetime import date, timedelta

from .billing import EXTRA_DATA, MOBILE_DATA, RELOAD_TARIFF, RESTRICTED_DATA

DEMO_PASSWORD = "motiv2026"
MUSIC = 4571
ROAMING = 5


def _service(
    service_id: int,
    name: str,
    price: float,
    conditions: str,
    active: bool,
    *,
    period: str = "разово",
) -> dict:
    return {
        "id": service_id,
        "name": name,
        "price_rub": price,
        "period": period,
        "conditions": conditions,
        "is_active": active,
        "can_activate": not active,
        "can_deactivate": active,
    }


def fixture_profiles(today: date) -> dict[str, dict]:
    yesterday = today - timedelta(days=1)
    next_charge = today + timedelta(days=7)
    payment_day = today - timedelta(days=5)
    names = {
        MOBILE_DATA: "Мобильный интернет",
        RESTRICTED_DATA: "Доступный интернет",
        2207: "Период охлаждения SIM",
        2208: "Период охлаждения SIM",
        MUSIC: "Музыка без границ",
    }
    balances = {
        1: "133.54", 2: "244.65", 3: "256.99", 4: "875.61", 5: "-35.25",
        6: "142.27", 7: "705.98", 8: "587.41", 9: "-19.05", 10: "536.81", 11: "593.08",
    }
    additional_services = {2: 2207, 7: RESTRICTED_DATA, 10: 2208, 11: MUSIC}
    profiles = {}
    for index, balance in balances.items():
        number = f"90000000{index:02d}"
        active = {MOBILE_DATA} if index not in (6, 9) else set()
        if index in additional_services:
            active.add(additional_services[index])
        available = [
            _service(
                MOBILE_DATA, names[MOBILE_DATA], 0,
                "Открывает доступ к мобильному интернету.", MOBILE_DATA in active,
            ),
            _service(
                RESTRICTED_DATA, names[RESTRICTED_DATA], 0,
                "При включении доступны Госуслуги и ВКонтакте.", RESTRICTED_DATA in active,
            ),
            _service(
                EXTRA_DATA, "Пакет 3 ГБ", 230,
                "Пакет добавляется к текущему остатку мобильного интернета.", False,
            ),
            _service(
                RELOAD_TARIFF, "Досрочная перезагрузка тарифа", 450,
                "Пакеты тарифа обновляются сразу. Спишется абонентская плата.", False,
            ),
            _service(ROAMING, "Роуминг", 0, "Открывает доступ к связи в поездках.", False),
        ]
        if index == 11:
            available.append(_service(
                MUSIC, names[MUSIC], 49.90, "Доступ к музыкальному каталогу.", True, period="в неделю",
            ))
        operations = []
        if index == 11:
            operations.extend((
                {
                    "date": yesterday.isoformat(), "title": names[MUSIC],
                    "type": "fee", "price": 49.90, "service_id": MUSIC,
                },
                {"date": yesterday.isoformat(), "title": "Звонок", "type": "call", "price": 2.25},
            ))
        elif index != 3:
            operations.append({
                "date": yesterday.isoformat(), "title": "Абонплата по тарифу", "type": "fee", "price": 450,
            })
        profiles[number] = {
            "owner": {
                "msisdn": number, "full_name": f"Тестовый абонент {index}",
                "region": {"id": 66, "name": "Свердловская область"},
            },
            "billing": {
                "tariff": {"tariffPlan": {
                    "name": "Мотив Демо",
                    "lastChargeDate": (today - timedelta(days=23)).strftime("%d.%m.%Y"),
                    "nextChargeDate": next_charge.strftime("%d.%m.%Y"),
                }},
                "balance": [{"sum": balance}],
                "services": {
                    "service": [
                        {
                            "id": service_id, "fullName": names[service_id],
                            "startDate": payment_day.isoformat(), "is_blocked": False,
                        }
                        for service_id in sorted(active)
                    ],
                    "ownTariffService": [],
                },
                "resourcePack": [
                    {"unit_name": "Гб", "volume": 0 if index in (3, 4, 10) else 5.25, "nominal": 20},
                    {"unit_name": "Мин", "volume": 184, "nominal": 300},
                    {"unit_name": "SMS", "volume": 37, "nominal": 50},
                ],
                "payment": [{"date": payment_day.isoformat(), "sum": 500}],
            },
            "roaming": {
                "tariff": {"constructor": {"abon": "450.00"}},
                "charge_date": next_charge.isoformat(),
            },
            "detalization": {"categories": [], "operations": operations},
            "regional_restriction": index == 1,
            "available_services": available,
            "payment_limit": {"limit_rub": 15000, "topped_up_rub": 0, "left_rub": 15000},
        }
        if index == 3:
            profiles[number]["roaming"]["status_id"] = 3
    return profiles
