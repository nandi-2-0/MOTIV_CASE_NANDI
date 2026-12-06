from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


ToolName = Literal[
    "balance", "tariff", "packs", "next_charge", "charges", "payments", "diagnose",
    "coverage", "debt", "service_options", "service_price", "activate", "deactivate",
    "kb", "refund", "operator", "service_declined", "number_block", "tariff_change", "capabilities",
]
Status = Literal["confirmed", "not_found", "incomplete", "ambiguous", "unavailable", "forbidden"]
Decision = Literal["self", "clarify", "handoff", "blocked", "off_topic"]
Reference = Annotated[str, Field(pattern=r"^[sop][1-9][0-9]{0,4}$")]
Money = Annotated[str, Field(pattern=r"^[0-9]{1,8}(\.[0-9]{1,2})?$")]
ShortText = Annotated[str, Field(min_length=1, max_length=180)]


class NoArgs(Schema):
    pass


class PacksArgs(Schema):
    units: list[Literal["ГБ", "Мин", "SMS"]] = Field(default_factory=list, max_length=3)


class DiagnoseArgs(Schema):
    allow_offers: bool = True


class PeriodArgs(Schema):
    start: date | None = None
    end: date | None = None
    amount: Money | None = None
    reference: Reference | None = None
    title: ShortText | None = None


class CoverageArgs(Schema):
    days: int | None = Field(default=None, ge=0, le=366)
    amount_only: bool = False


class ServiceArgs(Schema):
    names: list[ShortText] = Field(default_factory=list, max_length=4)
    references: list[Reference] = Field(default_factory=list, max_length=4)
    scope: Literal["active", "available", "all"] = "all"


class ActivateArgs(ServiceArgs):
    when: Literal["always", "data_exhausted"] = "always"


class KnowledgeArgs(Schema):
    query: ShortText


ARGUMENTS = {
    "packs": PacksArgs, "diagnose": DiagnoseArgs, "charges": PeriodArgs, "payments": PeriodArgs, "refund": PeriodArgs,
    "coverage": CoverageArgs, "service_options": ServiceArgs, "service_price": ServiceArgs,
    "activate": ActivateArgs, "deactivate": ServiceArgs, "kb": KnowledgeArgs,
}


class ToolCall(Schema):
    name: ToolName
    args: dict = Field(default_factory=dict, max_length=5)


class Draft(Schema):
    text: str = Field(min_length=1, max_length=1400)
    topic: str = Field(default="", max_length=180)
    open_question: str = Field(default="", max_length=160)
    constraints: list[ShortText] = Field(default_factory=list, max_length=4)


class Plan(Schema):
    decision: Decision
    tasks: list[ToolCall] = Field(default_factory=list, max_length=6)
    mixed_off_topic: bool = False
    response: Draft | None = None


@dataclass(frozen=True)
class Fact:
    field: str
    label: str
    value: str
    hint: str = ""
    required: bool = False
    card_only: bool = False
    standalone: bool = False


@dataclass(frozen=True)
class Entity:
    kind: Literal["s", "o", "p"]
    key: object
    label: str


@dataclass(frozen=True)
class ToolResult:
    status: Status
    facts: tuple[Fact, ...] = ()
    entities: tuple[Entity, ...] = ()
    presentation: object = None


@dataclass
class Dialogue:
    turns: list[dict] = field(default_factory=list)
    memory: dict = field(default_factory=dict)
    references: dict[str, Entity] = field(default_factory=dict)
    next_reference: int = 1

    def view(self):
        return {
            "recent": self.turns[-4:],
            "memory": self.memory,
            "references": {ref: {"kind": entity.kind, "label": entity.label}
                           for ref, entity in self.references.items()},
        }

    def remember(self, text, plan, tools, draft):
        observations = []
        for name, result in tools:
            if name == "service_declined" and result.status == "confirmed":
                self.memory["cancelled"] = True
            references = []
            for entity in result.entities:
                ref = next((ref for ref, existing in self.references.items()
                            if existing.kind == entity.kind and existing.key == entity.key), None)
                if ref is None:
                    ref = f"{entity.kind}{self.next_reference}"
                    self.next_reference += 1
                self.references.pop(ref, None)
                self.references[ref] = entity
                references.append(ref)
            observations.append({
                "task": name, "status": result.status,
                "fields": [fact.label for fact in result.facts],
                "references": references,
            })
        while len(self.references) > 24:
            self.references.pop(next(iter(self.references)))
        # Fact placeholders belong to one response. Retain their meaning for the next turn.
        assistant = draft.text if draft else ""
        for index, (_, result) in enumerate(tools, 1):
            for fact in result.facts:
                assistant = assistant.replace(f"{{{{t{index}.{fact.field}}}}}", f"⟨{fact.label}⟩")
        self.turns.append({
            "user": text[:520], "assistant": assistant[:600],
            "tools": observations, "decision": plan.decision,
        })
        self.turns[:] = self.turns[-6:]
        if draft:
            self.memory.update(topic=draft.topic, open_question=draft.open_question,
                               constraints=draft.constraints)
