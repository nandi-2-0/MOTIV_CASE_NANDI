"""Сценарий обработки сообщения и контракты внешних зависимостей."""

import logging
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import uuid4

from .domain import (
    POLICY_VERSION, Article, Decision, Dialogue, Hypothesis, Intent, PendingHandoff, Reason,
    allows_handoff_confirmation, decide, interpret,
)
from .knowledge import Retrieval


logger = logging.getLogger(__name__)


class ProviderError(Exception):
    pass


class MissingSession(Exception):
    pass


class MissingAttachment(Exception):
    pass


class TurnConflict(Exception):
    pass


class ActionDenied(Exception):
    pass


@dataclass(frozen=True)
class ExtractedPart:
    location: int
    text: str | None = None
    fields: dict[str, str | None] | None = None


@dataclass(frozen=True)
class Attachment:
    id: str
    filename: str
    format: str
    location_kind: str
    parts: tuple[ExtractedPart, ...]


@dataclass(frozen=True)
class TurnInput:
    text: str
    attachment_ids: tuple[str, ...] = ()
    confirm_action_id: str | None = None


@dataclass(frozen=True)
class ActionResult:
    id: str
    kind: str
    status: str
    ticket_id: str | None = None


@dataclass(frozen=True)
class Reply:
    text: str
    intent: Intent
    decision: Decision
    reason: Reason
    source_ids: tuple[str, ...] = ()
    action: ActionResult | None = None
    attachments: tuple[Attachment, ...] = ()
    policy_version: str = POLICY_VERSION


@dataclass(frozen=True)
class Snapshot:
    version: int
    dialogue: Dialogue
    history: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Outage:
    id: str
    area: str


@dataclass(frozen=True)
class Evidence:
    hypothesis: Hypothesis | None = None
    observed_outage: Outage | None = None
    knowledge_revision: str | None = None
    retrieved_source_ids: tuple[str, ...] = ()
    graph_relations: tuple[dict, ...] = ()
    answer_mode: str | None = None


class IntentModel(Protocol):
    def infer(self, text: str, state: Snapshot, attachments: tuple[Attachment, ...]) -> Hypothesis: ...


class Knowledge(Protocol):
    def get(self, source_id: str) -> Article | None: ...
    def search(self, intent: Intent, query: str) -> Retrieval: ...


@dataclass(frozen=True)
class GroundedAnswer:
    text: str
    source_ids: tuple[str, ...]


class AnswerModel(Protocol):
    def answer(self, query: str, retrieval: Retrieval) -> GroundedAnswer: ...


class Diagnostics(Protocol):
    def active_outage(self, reported_area: str) -> Outage | None: ...


class TurnStore(Protocol):
    def replay(self, session_id: str, key: str, request: TurnInput) -> Reply | None: ...
    def load(self, session_id: str) -> Snapshot: ...
    def attachments(self, session_id: str, ids: tuple[str, ...]) -> tuple[Attachment, ...]: ...
    def commit(
        self, session_id: str, version: int, key: str, request: TurnInput,
        dialogue: Dialogue, reply: Reply, evidence: Evidence,
    ) -> Reply: ...


QUESTIONS = {
    Reason.INTENT_MISSING: "Уточните, с чем помочь: со списанием, тарифом, интернетом или вложением?",
    Reason.KNOWLEDGE_MISSING: "В доступной базе знаний нет подтверждённого ответа. Уточните, что нужно проверить.",
    Reason.NEED_AREA: "В каком городе или районе возникла проблема с мобильным интернетом?",
    Reason.NEED_SINCE: "Когда началась проблема с интернетом?",
    Reason.NEED_VOICE: "В этом месте работают обычные голосовые звонки?",
    Reason.ATTACHMENT_REQUIRED: "Прикрепите файл, из которого нужно извлечь данные.",
}
HANDOFF_TEXT = {
    Reason.REFUND_REVIEW: "Совпадение сумм само по себе не подтверждает дубль. "
                          "Оператор может проверить назначение операций и основания для возврата.",
    Reason.IDENTITY_CHECK: "Для восстановления доступа оператору нужно проверить личность владельца.",
    Reason.OPERATOR_REQUESTED: "Могу зарегистрировать обращение для оператора.",
    Reason.NO_CONFIRMED_CAUSE: "По доступным данным причина проблемы не подтверждается.",
    Reason.KNOWLEDGE_MISSING: "В доступной базе знаний нет подтверждённого ответа.",
}
HANDOFF_SOURCE = {
    Reason.REFUND_REVIEW: "demo-refund",
    Reason.IDENTITY_CHECK: "demo-identity",
}


class SupportAgent:
    def __init__(
        self, store: TurnStore, model: IntentModel, knowledge: Knowledge, diagnostics: Diagnostics,
        answer_model: AnswerModel | None = None,
    ):
        self.store = store
        self.model = model
        self.knowledge = knowledge
        self.diagnostics = diagnostics
        self.answer_model = answer_model

    def handle(self, session_id: str, key: str, request: TurnInput) -> Reply:
        previous = self.store.replay(session_id, key, request)
        if previous is not None:
            return previous
        snapshot = self.store.load(session_id)
        if request.confirm_action_id is not None:
            try:
                dialogue, reply = self.confirm_handoff(snapshot.dialogue, request.confirm_action_id)
            except ActionDenied:
                replay = self.store.replay(session_id, key, request)
                if replay is not None:
                    return replay
                raise
            evidence = Evidence()
        else:
            attachments = self.store.attachments(session_id, request.attachment_ids)
            hypothesis = self.model.infer(request.text, snapshot, attachments)
            proposal = interpret(request.text, hypothesis, snapshot.dialogue)
            dialogue = snapshot.dialogue.consider(proposal)
            outage = None
            if dialogue.intent == Intent.INTERNET and not dialogue.missing_diagnostic_fact():
                outage = self.diagnostics.active_outage(dialogue.area or "")
            retrieval = self.knowledge.search(proposal.intent, request.text)
            dialogue, reply = self.plan(proposal, dialogue, attachments, outage, retrieval)
            answer_mode = None
            if reply.reason == Reason.KNOWLEDGE_ANSWER:
                answer, answer_mode = self.answer(request.text, retrieval)
                reply = replace(reply, text=answer.text, source_ids=answer.source_ids)
            evidence = Evidence(
                hypothesis=hypothesis,
                observed_outage=outage,
                knowledge_revision=retrieval.revision,
                retrieved_source_ids=tuple(source.id for source in retrieval.sources),
                graph_relations=tuple(edge.model_dump(mode="json") for edge in retrieval.relations),
                answer_mode=answer_mode,
            )
        return self.store.commit(session_id, snapshot.version, key, request, dialogue, reply, evidence)

    def plan(
        self, proposal: Hypothesis, dialogue: Dialogue, attachments: tuple[Attachment, ...],
        outage: Outage | None, retrieval: Retrieval,
    ) -> tuple[Dialogue, Reply]:
        result = decide(
            proposal, dialogue, has_source=bool(retrieval.sources),
            has_attachment=bool(attachments), outage_confirmed=outage is not None,
        )
        answer = Reply("", proposal.intent, result.decision, result.reason, attachments=attachments)
        if result.decision == Decision.CLARIFY:
            return replace(dialogue, awaiting=result.reason), replace(answer, text=QUESTIONS[result.reason])
        if result.decision == Decision.HANDOFF:
            pending = PendingHandoff(uuid4().hex, proposal.intent, result.reason)
            action = ActionResult(pending.id, "create_handoff", "proposed")
            source = self.knowledge.get(HANDOFF_SOURCE.get(result.reason, ""))
            return replace(dialogue, pending=pending), replace(
                answer, action=action,
                text=f"{HANDOFF_TEXT[result.reason]} Подтвердите передачу обращения.",
                source_ids=(source.id,) if source else (),
            )
        if outage is not None:
            return dialogue, replace(answer, text=(
                f"По данным демодиагностики в районе «{outage.area}» есть активный сбой мобильного интернета."
            ), source_ids=(outage.id,))
        if result.reason == Reason.FILE_EXTRACTED:
            return dialogue, replace(answer, text="Данные извлечены. Результат доступен во вложениях ответа.")
        return dialogue, answer

    def answer(self, query: str, retrieval: Retrieval) -> tuple[GroundedAnswer, str]:
        source_ids = tuple(source.id for source in retrieval.sources)
        if self.answer_model is not None:
            try:
                answer = self.answer_model.answer(query, retrieval)
                if (source_ids[0] not in answer.source_ids
                        or not set(answer.source_ids) <= set(source_ids)):
                    raise ProviderError("Ответ ссылается на неподтверждённые источники")
                return answer, "generated"
            except ProviderError:
                logger.warning("Подтверждённый ответ модели недоступен, использованы фрагменты базы знаний")
        return GroundedAnswer(
            "\n\n".join(source.text for source in retrieval.sources), source_ids,
        ), "extractive"

    @staticmethod
    def confirm_handoff(dialogue: Dialogue, action_id: str) -> tuple[Dialogue, Reply]:
        pending = dialogue.pending
        if pending is None or not allows_handoff_confirmation(pending, action_id):
            raise ActionDenied("Нет доступного действия с таким ID")
        ticket_id = f"demo-ticket-{uuid4().hex}"
        # Адаптер сохраняет заявку, ход и результат в одной транзакции.
        return replace(dialogue, pending=None), Reply(
            f"В демосистеме зарегистрировано обращение {ticket_id}.",
            pending.intent, Decision.HANDOFF, Reason.TICKET_CREATED,
            action=ActionResult(pending.id, "create_handoff", "executed", ticket_id),
        )
