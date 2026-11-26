"""Accept bounded read-only graph requests without client-owned SQL or source locators."""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from retrieval_graph.contracts.knowledge_graph import (
    RELATIONS,
    EntityType,
    RelationType,
    StrictModel,
)

MAX_SNAPSHOT_ENTITIES = 8192
MAX_SNAPSHOT_ASSERTIONS = 12288


class GraphScope(StrictModel):
    """Pin a single immutable graph and an exact equipment/manual scope."""

    snapshot_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    knowledge_model: str = Field(min_length=1, max_length=128)
    knowledge_version: str = Field(min_length=1, max_length=64)

    @field_validator("knowledge_model", "knowledge_version")
    @classmethod
    def nonblank(cls, value):
        """Reject blank selectors without silently rewriting scope identities."""
        if not value.strip():
            raise ValueError("Graph scope must be nonblank")
        return value


class GraphQueryInput(GraphScope):
    """Locate a seed and traverse at most two hops within explicit output limits."""

    entity_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    entity_name: str | None = Field(default=None, min_length=1, max_length=200)
    entity_type: EntityType | None = None
    direction: Literal["out", "in", "both"] = "both"
    predicates: list[RelationType] = Field(
        default_factory=lambda: list(RELATIONS), min_length=1, max_length=7
    )
    max_hops: int = Field(default=2, ge=1, le=2)
    max_nodes: int = Field(default=100, ge=1, le=100)
    max_assertions: int = Field(default=200, ge=1, le=200)
    max_paths: int = Field(default=200, ge=1, le=200)

    @model_validator(mode="after")
    def seed_selector(self):
        """Require one unambiguous selector shape before any storage access."""
        if bool(self.entity_id) == bool(self.entity_name) or (
            self.entity_name is not None and not self.entity_name.strip()
        ):
            raise ValueError("Specify exactly one entity ID or nonblank name")
        return self


class GraphEvidenceInput(GraphScope):
    """Select a retained assertion or entity occurrence for authoritative source viewing."""

    assertion_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    entity_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    chunk_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_validator(mode="after")
    def evidence_selector(self):
        """Keep authority in the selected fact instead of accepting arbitrary source IDs."""
        if bool(self.assertion_id) == bool(self.entity_id):
            raise ValueError("Specify exactly one assertion or entity")
        return self
