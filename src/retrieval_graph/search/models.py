"""Data contracts for ranking without copying untrusted metadata."""

from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.documents import Document

SearchMode = Literal["dense", "hybrid", "hybrid_rerank", "graph_hybrid"]


@dataclass(frozen=True)
class SearchHit:
    """Bind a candidate to the generation in which it was recalled."""

    chunk_id: str
    generation: str
    score: float


@dataclass
class SearchResult:
    """Keep the executed strategy distinct from the requested one."""

    documents: list[Document]
    requested_mode: str
    effective_mode: str
    fallback_reasons: list[str] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
    graph: dict[str, Any] = field(default_factory=dict)
    rerank_provider: str | None = None
    rerank_scores: dict[str, float] = field(default_factory=dict)
