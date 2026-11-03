"""Fuse independent scoped recall paths and revalidate authoritative evidence."""

import asyncio
from time import perf_counter
from typing import TYPE_CHECKING

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import knowledge_owner
from retrieval_graph.observability import annotate, traced
from retrieval_graph.search.bm25 import rank
from retrieval_graph.search.models import SearchHit, SearchMode, SearchResult
from retrieval_graph.telemetry import event

if TYPE_CHECKING:
    from retrieval_graph.services import RagRuntime


def rrf(branches: list[list[SearchHit]]) -> list[SearchHit]:
    """Fuse unique per-branch ranks with deterministic ties and k=60."""
    scores: dict[tuple[str, str], float] = {}
    for branch in branches:
        seen: set[tuple[str, str]] = set()
        for hit in branch:
            key = hit.chunk_id, hit.generation
            if key not in seen:
                seen.add(key)
                scores[key] = scores.get(key, 0) + 1 / (60 + len(seen))
    return sorted(
        [SearchHit(cid, gen, score) for (cid, gen), score in scores.items()],
        key=lambda h: (-h.score, h.chunk_id, h.generation),
    )


class SearchService:
    """Allow partial search degradation, never bypass SQL ownership checks."""

    def __init__(self, runtime: "RagRuntime") -> None:
        """Reuse the existing storage/provider boundaries."""
        self.runtime = runtime

    async def dense(self, user: str, query: str) -> list[SearchHit]:
        """Filter generations before top-k and again after SQL retrieval."""
        r = self.runtime
        generations = await r.metadata.ready_generations(user)
        if not generations:
            return []
        vector = (await r.provider.embed([query]))[0]
        hits = await r.vectors.search(
            knowledge_owner(user), vector, generations, r.settings.search_candidate_k
        )
        scores = {
            cid: score for cid, score in hits if score >= r.settings.min_similarity
        }
        docs = await r.metadata.evidence(user, list(scores))
        return [
            SearchHit(
                str(d.metadata["chunk_id"]),
                str(d.metadata["generation"]),
                scores[d.metadata["chunk_id"]],
            )
            for d in docs
            if d.metadata["generation"] in generations
        ]

    async def lexical(self, user: str, query: str) -> list[SearchHit]:
        """Build an uncached bounded corpus; input limits bound CPU work."""
        r = self.runtime
        docs = await r.metadata.lexical_corpus(
            user,
            max_chunks=r.settings.bm25_max_chunks,
            max_bytes=r.settings.bm25_max_bytes,
        )
        return await asyncio.to_thread(rank, query, docs, r.settings.search_candidate_k)

    @traced("retrieval.search")
    async def search(self, user: str, query: str, mode: SearchMode) -> SearchResult:
        """Return selected documents and all degradation reasons."""
        annotate(requested_mode=mode)
        started = perf_counter()
        fallbacks: list[str] = []
        effective: str = mode
        if mode == "dense":
            candidates = await self.dense(user, query)
        else:
            branches = await asyncio.gather(
                self.dense(user, query),
                self.lexical(user, query),
                return_exceptions=True,
            )
            good: list[list[SearchHit]] = []
            modes = []
            for name, branch in zip(("dense", "bm25"), branches):
                if isinstance(branch, BaseException):
                    if not isinstance(branch, AppError) or branch.code not in {
                        "BM25_CORPUS_LIMIT",
                        "VECTOR_UNAVAILABLE",
                        "MODEL_UNAVAILABLE",
                        "MODEL_REJECTED",
                        "MODEL_INVALID_RESPONSE",
                        "EMBEDDING_INPUT_TOO_LONG",
                    }:
                        raise branch
                    fallbacks.append(branch.code)
                else:
                    good.append(branch)
                    modes.append(name)
            if not good:
                raise AppError("SEARCH_UNAVAILABLE", "检索服务暂不可用。")
            effective = "hybrid" if len(good) == 2 else modes[0]
            candidates = rrf(good)
        candidates = candidates[: self.runtime.settings.search_candidate_k]
        docs = await self.runtime.metadata.evidence(
            user, [h.chunk_id for h in candidates]
        )
        expected = {(h.chunk_id, h.generation) for h in candidates}
        docs = [
            d
            for d in docs
            if (d.metadata["chunk_id"], d.metadata["generation"]) in expected
        ]
        result = SearchResult(docs, mode, effective, fallbacks)
        result.timings_ms["retrieval"] = (perf_counter() - started) * 1000
        result.timings_ms["rerank"] = 0.0
        if mode == "hybrid_rerank":
            from retrieval_graph.search.rerank import ChatReranker

            rerank_started = perf_counter()
            reranked = await ChatReranker(self.runtime).rerank(query, docs)
            result.timings_ms["rerank"] = (perf_counter() - rerank_started) * 1000
            result.documents = reranked.documents
            if reranked.reason:
                result.fallback_reasons.append(reranked.reason)
            else:
                result.effective_mode += "_rerank"
        event(
            "search_finished",
            requested_mode=mode,
            effective_mode=result.effective_mode,
            fallback_reasons=result.fallback_reasons,
            selected=len(docs),
            latency_ms=round((perf_counter() - started) * 1000, 2),
        )
        result.documents = result.documents[: self.runtime.settings.retrieval_top_k]
        annotate(effective_mode=result.effective_mode, count=len(result.documents))
        return result
