"""Typed API inputs and public outputs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrieval_graph.knowledge_scope import KnowledgeScope
from retrieval_graph.search.models import SearchMode


class ChatRequest(BaseModel):
    """Accept no client-supplied user identity."""

    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=8000)
    thread_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    retrieval_mode: SearchMode = "dense"
    memory_enabled: bool | None = None
    knowledge_model: str | None = None
    knowledge_version: str | None = None

    @model_validator(mode="after")
    def scoped(self) -> "ChatRequest":
        """Require a complete scope, included in the turn's idempotency input."""
        if self.knowledge_model is not None or self.knowledge_version is not None:
            scope = KnowledgeScope(knowledge_model=self.knowledge_model, knowledge_version=self.knowledge_version)  # type: ignore[arg-type]
            self.knowledge_model, self.knowledge_version = scope.knowledge_model, scope.knowledge_version
        return self


class Citation(BaseModel):
    """A server-validated source reference."""

    document_id: str
    chunk_id: str
    filename: str
    page_number: int | None = None
    chunk_index: int
    snippet: str
    section_path: list[str] = Field(default_factory=list)
    chunking_strategy: Literal["chars", "structure"] | None = None
    chunking_version: str | None = None
    knowledge_model: str | None = None
    knowledge_version: str | None = None


class AnswerPayload(BaseModel):
    """Structured model output, verified against the actual evidence set."""

    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1, max_length=20000)
    chunk_ids: list[str] = Field(max_length=50)


class ChatResponse(BaseModel):
    """Expose answer, trace and only citations actually used."""

    answer: str
    citations: list[Citation]
    thread_id: str
    trace_id: str
    turn_id: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    reason: str | None = None
    outcome: Literal["answered", "needs_clarification", "insufficient_evidence", "budget_exhausted", "dependency_failed"] | None = None
    retrieval: dict[str, object] = Field(default_factory=dict)
    agent_steps: int = 0
    memory: dict[str, object] = Field(default_factory=dict)
