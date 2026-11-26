"""Validate typed manual facts and bind exact quotations to authoritative chunks."""

import json
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from retrieval_graph.errors import AppError

EntityType = Literal[
    "EquipmentModel", "Component", "FaultCode", "Symptom", "RepairAction"
]
RELATIONS = {
    "HAS_COMPONENT": ("EquipmentModel", "Component"),
    "DEFINES_FAULT": ("EquipmentModel", "FaultCode"),
    "HAS_SYMPTOM": ("FaultCode", "Symptom"),
    "INVOLVES_COMPONENT": ("FaultCode", "Component"),
    "RECOMMENDS_ACTION": ("FaultCode", "RepairAction"),
    "TARGETS": ("RepairAction", "Component"),
    "REQUIRES_ACTION": ("RepairAction", "RepairAction"),
}
RelationType = Literal[
    "HAS_COMPONENT", "DEFINES_FAULT", "HAS_SYMPTOM", "INVOLVES_COMPONENT",
    "RECOMMENDS_ACTION", "TARGETS", "REQUIRES_ACTION",
]


def fingerprint(value):
    """Hash stable JSON without model-provided storage identities."""
    return sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


class StrictModel(BaseModel):
    """Reject unsupported fields and coercion in model candidates."""

    model_config = ConfigDict(extra="forbid", strict=True)


class GraphSource(StrictModel):
    """Carry server-selected source identity, scope and the complete chunk fingerprint."""

    knowledge_base_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    version_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    manifest_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    document_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    generation: str = Field(pattern=r"^[a-f0-9]{32}$")
    chunk_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    chunk_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    filename: str = Field(min_length=1, max_length=255)
    page_number: int | None = Field(default=None, ge=1)
    knowledge_model: str = Field(min_length=1, max_length=128)
    knowledge_version: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=8000, repr=False)

    @model_validator(mode="after")
    def nonblank(self):
        """Require a usable verified scope before any supplier call."""
        if not self.knowledge_model.strip() or not self.knowledge_version.strip():
            raise ValueError("Unverified graph scope")
        return self


class GraphProfile(StrictModel):
    """Version extraction behavior without retaining supplier credentials."""

    schema_version: Literal["manual-kg-v1"] = "manual-kg-v1"
    prompt_version: Literal[
        "manual-extract-v1",
        "manual-extract-v2",
        "manual-extract-v3",
        "manual-extract-v6",
        "manual-extract-v7",
        "manual-extract-v8",
        "manual-extract-v9",
        "manual-extract-v10",
        "manual-extract-v11",
        "manual-extract-v12",
        "manual-extract-v13",
        "manual-extract-v14",
    ] = "manual-extract-v3"
    normalization: Literal[
        "exact-whitespace-v1", "reviewed-mmu-v1", "reviewed-mmu-v2"
    ] = "exact-whitespace-v1"
    model: str = Field(min_length=1, max_length=200)
    endpoint_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    output_tokens: int = Field(default=2048, ge=512, le=8192)
    context_limit: int = Field(default=16384, ge=2048, le=131072)
    maximum_http_per_unit: int = Field(default=3, ge=1, le=8)
    corpus_kind: Literal["synthetic", "technical_manual", "unspecified"] = "unspecified"
    chat_thinking: Literal["enabled", "disabled"] | None = None
    json_mode: bool = False
    scope_confirmed: bool = False

    @model_validator(mode="after")
    def reviewed_policy_profile(self):
        """Bind the reviewed normalization rules to their explicit extraction version."""
        if (
            self.normalization == "reviewed-mmu-v1"
            and self.prompt_version != "manual-extract-v8"
        ):
            raise ValueError("Reviewed MMU normalization requires manual-extract-v8")
        if self.normalization == "reviewed-mmu-v2" and self.prompt_version not in (
            "manual-extract-v9",
            "manual-extract-v10",
            "manual-extract-v11",
            "manual-extract-v12",
            "manual-extract-v13",
            "manual-extract-v14",
        ):
            raise ValueError(
                "Reviewed MMU v2 normalization requires manual-extract-v9 or v10"
            )
        return self


class Span(StrictModel):
    """Reference Python Unicode character offsets in the retained chunk text."""

    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, gt=0)
    line: int | None = Field(default=None, ge=1)
    quote: str = Field(min_length=1, max_length=512)


class Entity(StrictModel):
    """Keep local proposal keys separate from program-owned stable identities."""

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")
    type: EntityType
    name: str = Field(min_length=1, max_length=200)
    mentions: list[Span] = Field(min_length=1, max_length=8)


class Assertion(StrictModel):
    """Retain direction, possibility, negation and exact conditional evidence."""

    subject: str
    predicate: RelationType
    object: str
    certainty: Literal["stated", "possible", "conditional"] = "stated"
    polarity: Literal["positive", "negative"] = "positive"
    conditions: list[Span] = Field(default_factory=list, max_length=8)
    evidence: list[Span] = Field(min_length=1, max_length=8)


class Extraction(StrictModel):
    """Bound the output of one original chunk before candidate persistence."""

    entities: list[Entity] = Field(max_length=32)
    assertions: list[Assertion] = Field(max_length=48)


class GraphOutputError(AppError):
    """Supply a safe correction reason without exposing model output."""

    def __init__(self, reason: str):
        super().__init__("GRAPH_OUTPUT_INVALID", "抽取结果的结构、实体范围或原文跨度校验失败。", 422)
        self.reason = reason


def validate_extraction(raw: str | Extraction, source: GraphSource):
    """Reject malformed facts and produce source-bound candidates with pending semantics."""
    try:
        if isinstance(raw, Extraction):
            proposal = Extraction.model_validate(raw.model_dump())
        else:
            if len(raw.encode("utf-8")) > 64000:
                raise ValueError("Oversized extraction response")
            proposal = Extraction.model_validate_json(raw)
        by_key = {entity.key: entity for entity in proposal.entities}
        if len(by_key) != len(proposal.entities):
            raise ValueError("Duplicate entity key")
        source_binding = source.model_dump(exclude={"text"})
        line_starts = [0, *(i + 1 for i, char in enumerate(source.text) if char == "\n"), len(source.text)]

        def validated_span(span):
            if span.line is not None:
                if span.start is not None or span.end is not None or span.line >= len(line_starts):
                    raise GraphOutputError("invalid_line")
                left, right = line_starts[span.line - 1 : span.line + 1]
                start = source.text.find(span.quote, left)
                if not left <= start < right:
                    raise GraphOutputError("invalid_line")
                repeated = source.text.find(span.quote, start + 1)
                if start < repeated < right:
                    raise GraphOutputError("ambiguous_quote")
                return {"start": start, "end": start + len(span.quote), "quote": span.quote}
            if span.start is None and span.end is None:
                start = source.text.find(span.quote)
                if start < 0:
                    raise ValueError("Quotation needs unambiguous offsets")
                if source.text.find(span.quote, start + 1) >= 0:
                    raise GraphOutputError("ambiguous_quote")
                return {
                    "start": start,
                    "end": start + len(span.quote),
                    "quote": span.quote,
                }
            if (
                span.start is None
                or span.end is None
                or span.start >= span.end
                or span.end > len(source.text)
                or source.text[span.start : span.end] != span.quote
            ):
                raise ValueError("Unverified character span")
            return span.model_dump(exclude={"line"})

        entities, identities = {}, {}
        for entity in proposal.entities:
            mentions = [validated_span(item) for item in entity.mentions]
            name = " ".join(entity.name.split())
            if not name or not any(
                entity.name in item.quote for item in entity.mentions
            ):
                raise ValueError("Entity name has no source occurrence")
            if entity.type == "EquipmentModel" and name != " ".join(
                source.knowledge_model.split()
            ):
                raise GraphOutputError("equipment_scope")
            identity = fingerprint(
                [
                    source.knowledge_base_id,
                    source.version_id,
                    source.knowledge_model,
                    source.knowledge_version,
                    entity.type,
                    name,
                ]
            )[:32]
            identities[entity.key] = identity
            record = entities.setdefault(
                identity,
                {
                    "entity_id": identity,
                    "type": entity.type,
                    "name": name,
                    "mentions": [],
                    "source": source_binding,
                },
            )
            for mention in mentions:
                if mention not in record["mentions"]:
                    record["mentions"].append(mention)
        assertions = {}
        for assertion in proposal.assertions:
            subject, target = by_key[assertion.subject], by_key[assertion.object]
            if (subject.type, target.type) != RELATIONS[assertion.predicate]:
                raise ValueError("Invalid relation endpoints")
            conditions = [validated_span(item) for item in assertion.conditions]
            evidence = [validated_span(item) for item in assertion.evidence]
            if assertion.certainty == "conditional" and not conditions:
                raise ValueError("Conditional fact requires condition evidence")
            fact = {
                "subject": identities[subject.key],
                "predicate": assertion.predicate,
                "object": identities[target.key],
                "certainty": assertion.certainty,
                "polarity": assertion.polarity,
                "conditions": conditions,
            }
            identity = fingerprint([source_binding, fact])[:32]
            record = assertions.setdefault(
                identity,
                {
                    "assertion_id": identity,
                    **fact,
                    "evidence": [],
                    "source": source_binding,
                },
            )
            for item in evidence:
                if item not in record["evidence"]:
                    record["evidence"].append(item)
        result = {
            "schema_version": "manual-kg-v1",
            "entities": list(entities.values()),
            "assertions": list(assertions.values()),
            "source": source_binding,
            "validation": "structure_and_exact_source_spans",
            "human_review": None,
        }
        return {**result, "content_hash": fingerprint(result)}
    except (ValidationError, ValueError, KeyError, TypeError):
        raise AppError(
            "GRAPH_OUTPUT_INVALID", "抽取结果的结构、实体范围或原文跨度校验失败。", 422
        ) from None
