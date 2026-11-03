"""Provide explicitly synthetic, offline-only boundaries for evaluator validation."""

import json
from typing import Any

from langchain_core.documents import Document

from retrieval_graph.providers.base import Completion
from retrieval_graph.providers.observations import current_observations


class FixtureProvider:
    """Emit deterministic fixture responses, never reported as supplier quality."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return a known synthetic vector without any network transport."""
        observations = current_observations.get()
        if observations is not None:
            observations.append(
                {
                    "kind": "embedding",
                    "tokens_in": None,
                    "tokens_out": 0,
                    "returned_model": "fixture-embedding",
                    "transport": "fixture",
                }
            )
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_output: bool = False,
        max_output_tokens: int | None = None,
    ) -> Completion:
        """Exercise JSON ranking/answer paths without consulting expected gold answers."""
        observations = current_observations.get()
        if observations is not None:
            observations.append(
                {
                    "kind": "chat",
                    "tokens_in": None,
                    "tokens_out": None,
                    "returned_model": "fixture-chat",
                    "transport": "fixture",
                }
            )
        system = messages[0]["content"]
        data = json.loads(messages[-1]["content"])
        docs = json.loads(system.split("证据：", 1)[1]) if "证据：" in system else []
        if "阶段 rerank" in system:
            result: dict[str, Any] = {"chunk_ids": [d["chunk_id"] for d in docs]}
        elif "阶段 verify" in system:
            result = {"sufficient": True, "next_action": None}
        elif docs:
            result = {
                "answer": "替身验证引用：" + docs[0]["text"][:120],
                "chunk_ids": [docs[0]["chunk_id"]],
            }
        else:
            return Completion(data["question"], None, None)
        return Completion(json.dumps(result, ensure_ascii=False), None, None)

    async def close(self) -> None:
        """Keep the offline boundary free of owned external resources."""


class FixtureVectors:
    """Keep only this dry run's synthetic vectors in process memory."""

    def __init__(self) -> None:
        """Start with an empty isolated index."""
        self.docs: dict[str, Document] = {}

    async def ensure(self) -> None:
        """Expose the production adapter lifecycle without external I/O."""

    async def health(self) -> str:
        """Identify this as a fixture rather than Milvus."""
        return "fixture"

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        """Store generated fixture documents by stable ID."""
        self.docs.update({d.metadata["chunk_id"]: d for d in docs})

    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        """Apply the same owner/generation filters with a deliberately trivial ranking."""
        return [
            (cid, 1.0)
            for cid, d in self.docs.items()
            if d.metadata["user_id"] == user and d.metadata["generation"] in generations
        ][:k]

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        """Remove only this owner's matching generation."""
        self.docs = {
            cid: d
            for cid, d in self.docs.items()
            if not (
                d.metadata["user_id"] == user
                and d.metadata["document_id"] == document_id
                and d.metadata["generation"] == generation
            )
        }

    async def close(self) -> None:
        """Discard the temporary synthetic index."""
        self.docs.clear()
