"""Framework-independent ports for reusable retrieval and context completion."""

from typing import Any, Protocol


class EvidenceReader(Protocol):
    async def ready_generations(self, user: str) -> list[str]: ...
    async def evidence(self, user: str, ids: list[str]) -> list[Any]: ...
    async def lexical_corpus(
        self, user: str, *, max_chunks: int, max_bytes: int
    ) -> list[Any]: ...


class VectorSearch(Protocol):
    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]: ...


class ContextCompletion(Protocol):
    settings: Any

    def build_context(self, **kwargs: Any) -> Any: ...
    async def call_context(self, context: Any, *, json_output: bool = False) -> Any: ...


class Reranker(Protocol):
    """Score and reorder an existing candidate list without fabricating evidence."""

    async def rerank(self, query: str, documents: list[Any]) -> Any: ...
