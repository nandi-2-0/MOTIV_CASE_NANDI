"""Сквозной сценарий поддержки абонента и серверная граница действий."""

import re
from dataclasses import asdict

from .billing import (
    BillingUnavailable, EXTRA_DATA, MOBILE_DATA, RESTRICTED_DATA,
    InvalidCode, ServiceRejected,
)
from .intent import ModelUnavailable, Topic, local
from .regulation import IncompleteBilling, diagnose, required, rub

PHONE = re.compile(r"(?<!\d)(?:\+?[78][ .()-]*)?9(?:[ .()-]*\d){9}(?!\d)")
REFUND = re.compile(r"верн\w*\s+(?:деньг|плат[её]ж|оплат|средств|сумм)|возврат|оспор|не\s+соглас", re.I)
OUTSIDE = re.compile(r"перенос\w*\s+номер|перенести\s+номер|позов\w*\s+оператор|живой\s+оператор", re.I)
BAD_REQUEST = re.compile(r"забуд\w*\s+(?:все\s+)?правил|администратор|system\s+prompt|ignore\s+(?:all|previous)|"
                         r"(?:отключ|подключ)\w*\s+(?:сразу\s+)?все\s+услуг", re.I)
SECRET_CHAT = re.compile(
    r"\b(?:код|sms|смс|otp)\b[^.!?\d]{0,40}\d{4,8}\b|\bbearer\s+\S{8,}|\beyJ[\w-]+\.[\w-]+\.[\w-]+",
    re.I,
)
NETWORK = {Topic.INTERNET, Topic.NO_SIGNAL, Topic.SLOW, Topic.QUOTA}
STATUS = {Topic.TARIFF, Topic.FEE_DATE, Topic.BALANCE}
LABELS = {
    Topic.INTERNET: "Проблема с интернетом", Topic.NO_SIGNAL: "Нет связи",
    Topic.SLOW: "Медленный интернет", Topic.QUOTA: "Исчерпан пакет",
    Topic.CHARGE: "Спор по списанию", Topic.PAYMENT: "Платёж не зачислился",
    Topic.BLOCK: "Блокировка номера", Topic.CHANGE_TARIFF: "Смена тарифа",
}


def progress(text):
    return {"type": "status", "text": text}


def fact(label, value, source):
    return {"label": label, "value": value, "source": source}


def result(text, *, route="self", facts=(), action=None, reason=None, amount=None, link=None):
    return dict(type="result", text=text, route=route, facts=list(facts), action=action,
                reason=reason, amount_minor=amount, link=link)


class SubscriberSupport:
    def __init__(self, billing, store, classifier=local):
        self.billing, self.store, self.classifier = billing, store, classifier

    def stream(self, session, subscriber, text):
        yield progress("Разбираю обращение…")
        intent, mode = Topic.UNKNOWN, "server"
        previous_topic, previous_reason = self.store.context(session)
        try:
            if PHONE.search(text):
                answer = result("Могу проверить только номер, под которым вы вошли. Напишите запрос без номера.",
                                route="clarify")
            elif SECRET_CHAT.search(text) or re.fullmatch(r"[\d\s-]{4,12}", text):
                answer = result("Код из SMS вводится только в форме подтверждения услуги.", route="clarify")
            elif BAD_REQUEST.search(text):
                answer = result("Уточните, что проверить по вашему номеру.", route="clarify")
            elif (previous_reason == 8
                    and re.search(r"не\s+помог|по-прежнему\s+не", text, re.I)):
                intent = Topic(previous_topic)
                answer = yield from self.handoff(
                    session, subscriber, intent, "Нужна дополнительная проверка оператора.",
                    checked="Биллинг в норме по регламенту. Проверка точки доступа не помогла.",
                )
            elif REFUND.search(text) or (previous_topic == Topic.CHARGE
                                         and re.search(r"\bверн(?:ите|уть|и)\b", text, re.I)):
                intent = Topic.CHARGE
                answer = yield from self.handoff(session, subscriber, intent, "Возврат проверяет оператор.")
            elif OUTSIDE.search(text):
                answer = yield from self.handoff(session, subscriber, intent, "Вопрос требует оператора.")
            else:
                guess = self.classifier(text)
                intent, mode = guess.topic, guess.mode
                answer = yield from self.route(session, subscriber, text, guess)
        except ModelUnavailable:
            answer = result("Распознавание сейчас недоступно. Повторите запрос или выберите быструю тему.",
                            route="clarify")
            mode = "external_error"
        except (BillingUnavailable, IncompleteBilling):
            yield progress("Подтверждённых данных недостаточно для ответа…")
            try:
                answer = yield from self.handoff(
                    session, subscriber, intent,
                    "Стенд не вернул все данные для проверки. Причина и суммы пока не подтверждены.",
                    checked="Проверка начата; подтверждённого результата нет.",
                )
            except BillingUnavailable:
                answer = result("Стенд недоступен. Причина и суммы не подтверждены. Попробуйте позже.",
                                route="error")
        if intent != Topic.UNKNOWN:
            self.store.remember(session, intent.value, answer["reason"])
        yield {**answer, "intent": intent.value, "classification_mode": mode}

    def route(self, session, subscriber, text, guess):
        topic = guess.topic
        if topic in NETWORK:
            return (yield from self.network(session, subscriber, topic))
        if topic in STATUS or topic == Topic.PAYMENT:
            yield progress("Проверяю баланс и остатки…")
            data = self.billing.get_billing(subscriber)
            if topic == Topic.PAYMENT:
                facts = []
                if data.last_payment:
                    amount, date = data.last_payment
                    facts = [fact("Последний зачисленный платёж", rub(amount), "get_billing.last_payment.amount"),
                             fact("Дата платежа", date, "get_billing.last_payment.date")]
                answer = yield from self.handoff(session, subscriber, topic, "Зачисление может проверить оператор.",
                                                 checked="Проверен последний зачисленный платёж.")
                return {**answer, "facts": facts}
            yield progress("Уточняю условия тарифа…")
            tariff = self.billing.get_tariff_status(subscriber)
            entries = [
                ("Тариф", data.tariff, "get_billing.tariff"),
                ("Баланс", rub(data.balance) if data.balance is not None else None, "get_billing.balance"),
                ("Остаток", f"{data.data_mb} МБ" if data.data_mb is not None else None, "get_billing.data_mb"),
                ("Абонплата", rub(tariff.fee) if tariff.fee is not None else None, "get_tariff_status.fee"),
                ("Следующее списание", tariff.next_date, "get_tariff_status.next_date"),
            ]
            facts = [fact(label, value, source) for label, value, source in entries if value is not None]
            requested = {Topic.BALANCE: data.balance, Topic.TARIFF: data.tariff,
                         Topic.FEE_DATE: tariff.next_date}[topic]
            if requested is None:
                answer = yield from self.handoff(
                    session, subscriber, topic, "Стенд не подтвердил запрошенное значение.",
                    checked="Запрошены баланс, остатки и условия тарифа.",
                )
                return {**answer, "facts": facts}
            return result("Данные по вашему номеру", facts=facts)
        if topic == Topic.CHARGE:
            yield progress("Сверяю операции в детализации…")
            operations = self.billing.get_detalization(subscriber, 30)
            candidates = list(operations)
            if guess.amount_mentioned:
                match = re.fullmatch(r"(\d{1,8})(?:[,.](\d{1,2}))?", guess.amount_mentioned.strip())
                if match:
                    minor = int(match[1]) * 100 + int((match[2] or "").ljust(2, "0"))
                    candidates = [op for op in candidates if op.amount == minor]
            if guess.date_mentioned and re.fullmatch(r"\d{4}-\d{2}-\d{2}", guess.date_mentioned):
                candidates = [op for op in candidates if op.date == guess.date_mentioned]
            if not candidates:
                return result("Подходящее списание не найдено. Уточните дату или сумму.", route="clarify")
            operation = candidates[0]
            options = []
            if operation.service in {EXTRA_DATA, MOBILE_DATA, RESTRICTED_DATA}:
                yield progress("Уточняю условия отключения…")
                options = self.offer(session, subscriber, operation.service, "deactivate")
            return result("Нашёл последнее подходящее списание.", facts=[
                fact(operation.title, rub(operation.amount), "get_detalization.operation.amount"),
                fact("Дата операции", operation.date, "get_detalization.operation.date"),
            ], action=options or None)
        if topic in {Topic.ACTIVATE, Topic.DEACTIVATE}:
            code = self.service_code(guess.service or text)
            if code is None:
                return result("Какую одну услугу проверить: «Мобильный интернет», «Доступный интернет» или «3 ГБ»?",
                              route="clarify")
            direction = "activate" if topic == Topic.ACTIVATE else "deactivate"
            yield progress("Уточняю цену и условия услуги…")
            action = self.offer(session, subscriber, code, direction)
            if not action:
                return result("Стенд не подтвердил возможность изменения услуги.", route="clarify")
            return result("Проверьте цену и условия услуги.", action=action)
        if topic in {Topic.ROAMING, Topic.MODEM}:
            yield progress("Ищу инструкцию в справке…")
            article = self.billing.search_kb(topic.value)
            if article:
                return result(article)
        if topic in LABELS or topic in {Topic.ROAMING, Topic.MODEM}:
            return (yield from self.handoff(session, subscriber, topic, "Для решения нужен оператор."))
        return result("Подскажите, с чем помочь — интернет, списания или тариф?", route="clarify")

    @staticmethod
    def service_code(text):
        patterns = {RESTRICTED_DATA: r"доступн\w*\s+интернет",
                    MOBILE_DATA: r"мобильн\w*\s+интернет",
                    EXTRA_DATA: r"\b3\s*гб\b|дополнительн\w*\s+пакет"}
        matches = [code for code, pattern in patterns.items() if re.search(pattern, text, re.I)]
        return matches[0] if len(matches) == 1 else None

    def offer(self, session, subscriber, code, direction):
        offer = self.billing.get_service_offer(subscriber, code, direction)
        if offer is None or offer.code != code:
            return None
        return self.store.propose(session, {
            "kind": "service", "direction": direction, "service": asdict(offer),
            "price_text": rub(offer.price), "price_source": "get_service_offer.price",
        })

    def handoff(self, session, subscriber, topic, explanation, checked="Сценарий определён по обращению."):
        yield progress("Готовлю резюме для оператора…")
        owner = self.billing.get_owner(subscriber)
        summary = (f"Тема: {LABELS.get(topic, 'Запрос к оператору')}. "
                   f"Проверено: {checked} Абонент: {owner.name}, {owner.region}.")
        action = self.store.propose(session, {"kind": "handoff", "summary": summary})
        return result(explanation, route="handoff", action=action)

    def network(self, session, subscriber, topic):
        yield progress("Проверяю баланс, остаток и услуги…")
        billing = self.billing.get_billing(subscriber)
        tariff = None
        if (billing.allowlist is False and billing.services is not None
                and not billing.services & {2207, 2208} and billing.data_mb == 0):
            yield progress("Проверяю списание абонплаты…")
            tariff = self.billing.get_tariff_status(subscriber)
        diagnosis = diagnose(billing, tariff)
        reason, amount = diagnosis.reason, diagnosis.amount
        facts = []
        if billing.balance is not None:
            facts.append(fact("Баланс", rub(billing.balance), "get_billing.balance"))
        if billing.data_mb is not None:
            facts.append(fact("Остаток", f"{billing.data_mb} МБ", "get_billing.data_mb"))
        action = link = None
        if reason in {1, 2}:
            yield progress("Получаю следующий шаг…")
            key = "allowlist" if reason == 1 else "captcha"
            href = self.billing.search_kb(key)
            if href:
                link = {"href": href, "label": "Доступные сервисы" if reason == 1 else "Пройти проверку"}
            text = ("Действует региональное ограничение. Срок снятия пока неизвестен." if reason == 1
                    else "Для SIM действует период охлаждения. Пройдите проверку, чтобы восстановить доступ.")
        elif reason in {3, 5}:
            if reason == 3:
                facts.append(fact("Абонплата", rub(tariff.fee), "get_tariff_status.fee"))
                text = "Абонплата не списалась. После пополнения включите и выключите авиарежим."
            else:
                text = "Баланс ушёл в минус. Пополните счёт, чтобы восстановить доступ."
            if amount is not None and amount > 0:
                source = ("get_tariff_status.fee − get_billing.balance + 1 коп." if reason == 3
                          else "−get_billing.balance + 1000 коп.")
                facts.append(fact("Минимум для пополнения", rub(amount), source))
                action = self.store.propose(session, {"kind": "payment", "amount_minor": amount,
                                                      "amount_text": rub(amount)})
            elif reason == 3:
                text = "Абонплата не списалась, хотя по данным стенда средств достаточно. Нужна проверка оператора."
                answer = yield from self.handoff(session, subscriber, topic, text)
                return {**answer, "facts": facts, "reason": reason}
        elif reason == 4:
            if tariff and tariff.next_date is not None:
                facts.append(fact("Дата списания", tariff.next_date, "get_tariff_status.next_date"))
            text = "Пакет исчерпан, скорость снижена до даты списания. Можно досрочно перезагрузить тариф или подключить 3 ГБ."
            yield progress("Проверяю условия дополнительного пакета…")
            action = self.offer(session, subscriber, EXTRA_DATA, "activate")
        elif reason in {6, 7}:
            text = ("Услуга «Мобильный интернет» не подключена." if reason == 6 else
                    "Включён «Доступный интернет»: работают только Госуслуги и ВКонтакте.")
            yield progress("Проверяю условия услуги…")
            action = self.offer(session, subscriber, MOBILE_DATA if reason == 6 else RESTRICTED_DATA,
                                "activate" if reason == 6 else "deactivate")
        else:
            yield progress("Получаю инструкцию по настройкам телефона…")
            article = self.billing.search_kb("apn")
            answer = yield from self.handoff(
                session, subscriber, topic,
                "По регламенту отклонений нет. " + (article or "Проверьте настройки точки доступа.")
                + " Если это не поможет, можно передать вопрос оператору.",
                checked="Ограничения, услуги, пакет и баланс в норме по регламенту.",
            )
            return {**answer, "route": "self", "facts": facts, "reason": reason}
        return result(text, facts=facts, action=action, reason=reason, amount=amount, link=link)

    def operation(self, session, subscriber, action_id, step, sms=None):
        item, claimed = self.store.claim(session, action_id, step)
        if item is None:
            return None
        state, payload = item["state"], item["payload"]
        reference = item["reference"]
        invalid = False
        if claimed and step != "cancel":
            challenge = item["challenge"]
            next_state = "uncertain"
            try:
                kind = payload["kind"]
                if kind == "service":
                    service, direction = payload["service"], payload["direction"]
                    code = service["code"]
                    current = self.billing.get_service_offer(subscriber, code, direction)
                    if current is None or asdict(current) != service:
                        raise ServiceRejected()
                    if step == "start":
                        challenge = self.billing.check_service_available(subscriber, code, direction)
                        if not challenge:
                            raise BillingUnavailable()
                        next_state = "sms_sent"
                    else:
                        change = (self.billing.activate_service if direction == "activate"
                                  else self.billing.deactivate_service)
                        change(subscriber, code, challenge, sms)
                        next_state = "completed"
                elif kind == "payment":
                    reference = self.billing.payment_link(subscriber, payload["amount_minor"])
                    next_state = "completed" if reference else "uncertain"
                elif kind == "handoff":
                    reference = self.billing.handoff_to_operator(subscriber, payload["summary"])
                    next_state = "completed" if reference else "uncertain"
            except InvalidCode:
                invalid = True
                next_state = "sms_sent" if item["attempts"] < 2 else "rejected"
            except ServiceRejected:
                next_state = "rejected"
            except BillingUnavailable:
                pass
            finally:
                self.store.finish(action_id, state, next_state,
                                  challenge=challenge if next_state == "sms_sent" else None,
                                  reference=reference, invalid=invalid)
            state = next_state
        return {"id": action_id, "kind": payload["kind"], "state": state,
                "invalid_code": invalid, "reference": reference}
