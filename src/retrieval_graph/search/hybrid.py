"""Fuse independent scoped recall paths and revalidate authoritative evidence."""

import asyncio
from time import perf_counter
from typing import Any

from retrieval_graph.contracts.search import EvidenceReader, VectorSearch
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import knowledge_owner
from retrieval_graph.observability import annotate, traced
from retrieval_graph.providers.base import EmbeddingClient
from retrieval_graph.search.bm25 import rank
from retrieval_graph.search.models import SearchHit, SearchMode, SearchResult
from retrieval_graph.telemetry import event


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

    def __init__(self, settings: Any, evidence: EvidenceReader | None = None, vectors: VectorSearch | None = None,
                 embedding: EmbeddingClient | None = None, reranker: Any = None, graph_recall: Any = None) -> None:
        """Accept narrow ports; one-argument legacy callers remain compatible."""
        if evidence is None:
            legacy = settings
            settings, evidence, vectors = legacy.settings, legacy.metadata, legacy.vectors
            embedding = legacy.embedding_client
            if hasattr(legacy, "get_reranker"):
                reranker = legacy.get_reranker()
            else:
                from retrieval_graph.search.rerank import ChatReranker

                reranker = ChatReranker(legacy)
            from retrieval_graph.search.graph_recall import GraphRecall
            graph_recall = GraphRecall(legacy.metadata)
        self.settings, self.evidence, self.vectors, self.embedding = settings, evidence, vectors, embedding
        if self.vectors is None or self.embedding is None:
            raise ValueError("Search requires explicit vector and embedding ports")
        self.reranker = reranker
        self.graph_recall = graph_recall

    async def dense(self, user: str, query: str) -> list[SearchHit]:
        """Filter generations before top-k and again after SQL retrieval."""
        r = self
        generations = await r.evidence.ready_generations(user)
        if not generations:
            return []
        vector = (await r.embedding.embed([query]))[0]
        hits = await r.vectors.search(
            knowledge_owner(user), vector, generations, r.settings.search_candidate_k
        )
        scores = {
            cid: score for cid, score in hits if score >= r.settings.min_similarity
        }
        docs = await r.evidence.evidence(user, list(scores))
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
        r = self
        docs = await r.evidence.lexical_corpus(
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
        candidates = candidates[: self.settings.search_candidate_k]
        docs = await self.evidence.evidence(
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
        should_rerank = mode == "hybrid_rerank" or (
            mode == "graph_hybrid"
            and self.settings.graph_rerank_enabled
            and self.settings.rerank_enabled
            and self.settings.rerank_provider == "cross_encoder"
            and self.reranker is not None
        )
        if should_rerank:
            rerank_started = perf_counter()
            if self.reranker is None:
                raise AppError("RERANK_UNAVAILABLE", "此运行角色未配置重排服务。")
            reranked = await self.reranker.rerank(query, docs)
            result.timings_ms["rerank"] = (perf_counter() - rerank_started) * 1000
            result.documents = reranked.documents
            result.rerank_provider = getattr(reranked, "provider", None)
            if getattr(reranked, "scores", None):
                result.rerank_scores = dict(reranked.scores)
            if reranked.reason:
                result.fallback_reasons.append(reranked.reason)
            elif not result.effective_mode.endswith("_rerank"):
                result.effective_mode += "_rerank"
        result.documents = result.documents[: self.settings.retrieval_top_k]
        if mode == "graph_hybrid":
            result = await self._graph(user, query, result)
        event(
            "search_finished",
            requested_mode=mode,
            effective_mode=result.effective_mode,
            fallback_reasons=result.fallback_reasons,
            selected=len(result.documents),
            latency_ms=round((perf_counter() - started) * 1000, 2),
        )
        annotate(effective_mode=result.effective_mode, count=len(result.documents))
        return result

    async def _graph(self, user, query, result):
        """Fuse complete graph paths while preserving the configured evidence budget."""
        from retrieval_graph.search.graph_recall import RECOVERABLE

        started = perf_counter()
        try:
            if self.graph_recall is None:
                raise AppError("GRAPH_CONTEXT_REQUIRED", "当前读取端口未配置图谱。", 409)
            async with asyncio.timeout(2):
                graph = await self.graph_recall.recall(user, query, maximum_chunks=self.settings.retrieval_top_k)
            if not graph["paths"]:
                raise AppError("GRAPH_PATH_NOT_FOUND", "证据预算内没有完整图谱路径。", 409)
            documents = await self.evidence.evidence(user, graph["chunk_ids"])
            expected = {a["source"]["chunk_id"]: a["source"]["generation"] for p in graph["paths"] for a in p["assertions"]}
            if {d.metadata["chunk_id"]: d.metadata["generation"] for d in documents} != expected:
                raise AppError("GRAPH_SOURCE_CHANGED", "图谱原文已变化。", 409)
            by_id = {d.metadata["chunk_id"]: d for d in documents}
            selected = [by_id[cid] for cid in graph["chunk_ids"]]
            selected_ids = set(graph["chunk_ids"])
            for document in result.documents:
                if document.metadata["chunk_id"] not in selected_ids:
                    selected.append(document)
                    selected_ids.add(document.metadata["chunk_id"])
            result.documents = selected[:self.settings.retrieval_top_k]
            result.graph = graph | {"status": "used"}
            result.effective_mode = "graph_hybrid"
        except TimeoutError:
            result.fallback_reasons.append("GRAPH_RECALL_TIMEOUT")
            result.graph = {"status": "fallback", "paths": []}
        except AppError as error:
            if error.code not in RECOVERABLE | {"GRAPH_PATH_NOT_FOUND"}:
                raise
            result.fallback_reasons.append(error.code)
            result.graph = {"status": "fallback", "paths": []}
        result.timings_ms["graph"] = (perf_counter() - started) * 1000
        event("graph_retrieval_finished", effective_mode=result.effective_mode, status=result.graph["status"],
              paths=len(result.graph["paths"]), latency_ms=round(result.timings_ms["graph"], 2))
        return result
