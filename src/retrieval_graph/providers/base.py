"""Small provider contracts shared by production adapters and test fakes."""

from dataclasses import dataclass
from typing import Protocol


@dataclass
class Completion:
    """Text and real, optional provider usage."""

    text: str
    tokens_in: int | None = None
    tokens_out: int | None = None


class EmbeddingClient(Protocol):
    """Expose only embedding calls to document indexing."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one vector for each input string."""
        ...


class ChatClient(Protocol):
    """Expose chat generation separately from document embeddings."""

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_output: bool = False,
        max_output_tokens: int | None = None,
    ) -> Completion:
        """Return a completion and available provider usage."""
        ...

    async def close(self) -> None:
        """Release external connections."""
        ...


class ModelProvider(ChatClient, EmbeddingClient, Protocol):
    """Compatibility aggregate implemented by the existing adapter."""
