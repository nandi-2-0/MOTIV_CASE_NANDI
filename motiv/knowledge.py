"""Поиск источников через предметный граф знаний."""

import hashlib
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .domain import Article, Intent


DEFAULT_SNAPSHOT = Path(__file__).with_name("knowledge.demo.json")
MAX_HOPS = 2
MAX_SOURCES = 5


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class SourceRecord(Record):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    intent: Intent
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=2000)
    answerable: bool = True


class Entity(Record):
    id: str = Field(min_length=1)
    kind: Literal["tariff", "service", "condition", "procedure"]
    aliases: tuple[str, ...] = Field(min_length=1)
    source_ids: tuple[str, ...] = Field(min_length=1)


class Relation(Record):
    origin: str
    target: str
    kind: Literal["see_also", "has_condition", "has_service", "has_procedure"]
    source_ids: tuple[str, ...] = Field(min_length=1)


class GraphSnapshot(Record):
    version: str = Field(min_length=1)
    sources: tuple[SourceRecord, ...] = Field(min_length=1)
    entities: tuple[Entity, ...] = Field(min_length=1)
    relations: tuple[Relation, ...]


@dataclass(frozen=True)
class Retrieval:
    revision: str
    sources: tuple[Article, ...]
    relations: tuple[Relation, ...] = ()


def tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[^\W_]+", text.casefold().replace("ё", "е")))


def has_alias(query: tuple[str, ...], aliases: tuple[tuple[str, ...], ...]) -> bool:
    # Алиасы задаются в форме префиксов, чтобы поддерживать склонения.
    return any(
        all(token.startswith(prefix) for token, prefix in zip(query[start:], alias))
        for alias in aliases
        for start in range(len(query) - len(alias) + 1)
    )


class GraphKnowledge:
    def __init__(self, path: Path = DEFAULT_SNAPSHOT):
        raw = path.read_bytes()
        snapshot = GraphSnapshot.model_validate_json(raw)
        self.revision = f"{snapshot.version}:{hashlib.sha256(raw).hexdigest()}"
        self._sources = {source.id: Article(**source.model_dump()) for source in snapshot.sources}
        self._entities = {entity.id: entity for entity in snapshot.entities}
        if len(self._sources) != len(snapshot.sources) or len(self._entities) != len(snapshot.entities):
            raise ValueError("ID источников и сущностей должны быть уникальными")
        self._aliases = {}
        self._by_intent = defaultdict(list)
        self._entity_ids_by_source = defaultdict(list)
        self._terms = {
            source.id: set(tokens(f"{source.title} {source.text}"))
            for source in self._sources.values()
        }
        for source in self._sources.values():
            if source.answerable:
                self._by_intent[source.intent].append(source)
        for entity in snapshot.entities:
            aliases = tuple(tokens(alias) for alias in entity.aliases)
            if not all(aliases) or not set(entity.source_ids) <= self._sources.keys():
                raise ValueError(f"Некорректные алиасы или источники сущности {entity.id}")
            self._aliases[entity.id] = aliases
            for source_id in entity.source_ids:
                self._entity_ids_by_source[source_id].append(entity.id)
        self._edges = defaultdict(list)
        seen = set()
        for edge in snapshot.relations:
            key = (edge.origin, edge.target, edge.kind)
            if (edge.origin == edge.target or key in seen
                    or not {edge.origin, edge.target} <= self._entities.keys()
                    or not set(edge.source_ids) <= self._sources.keys()):
                raise ValueError(f"Некорректная связь {edge.origin} → {edge.target}")
            seen.add(key)
            self._edges[edge.origin].append(edge)
            self._edges[edge.target].append(edge)

    def get(self, source_id: str) -> Article | None:
        return self._sources.get(source_id)

    def search(self, intent: Intent, query: str) -> Retrieval:
        query_tokens = tokens(query)
        terms = set(query_tokens)
        candidates = sorted(self._by_intent.get(intent, ()), key=lambda source: (
            -sum(has_alias(query_tokens, self._aliases[node])
                 for node in self._entity_ids_by_source[source.id]),
            -len(terms & self._terms[source.id]), source.id,
        ))
        if not candidates:
            return Retrieval(self.revision, ())
        primary = candidates[0]
        roots = self._entity_ids_by_source[primary.id]
        paths = {root: () for root in roots}
        queue = deque(roots)
        while queue:
            node = queue.popleft()
            path = paths[node]
            if len(path) == MAX_HOPS:
                continue
            for edge in self._edges[node]:
                if not all(self._sources[key].answerable for key in edge.source_ids):
                    continue
                target = edge.target if node == edge.origin else edge.origin
                if target not in paths:
                    paths[target] = (*path, edge)
                    queue.append(target)
        sources = {primary.id: primary}
        relations = {}
        for node, path in paths.items():
            if not path or not has_alias(query_tokens, self._aliases[node]):
                continue
            for source_id in self._entities[node].source_ids:
                source = self._sources[source_id]
                if not source.answerable or source_id in sources:
                    continue
                evidence_ids = dict.fromkeys((source_id, *(key for edge in path for key in edge.source_ids)))
                if len(sources.keys() | evidence_ids.keys()) > MAX_SOURCES:
                    continue
                sources.update((key, self._sources[key]) for key in evidence_ids)
                relations.update((edge, None) for edge in path)
        return Retrieval(self.revision, tuple(sources.values()), tuple(relations))
