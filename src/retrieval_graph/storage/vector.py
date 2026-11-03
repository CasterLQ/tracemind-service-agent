"""Vector adapter contract; candidates are filtered before top-k selection."""

from typing import Protocol

from langchain_core.documents import Document


class VectorStore(Protocol):
    """Make external vector operations replaceable in tests."""

    async def ensure(self) -> None:
        """Ensure a compatible, project-owned collection exists."""
        ...

    async def health(self) -> str:
        """Return the actual vector server version."""
        ...

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        """Write generation-fenced vector rows idempotently."""
        ...

    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        """Filter the owner and ready generations before top-k selection."""
        ...

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        """Delete only the requested owned generation."""
        ...

    async def close(self) -> None:
        """Release service connections."""
        ...
