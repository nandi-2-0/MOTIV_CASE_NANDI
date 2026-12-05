"""Правила и состояния предметной области. Версия демонстрационных правил — demo-v1."""

import re
from dataclasses import dataclass, replace
from enum import StrEnum


POLICY_VERSION = "demo-v1"


class Intent(StrEnum):
    UNKNOWN = "demo_unknown"
    BILLING = "demo_billing"
    UNLOCK = "demo_unlock"
    INTERNET = "demo_internet"
    DATA_EXHAUSTED = "demo_data_exhausted"
    BUY_DATA = "demo_buy_data"
    TARIFF = "demo_tariff"
    ATTACHMENT = "demo_attachment"
    OPERATOR = "demo_operator"


class Goal(StrEnum):
    INFO = "info"
    REFUND = "refund"
    UNLOCK = "unlock"
    OPERATOR = "operator"


class Decision(StrEnum):
    SELF = "self"
    CLARIFY = "clarify"
    HANDOFF = "handoff"


class Reason(StrEnum):
    REFUND_REVIEW = "refund_review"
    IDENTITY_CHECK = "identity_check"
    OPERATOR_REQUESTED = "operator_requested"
    INTENT_MISSING = "intent_missing"
    KNOWLEDGE_MISSING = "knowledge_missing"
    NEED_AREA = "need_area"
    NEED_SINCE = "need_since"
    NEED_VOICE = "need_voice"
    OUTAGE_CONFIRMED = "outage_confirmed"
    NO_CONFIRMED_CAUSE = "no_confirmed_cause"
    ATTACHMENT_REQUIRED = "attachment_required"
    FILE_EXTRACTED = "file_extracted"
    KNOWLEDGE_ANSWER = "knowledge_answer"
    TICKET_CREATED = "ticket_created"


@dataclass(frozen=True)
class Article:
    id: str
    intent: Intent
    title: str
    text: str
    answerable: bool = True


@dataclass(frozen=True)
class Hypothesis:
    intent: Intent
    goal: Goal = Goal.INFO
    area: str | None = None
    since: str | None = None
    voice_works: bool | None = None


@dataclass(frozen=True)
class DecisionResult:
    decision: Decision
    reason: Reason


@dataclass(frozen=True)
class PendingHandoff:
    id: str
    intent: Intent
    reason: Reason


@dataclass(frozen=True)
class Dialogue:
    intent: Intent = Intent.UNKNOWN
    area: str | None = None
    since: str | None = None
    voice_works: bool | None = None
    awaiting: Reason | None = None
    pending: PendingHandoff | None = None

    def consider(self, proposal: Hypothesis) -> "Dialogue":
        if proposal.intent != Intent.INTERNET:
            return Dialogue(intent=proposal.intent)
        previous = self if self.intent == Intent.INTERNET else Dialogue(intent=Intent.INTERNET)
        return replace(
            previous,
            area=proposal.area or previous.area,
            since=proposal.since or previous.since,
            voice_works=(
                previous.voice_works if proposal.voice_works is None else proposal.voice_works
            ),
            awaiting=None,
            pending=None,
        )

    def missing_diagnostic_fact(self) -> Reason | None:
        if not self.area:
            return Reason.NEED_AREA
        if not self.since:
            return Reason.NEED_SINCE
        if self.voice_works is None:
            return Reason.NEED_VOICE
        return None


def explicit_goal(text: str) -> Goal | None:
    """Защитный сигнал для известных формулировок. Полномочия проверяются отдельно."""
    normalized = text.casefold().replace("ё", "е")
    if re.search(r"разблок|(?:снят\w*|сним\w*|убра\w*)\s+блок", normalized):
        return Goal.UNLOCK
    if re.search(r"возврат|верн\w*\s+(?:мне\s+)?(?:деньг|сумм|списан)|деньги назад", normalized):
        return Goal.REFUND
    if re.search(r"(?:позов\w*|соедини\w*|переведи\w*)\s+(?:меня\s+|на\s+|с\s+)?оператор", normalized):
        return Goal.OPERATOR
    return None


def interpret(text: str, proposal: Hypothesis, previous: Dialogue) -> Hypothesis:
    goal = explicit_goal(text) or proposal.goal
    normalized = text.casefold().replace("ё", "е")
    if goal == Goal.INFO and re.search(r"\b(?:верни|верните|вернуть)\b", normalized) and (
        previous.intent == Intent.BILLING or "списа" in normalized
    ):
        goal = Goal.REFUND
    if goal != Goal.INFO:
        intent = {
            Goal.REFUND: Intent.BILLING,
            Goal.UNLOCK: Intent.UNLOCK,
            Goal.OPERATOR: Intent.OPERATOR,
        }[goal]
        return Hypothesis(intent, goal)
    if proposal.intent == Intent.UNKNOWN and previous.awaiting in {
        Reason.NEED_AREA, Reason.NEED_SINCE, Reason.NEED_VOICE,
    }:
        proposal = replace(proposal, intent=Intent.INTERNET)
    return replace(
        proposal,
        area=proposal.area if proposal.area and proposal.area.casefold() in text.casefold() else None,
        since=proposal.since if proposal.since and proposal.since.casefold() in text.casefold() else None,
    )


def decide(
    proposal: Hypothesis,
    dialogue: Dialogue,
    *,
    has_source: bool,
    has_attachment: bool,
    outage_confirmed: bool,
) -> DecisionResult:
    if proposal.goal == Goal.REFUND:
        return DecisionResult(Decision.HANDOFF, Reason.REFUND_REVIEW)
    if proposal.intent == Intent.UNLOCK or proposal.goal == Goal.UNLOCK:
        return DecisionResult(Decision.HANDOFF, Reason.IDENTITY_CHECK)
    if proposal.intent == Intent.OPERATOR or proposal.goal == Goal.OPERATOR:
        return DecisionResult(Decision.HANDOFF, Reason.OPERATOR_REQUESTED)
    if proposal.intent == Intent.UNKNOWN:
        reason = Reason.KNOWLEDGE_MISSING if has_attachment else Reason.INTENT_MISSING
        return DecisionResult(Decision.CLARIFY, reason)
    if proposal.intent == Intent.ATTACHMENT:
        if has_attachment:
            return DecisionResult(Decision.SELF, Reason.FILE_EXTRACTED)
        return DecisionResult(Decision.CLARIFY, Reason.ATTACHMENT_REQUIRED)
    if proposal.intent == Intent.INTERNET:
        if missing := dialogue.missing_diagnostic_fact():
            return DecisionResult(Decision.CLARIFY, missing)
        if outage_confirmed:
            return DecisionResult(Decision.SELF, Reason.OUTAGE_CONFIRMED)
        return DecisionResult(Decision.HANDOFF, Reason.NO_CONFIRMED_CAUSE)
    if has_source:
        return DecisionResult(Decision.SELF, Reason.KNOWLEDGE_ANSWER)
    return DecisionResult(Decision.HANDOFF, Reason.KNOWLEDGE_MISSING)


def allows_handoff_confirmation(pending: PendingHandoff | None, action_id: str) -> bool:
    """Демо предоставляет ровно одно изменение состояния — заявку оператору."""
    return pending is not None and pending.id == action_id and pending.reason in {
        Reason.REFUND_REVIEW, Reason.IDENTITY_CHECK, Reason.OPERATOR_REQUESTED,
        Reason.NO_CONFIRMED_CAUSE, Reason.KNOWLEDGE_MISSING,
    }
