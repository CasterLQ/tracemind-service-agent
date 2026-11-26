"""Validate bounded objectives and source-bound dependency facts."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_QUOTE_LENGTH = 512
MAX_EVIDENCE_REFS = 5


class StrictModel(BaseModel):
    """Reject unknown properties and coercion in model decisions."""

    model_config = ConfigDict(extra="forbid", strict=True)


class EvidenceRef(StrictModel):
    """Bind an exact quotation to one authoritative source generation."""

    chunk_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    generation: str = Field(pattern=r"^[a-f0-9]{32}$")
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_LENGTH)


class Objective(StrictModel):
    """Carry one bounded goal through planning and checkpoints."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    question: str = Field(min_length=1, max_length=2000)
    depends_on: list[str] = Field(default_factory=list, max_length=2)
    status: Literal["pending", "ready", "satisfied", "blocked"] = "pending"
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=MAX_EVIDENCE_REFS)
    missing_items: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("question")
    @classmethod
    def nonblank(cls, value: str) -> str:
        """Reject empty planning queries before calling any retrieval tool."""
        if not value.strip():
            raise ValueError("Objective question cannot be blank")
        return value.strip()


class AdaptivePlan(StrictModel):
    """Limit graph size independently of model instructions."""

    objectives: list[Objective] = Field(min_length=1, max_length=3)


class NextAction(StrictModel):
    """Restrict proposed operations to the existing read-only registry."""

    name: Literal["search_knowledge", "read_chunk"]
    arguments: dict[str, str]


class EvidenceAssessment(StrictModel):
    """Separate evidence coverage, a follow-up action and user clarification."""

    objective_id: str = Field(max_length=16)
    satisfied: bool
    evidence_refs: list[EvidenceRef] = Field(default_factory=list, max_length=MAX_EVIDENCE_REFS)
    missing_items: list[str] = Field(default_factory=list, max_length=5)
    next_action: NextAction | None = None
    clarification: str | None = Field(default=None, min_length=1, max_length=300)
    conflict: bool = False


class Query(StrictModel):
    """Bound both corrective and dependency-based query generation."""

    query: str = Field(min_length=1, max_length=8000)

    @field_validator("query")
    @classmethod
    def nonblank(cls, value: str) -> str:
        """Reject empty corrective queries."""
        if not value.strip():
            raise ValueError("Query cannot be blank")
        return value.strip()


def validate_plan(plan: AdaptivePlan) -> AdaptivePlan:
    """Reject duplicate IDs, missing dependencies and dependency cycles."""
    by_id = {o.id: o for o in plan.objectives}
    if len(by_id) != len(plan.objectives):
        raise ValueError("Duplicate objective")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(oid: str) -> None:
        if oid not in by_id or oid in visiting:
            raise ValueError("Invalid objective dependency")
        if oid in visited:
            return
        visiting.add(oid)
        for dependency in by_id[oid].depends_on:
            visit(dependency)
        visiting.remove(oid)
        visited.add(oid)

    for oid in by_id:
        visit(oid)
    return plan


def ready_objectives(plan: AdaptivePlan) -> list[Objective]:
    """Schedule only goals whose dependencies have source-backed results."""
    satisfied = {
        o.id for o in plan.objectives if o.status == "satisfied" and o.evidence_refs
    }
    return [
        o
        for o in plan.objectives
        if o.status in {"pending", "ready"} and set(o.depends_on) <= satisfied
    ]


def apply_assessment(
    plan: AdaptivePlan, assessment: EvidenceAssessment
) -> AdaptivePlan:
    """Apply a decision after the caller has validated every quotation."""
    result = plan.model_copy(deep=True)
    objective = next(
        (o for o in result.objectives if o.id == assessment.objective_id), None
    )
    if objective is None:
        raise ValueError("Unknown objective")
    if assessment.satisfied and not assessment.evidence_refs:
        raise ValueError("Satisfied objective requires evidence")
    if any(len(item) > 300 for item in assessment.missing_items):
        raise ValueError("Oversized evidence gap")
    objective.status = "satisfied" if assessment.satisfied else "ready"
    objective.evidence_refs = assessment.evidence_refs
    objective.missing_items = assessment.missing_items
    return result
