"""Unified, resumable ablation runner for TraceMind (G1..G5 + optional G4_chat)."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter
from datetime import UTC, datetime
from math import fsum, hypot
from pathlib import Path
from time import monotonic, perf_counter
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import select

from eval.ablation.benchmark import (
    BenchmarkQuestion,
    BenchmarkSuite,
    load_benchmark,
    validate_benchmark_against_corpus,
)
from eval.ablation.corpus import CorpusDocument, build_corpus, summarize_corpus
from eval.ablation.metrics import answer_fingerprint, save_outputs
from retrieval_graph.api.app import create_app
from retrieval_graph.context.calls import CallBudget, current_budget
from retrieval_graph.contracts.graph_management import GraphBuildInput
from retrieval_graph.contracts.knowledge_graph import GraphSource, validate_extraction
from retrieval_graph.errors import AppError
from retrieval_graph.graph_context import GraphContext, current_execution
from retrieval_graph.knowledge_identity import session_owner
from retrieval_graph.knowledge_scope import current_scope, parse_scope
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.graph_build import GraphBuildExecutor
from retrieval_graph.offline.graph_extraction import ExtractionBudget, GraphExtractor
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.providers.base import Completion
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.search.models import SearchMode
from retrieval_graph.search.rerank import RerankResult
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_jobs import GraphJobs
from retrieval_graph.storage.graph_models import GraphExtractionRow
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import Base, ChunkRow
from retrieval_graph.storage.processing import ProcessingJobs
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.version_service import (
    PublishInput,
    ReviewInput,
    Sample,
    VersionInput,
    VersionService,
)

ACTOR = "tracemind-ablation-evaluator"

GROUP_SPECS: dict[str, dict[str, Any]] = {
    "G1": {"policy": "single_pass", "mode": "dense", "rerank_provider": "none"},
    "G2": {"policy": "single_pass", "mode": "hybrid", "rerank_provider": "none"},
    "G3": {"policy": "langgraph", "mode": "hybrid", "rerank_provider": "none"},
    "G4": {"policy": "langgraph", "mode": "hybrid_rerank", "rerank_provider": "cross_encoder"},
    "G4_chat": {"policy": "langgraph", "mode": "hybrid_rerank", "rerank_provider": "chat"},
    "G5": {"policy": "langgraph", "mode": "graph_hybrid", "rerank_provider": "none"},
    "G5_v2": {"policy": "langgraph", "mode": "graph_hybrid", "rerank_provider": "cross_encoder"},
}


class CosineIndex:
    """Exact local cosine index over real embeddings mirroring owner/generation filters."""

    def __init__(self) -> None:
        """Initialize an empty in-memory vector table."""
        self.rows: dict[tuple[str, str, str, str], tuple[list[float], float]] = {}

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        """Store normalized vector norms alongside chunk identities."""
        for doc, vec in zip(docs, vectors, strict=True):
            m = doc.metadata
            key = (str(m["user_id"]), str(m["document_id"]), str(m["generation"]), str(m["chunk_id"]))
            self.rows[key] = (vec, hypot(*vec))

    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        """Score exact cosine similarity strictly within the allowed owner and generations."""
        query_norm = hypot(*vector)
        gen_set = set(generations)
        ranked = [
            (cid, fsum(a * b for a, b in zip(vector, vec, strict=True)) / (query_norm * norm))
            for (owner, _, generation, cid), (vec, norm) in self.rows.items()
            if owner == user and generation in gen_set and norm and query_norm
        ]
        return sorted(ranked, key=lambda row: (-row[1], row[0]))[:k]

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        """Remove vectors for a deleted document generation."""
        self.rows = {
            key: value
            for key, value in self.rows.items()
            if key[:3] != (user, document_id, generation)
        }

    async def close(self) -> None:
        """No-op lifecycle hook."""

    async def ensure(self) -> None:
        """No-op collection check."""

    async def health(self) -> str:
        """Report local cosine index identity."""
        return "local-exact-cosine"


class MeteredProvider:
    """Wrap any ModelProvider to meter Chat/Embedding calls and token usage per query."""

    def __init__(self, inner: Any) -> None:
        """Store wrapped provider and initialize zeroed usage counters."""
        self.inner = inner
        self.counts: Counter[str] = Counter()

    async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> Completion:
        """Record Chat invocation count and real usage."""
        self.counts["chat_calls"] += 1
        response: Completion = await self.inner.complete(messages, **kwargs)
        self.counts["tokens_in"] += int(response.tokens_in or 0)
        self.counts["tokens_out"] += int(response.tokens_out or 0)
        return response

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Record Embedding invocation count."""
        self.counts["embedding_calls"] += 1
        vectors: list[list[float]] = await self.inner.embed(texts)
        return vectors

    async def close(self) -> None:
        """Close the wrapped provider when supported."""
        if hasattr(self.inner, "close"):
            await self.inner.close()


class OfflineFakeProvider:
    """Deterministic zero-network provider for offline ablation pipeline testing."""

    _DIM = 16

    def _vec(self, text: str) -> list[float]:
        vec = [0.0] * self._DIM
        tokens = re.findall(r"[a-z0-9_]+", text.lower())
        for tok in tokens:
            idx = sum(ord(ch) for ch in tok) % self._DIM
            vec[idx] += 1.0
        norm = hypot(*vec) or 1.0
        return [round(v / norm, 6) for v in vec]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return deterministic bag-of-tokens embeddings."""
        return [self._vec(t) for t in texts]

    async def complete(self, messages: list[dict[str, str]], **kwargs: Any) -> Completion:
        """Handle routing, verification, rerank, graph extraction, and answer stages deterministically."""
        del kwargs
        sys_text = messages[0]["content"] if messages else ""
        user_text = messages[-1]["content"] if messages else ""

        # Offline graph extraction prompt
        if "entities" in sys_text and "assertions" in sys_text:
            code_match = re.search(r'code:\s*"([^"]+)"', user_text)
            if code_match:
                code = code_match.group(1)
                quote_line = f'code: "{code}"'
                if quote_line in user_text:
                    payload = {
                        "entities": [
                            {
                                "entity_type": "FaultCode",
                                "name": code,
                                "quote": quote_line,
                            }
                        ],
                        "assertions": [],
                    }
                    return Completion(json.dumps(payload), 40, 20)
            return Completion('{"entities":[],"assertions":[]}', 30, 10)

        # ChatReranker stage
        if "阶段 rerank" in sys_text:
            ids = re.findall(r'"chunk_id":\s*"([a-f0-9]{32})"', user_text)
            return Completion(json.dumps({"chunk_ids": ids}), 80, 20)

        # Agent route stage
        if "阶段 route" in sys_text or "search_knowledge" in sys_text and "action" in sys_text:
            q_match = re.search(r'"question":\s*"([^"]+)"', user_text)
            q_str = q_match.group(1) if q_match else "fault"
            return Completion(
                json.dumps({"action": "search_knowledge", "arguments": {"query": q_str}}),
                50,
                15,
            )

        # Agent verify stage
        if "阶段 verify" in sys_text or "sufficient" in sys_text:
            ids = re.findall(r'"chunk_id":\s*"([a-f0-9]{32})"', user_text)
            return Completion(
                json.dumps({"sufficient": bool(ids), "reason": "ok" if ids else "empty"}),
                60,
                15,
            )

        # Answer stage
        chunk_ids = re.findall(r'"chunk_id":\s*"([a-f0-9]{32})"', user_text)
        codes_in_q = re.findall(r"\b(?:04\d{3}|XX\d{3})\b", user_text.split("证据：")[0])
        matched_ids = [
            cid
            for cid in chunk_ids
            if not codes_in_q or any(code in user_text for code in codes_in_q)
        ]
        if codes_in_q and not any(
            code in user_text.split("证据：", 1)[-1] for code in codes_in_q
        ):
            return Completion(
                json.dumps({"answer": "现有资料未包含该故障码，无法回答。", "chunk_ids": []}),
                100,
                20,
            )
        cite = matched_ids[:2] if matched_ids else chunk_ids[:1]
        if not cite:
            return Completion(
                json.dumps({"answer": "现有资料不足以回答该问题。", "chunk_ids": []}),
                90,
                20,
            )
        return Completion(
            json.dumps(
                {
                    "answer": f"依据手册证据（{', '.join(codes_in_q) or 'manual'}）已完成离线测试回答。",
                    "chunk_ids": cite,
                },
                ensure_ascii=False,
            ),
            120,
            30,
        )

    async def close(self) -> None:
        """No-op close."""


class OfflineCrossEncoderReranker:
    """Deterministic local lexical-overlap scorer mimicking CrossEncoderReranker."""

    async def rerank(self, query: str, documents: list[Document]) -> RerankResult:
        """Rank documents by fault-code and token overlap without calling Chat."""
        obs = current_observations.get()
        if obs is not None:
            obs.append(
                {
                    "kind": "rerank",
                    "returned_model": "offline-mock-cross-encoder",
                    "tokens_in": sum(len(d.page_content) for d in documents) // 4,
                    "tokens_out": 0,
                    "http_status": 200,
                }
            )
        q_tokens = set(re.findall(r"[a-z0-9_]+", query.lower()))
        scored: list[tuple[float, int, Document]] = []
        for idx, doc in enumerate(documents):
            d_tokens = set(re.findall(r"[a-z0-9_]+", doc.page_content.lower()))
            overlap = len(q_tokens & d_tokens) / max(len(q_tokens), 1)
            scored.append((round(overlap, 4), idx, doc))
        scored.sort(key=lambda row: (-row[0], row[1]))
        scores = {str(d.metadata.get("chunk_id", i)): s for s, i, d in scored}
        return RerankResult(
            [d for _, _, d in scored],
            None,
            scores=scores,
            provider="cross_encoder",
        )


def _load_existing_results(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _append_result(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


async def _ensure_vectors_loaded(
    runtime: RagRuntime, out_dir: Path, *, offline: bool
) -> None:
    """Populate local CosineIndex from cache (or embed once and cache to disk)."""
    if not isinstance(runtime.vectors, CosineIndex):
        return
    async with runtime.metadata.session() as session:
        chunks = list(
            await session.scalars(select(ChunkRow).order_by(ChunkRow.chunk_id))
        )
    if not chunks:
        return
    docs = [
        Document(
            page_content=row.text,
            metadata={
                "chunk_id": row.chunk_id,
                "user_id": row.user_id,
                "document_id": row.document_id,
                "generation": row.generation,
            },
        )
        for row in chunks
    ]
    cache_path = out_dir / "local-vectors.json"
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("chunk_ids") == [d.metadata["chunk_id"] for d in docs]:
            await runtime.vectors.upsert(docs, cached["vectors"])
            return
    vectors: list[list[float]] = []
    batch = runtime.settings.embedding_batch_size
    for start in range(0, len(docs), batch):
        vectors.extend(
            await runtime.provider.embed(
                [d.page_content for d in docs[start : start + batch]]
            )
        )
    if not offline:
        cache_path.write_text(
            json.dumps(
                {
                    "embedding_model": runtime.settings.embedding_model,
                    "chunk_ids": [d.metadata["chunk_id"] for d in docs],
                    "vectors": vectors,
                }
            ),
            encoding="utf-8",
        )
    await runtime.vectors.upsert(docs, vectors)


async def _complete_failed_graph_units_as_empty(
    runtime: RagRuntime, version_id: str, out_dir: Path, max_http: int
) -> list[dict[str, Any]]:
    """Preserve invalid model outputs on disk and complete remaining units so snapshot can seal."""
    async with runtime.metadata.session() as session:
        units = list(
            await session.scalars(
                select(GraphExtractionRow)
                .where(GraphExtractionRow.version_id == version_id)
                .order_by(GraphExtractionRow.chunk_id)
            )
        )
    store = GraphExtractionStore(runtime.metadata)
    budget = ExtractionBudget(maximum_http=max_http, seconds=600)
    budget.calls = sum(u.http_calls for u in units)
    extractor = GraphExtractor(store, runtime.provider, runtime.settings, budget)
    omitted: list[dict[str, Any]] = []
    for unit in units:
        if unit.status == "completed":
            continue
        if unit.status == "pending":
            try:
                await extractor.run(ACTOR, unit.unit_id)
                continue
            except AppError as exc:
                if exc.code != "GRAPH_OUTPUT_INVALID":
                    raise
        async with runtime.metadata.session() as session:
            current = await session.get(GraphExtractionRow, unit.unit_id)
        if current is None:
            continue
        omitted.append(
            {
                "chunk_id": current.chunk_id,
                "last_error": current.last_error,
                "source": current.source,
                "raw_output": current.raw_output,
                "http_calls": current.http_calls,
            }
        )
        empty = validate_extraction(
            '{"entities":[],"assertions":[]}',
            GraphSource.model_validate(current.source),
        )
        lease = await store.claim(ACTOR, unit.unit_id)
        await store.complete(
            lease,
            empty,
            {"origin": "ablation-empty-fallback-for-invalid-unit"},
        )
    if omitted:
        (out_dir / "graph-omitted-units.json").write_text(
            json.dumps(omitted, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return omitted


async def setup_knowledge_base(
    runtime: RagRuntime,
    docs: list[CorpusDocument],
    out_dir: Path,
    *,
    offline: bool,
    build_graph: bool,
    graph_max_units: int,
    graph_max_http: int,
) -> tuple[str, str]:
    """Create (or resume) the published v3 knowledge version with cached vectors and graph."""
    resources_path = out_dir / "resources.json"
    state_path = out_dir / "setup_state.json"
    knowledge = KnowledgeService(runtime)
    versions = VersionService(knowledge)
    if resources_path.exists():
        saved = json.loads(resources_path.read_text(encoding="utf-8"))
        await _ensure_vectors_loaded(runtime, out_dir, offline=offline)
        return str(saved["kb"]), str(saved["version"])

    pipeline = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    jobs = ProcessingJobs(runtime.metadata)
    if state_path.exists():
        st = json.loads(state_path.read_text(encoding="utf-8"))
        kb, vid = str(st["kb"]), str(st["version"])
        await _ensure_vectors_loaded(runtime, out_dir, offline=offline)
    else:
        kb = (
            await knowledge.create(
                ACTOR, LibraryInput(name="TraceMind Ablation Benchmark KB")
            )
        )["knowledge_base_id"]
        sources = [
            await knowledge.upload(
                ACTOR,
                kb,
                doc.filename,
                doc.content.encode("utf-8"),
                doc.knowledge_model,
                doc.knowledge_version,
            )
            for doc in docs
        ]
        vid = (
            await versions.create(
                ACTOR,
                kb,
                VersionInput(
                    name="tracemind-bench-v1-corpus",
                    source_ids=[s["source_id"] for s in sources],
                    samples=[
                        Sample(
                            question="MMU FINDA DIDNT TRIGGER 04101",
                            source_id=sources[0]["source_id"],
                        )
                    ],
                ),
            )
        )["version_id"]

        preview = await jobs.submit(ACTOR, kb, "preview", uuid4().hex, version_id=vid)
        await pipeline.execute(preview["job_id"])
        build = await jobs.submit(
            ACTOR, kb, "build", uuid4().hex, version_id=vid, preview_job_id=preview["job_id"]
        )
        await pipeline.execute(build["job_id"])
        build_status = await jobs.detail(ACTOR, kb, build["job_id"])
        if build_status["status"] != "completed":
            raise RuntimeError(f"Version build failed: {build_status}")

        # Persist real embeddings cache immediately after build
        if isinstance(runtime.vectors, CosineIndex) and not offline:
            async with runtime.metadata.session() as session:
                chunks = list(
                    await session.scalars(select(ChunkRow).order_by(ChunkRow.chunk_id))
                )
            vec_map = {cid: vec for (_, _, _, cid), (vec, _) in runtime.vectors.rows.items()}
            (out_dir / "local-vectors.json").write_text(
                json.dumps(
                    {
                        "embedding_model": runtime.settings.embedding_model,
                        "chunk_ids": [c.chunk_id for c in chunks],
                        "vectors": [vec_map[c.chunk_id] for c in chunks],
                    }
                ),
                encoding="utf-8",
            )
        state_path.write_text(
            json.dumps({"kb": kb, "version": vid}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if not offline:
            sys.stdout.write(f"[setup] built kb={kb[:8]} version={vid[:8]} chunks={len(runtime.vectors.rows) if isinstance(runtime.vectors, CosineIndex) else '?'}\n")
            sys.stdout.flush()

    graph_hash: str | None = None
    graph_omitted_count = 0
    if build_graph:
        graph_jobs = GraphJobs(runtime.metadata)
        g_job = await graph_jobs.submit_graph(
            ACTOR,
            kb,
            vid,
            uuid4().hex,
            GraphBuildInput(
                scope_confirmed=True,
                profile="generic-v14",
                maximum_units=graph_max_units,
                maximum_http=graph_max_http,
            ),
        )
        executor = GraphBuildExecutor(
            runtime.settings, runtime.metadata, runtime.provider
        )
        await executor.execute(g_job["job_id"])
        g_detail = await graph_jobs.detail(ACTOR, kb, g_job["job_id"])
        if g_detail["status"] != "completed":
            omitted = await _complete_failed_graph_units_as_empty(
                runtime, vid, out_dir, graph_max_http
            )
            graph_omitted_count = len(omitted)
            retried = await graph_jobs.retry(ACTOR, kb, g_job["job_id"])
            await executor.execute(retried["job_id"])
            g_detail = await graph_jobs.detail(ACTOR, kb, retried["job_id"])
        if g_detail["status"] != "completed":
            raise RuntimeError(f"Graph build did not complete: {g_detail}")
        (out_dir / "graph-job.json").write_text(
            json.dumps(g_detail, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    check = await jobs.submit(ACTOR, kb, "check", uuid4().hex, version_id=vid)
    await pipeline.execute(check["job_id"])
    version_detail = (await versions.listing(ACTOR, kb))["versions"][0]
    if not version_detail["check"]["passed"]:
        raise RuntimeError(f"Version check failed: {version_detail['check']}")
    if build_graph:
        graph_hash = version_detail["manifest"]["graph"]["content_hash"]

    await versions.review(
        ACTOR,
        kb,
        vid,
        ReviewInput(
            note="Automated ablation benchmark publication; no human semantic sign-off.",
            graph_content_hash=graph_hash,
        ),
    )
    await versions.publish(ACTOR, kb, vid, PublishInput(expected_current=None))
    resources = {
        "kb": kb,
        "version": vid,
        "graph_enabled": build_graph,
        "graph_omitted_units": graph_omitted_count,
        "manifest": version_detail["manifest"],
        "setup_usage": dict(getattr(runtime.provider, "counts", {})),
    }
    resources_path.write_text(
        json.dumps(resources, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return kb, vid


async def _run_single_pass(
    runtime: RagRuntime,
    kb: str,
    q: BenchmarkQuestion,
    mode: SearchMode,
) -> dict[str, Any]:
    """Execute single-pass retrieval + grounded answer under the exact same KB/version/scope."""
    svc = KnowledgeService(runtime)
    user = session_owner(kb, ACTOR)
    budget = CallBudget(runtime.settings.agent_max_chat_calls)
    ctx = GraphContext(
        runtime,
        user,
        mode,
        budget,
        monotonic() + runtime.settings.request_timeout_seconds,
    )
    obs: list[dict[str, Any]] = []
    t_exec = current_execution.set(ctx)
    t_bud = current_budget.set(budget)
    t_scope = current_scope.set(parse_scope(q.knowledge_model, q.knowledge_version))
    t_obs = current_observations.set(obs)
    started = perf_counter()
    try:
        async with VersionService(svc).scope(ACTOR, kb, None):
            search_res = await SearchService(runtime).search(user, q.question, mode)
            ans = await runtime.answer(
                user, search_res.documents, [HumanMessage(content=q.question)]
            )
    finally:
        current_observations.reset(t_obs)
        current_scope.reset(t_scope)
        current_budget.reset(t_bud)
        current_execution.reset(t_exec)

    elapsed = round((perf_counter() - started) * 1000, 1)
    citations = ans.get("citations") or []
    citations_audit = [
        {
            "chunk_id": c["chunk_id"],
            "filename": c["filename"],
            "http_status": 200,
            "scope_ok": c.get("knowledge_model") == q.knowledge_model
            and c.get("knowledge_version") == q.knowledge_version,
        }
        for c in citations
    ]
    return {
        "http_status": 200,
        "api_ms": elapsed,
        "answer": str(ans["messages"][-1].content),
        "outcome": "answered" if citations else "insufficient_evidence",
        "reason": ans.get("reason"),
        "citations": citations,
        "citations_audit": citations_audit,
        "retrieved_files": [
            str(d.metadata.get("filename", "")) for d in search_res.documents
        ],
        "effective_mode": search_res.effective_mode,
        "fallback_reasons": list(search_res.fallback_reasons),
        "timings_ms": dict(search_res.timings_ms),
        "graph": dict(search_res.graph),
        "graph_context_paths": len(ans.get("graph_paths") or []),
        "observations": obs,
    }


async def _run_langgraph_api(
    client: httpx.AsyncClient,
    runtime: RagRuntime,
    kb: str,
    q: BenchmarkQuestion,
    mode: SearchMode,
    search_trace: list[dict[str, Any]],
) -> dict[str, Any]:
    """Execute one LangGraph turn via the production query-api ASGI endpoint."""
    obs: list[dict[str, Any]] = []
    t_obs = current_observations.set(obs)
    search_trace.clear()
    started = perf_counter()
    try:
        response = await client.post(
            f"/api/knowledge-bases/{kb}/chat",
            json={
                "message": q.question,
                "retrieval_mode": mode,
                "knowledge_model": q.knowledge_model,
                "knowledge_version": q.knowledge_version,
            },
            headers={"Idempotency-Key": uuid4().hex},
        )
    finally:
        current_observations.reset(t_obs)

    elapsed = round((perf_counter() - started) * 1000, 1)
    body = response.json()
    citations = body.get("citations") or []
    citations_audit: list[dict[str, Any]] = []
    if response.status_code == 200 and body.get("thread_id") and body.get("turn_id"):
        for cite in citations:
            c_resp = await client.get(
                f"/api/knowledge-bases/{kb}/conversations/{body['thread_id']}"
                f"/turns/{body['turn_id']}/citations/{cite['chunk_id']}"
            )
            citations_audit.append(
                {
                    "chunk_id": cite["chunk_id"],
                    "filename": cite["filename"],
                    "http_status": c_resp.status_code,
                    "scope_ok": cite.get("knowledge_model") == q.knowledge_model
                    and cite.get("knowledge_version") == q.knowledge_version,
                }
            )

    retrieved_files: list[str] = []
    timings_ms: dict[str, float] = {"retrieval": 0.0, "rerank": 0.0, "graph": 0.0}
    for entry in search_trace:
        retrieved_files.extend(entry["files"])
        for key in ("retrieval", "rerank", "graph"):
            timings_ms[key] += float(entry["timings_ms"].get(key) or 0.0)

    retrieval_meta = body.get("retrieval") or {}
    graph_runs = retrieval_meta.get("graph_runs") or []
    graph_ctx_paths = int(
        retrieval_meta.get("graph_context_paths")
        or len(body.get("graph_paths") or [])
    )
    graph_used = graph_ctx_paths > 0 or any(
        isinstance(run, dict) and run.get("status") == "used" for run in graph_runs
    )
    return {
        "http_status": response.status_code,
        "api_ms": elapsed,
        "answer": str(body.get("answer") or ""),
        "outcome": str(body.get("outcome") or ""),
        "reason": body.get("reason"),
        "citations": citations,
        "citations_audit": citations_audit,
        "retrieved_files": retrieved_files,
        "effective_mode": ",".join(retrieval_meta.get("effective_modes") or []),
        "fallback_reasons": list(retrieval_meta.get("fallback_reasons") or []),
        "timings_ms": {k: round(v, 2) for k, v in timings_ms.items()},
        "graph": {
            "status": "used" if graph_used else "none",
            "paths": graph_ctx_paths,
        },
        "graph_context_paths": graph_ctx_paths,
        "observations": obs,
    }


def _extract_usage(
    provider_counts: Counter[str], observations: list[dict[str, Any]]
) -> dict[str, int]:
    rerank_obs = [o for o in observations if o.get("kind") == "rerank"]
    return {
        "chat_calls": int(provider_counts.get("chat_calls", 0)),
        "embedding_calls": int(provider_counts.get("embedding_calls", 0)),
        "rerank_calls": len(rerank_obs),
        "tokens_in": int(provider_counts.get("tokens_in", 0)),
        "tokens_out": int(provider_counts.get("tokens_out", 0)),
        "rerank_tokens_in": sum(int(o.get("tokens_in") or 0) for o in rerank_obs),
    }


async def run_ablation(
    *,
    out_dir: Path,
    groups: list[str],
    offline: bool = False,
    storage: str = "sqlite",
    categories: set[str] | None = None,
    max_questions: int | None = None,
    stability_repeats: int = 1,
    setup_only: bool = False,
    max_chat_calls: int = 6,
    agent_policy: str = "legacy",
    graph_max_units: int = 256,
    graph_max_http: int = 320,
    docs_override: list[CorpusDocument] | None = None,
) -> dict[str, Any]:
    """Orchestrate corpus setup, resumable ablation execution, and report generation."""
    out_dir.mkdir(parents=True, exist_ok=True)
    docs = docs_override if docs_override is not None else build_corpus()
    suite = load_benchmark()
    bench_audit = (
        validate_benchmark_against_corpus(suite, docs)
        if docs_override is None
        else {"benchmark_id": suite.benchmark_id, "dataset_sha256": suite.digest(), "subset": True}
    )

    base_settings = Settings(_env_file=None) if offline else Settings()  # type: ignore[call-arg]
    token = uuid4().hex
    updates: dict[str, Any] = {
        "auth_mode": "dev",
        "app_environment": "development",
        "agent_policy": agent_policy,
        "agent_max_chat_calls": max_chat_calls,
        "retrieval_top_k": 5,
        "search_candidate_k": 20,
        "max_context_tokens": 8192,
        "max_retries": 0 if offline else 1,
        "metrics_enabled": False,
        "rate_limit_enabled": False,
        "memory_enabled": False,
        "async_ingest_enabled": False,
        "dev_auth_tokens": {token: ACTOR},
    }
    if offline:
        updates.update(
            {
                "chat_model": "offline-fake",
                "embedding_model": "offline-fake",
                "embedding_dimension": OfflineFakeProvider._DIM,
                "rerank_model": "offline-mock-cross-encoder",
            }
        )
    if storage == "sqlite":
        db_path = (out_dir / "evaluation.sqlite3").resolve().as_posix()
        updates["mysql_dsn"] = SecretStr(f"sqlite+aiosqlite:///{db_path}")
    settings = base_settings.model_copy(update=updates)

    corpus_meta = summarize_corpus(docs, settings)
    run_meta = {
        "created_at": datetime.now(UTC).isoformat(),
        "mode": "offline-fake" if offline else f"live-models/{storage}",
        "groups_requested": groups,
        "benchmark": bench_audit,
        "corpus_files": corpus_meta["total_files"],
        "corpus_chunks": corpus_meta["total_chunks"],
        "corpus_sha256": corpus_meta["corpus_sha256"],
        "retrieval_top_k": settings.retrieval_top_k,
        "search_candidate_k": settings.search_candidate_k,
        "max_context_tokens": settings.max_context_tokens,
        "agent_max_chat_calls": settings.agent_max_chat_calls,
        "agent_policy": settings.agent_policy,
        "chat_model": "offline-fake" if offline else settings.chat_model,
        "embedding_model": "offline-fake" if offline else settings.embedding_model,
        "rerank_model": "offline-mock-cross-encoder" if offline else settings.rerank_model,
    }
    (out_dir / "run_meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "corpus_manifest.json").write_text(
        json.dumps(corpus_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    metadata = MetadataStore(settings)
    if storage == "sqlite":
        async with metadata.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    vectors: Any = CosineIndex() if storage == "sqlite" else MilvusStore(settings)
    inner_provider: Any = (
        OfflineFakeProvider() if offline else CompatibleProvider(settings)
    )
    metered = MeteredProvider(inner_provider)
    runtime = RagRuntime(
        settings,
        metadata,
        vectors,
        metered,
        checkpointer=InMemorySaver(),
    )

    # Hook SearchService.search to record per-turn retrieved filenames and stage timings
    search_trace: list[dict[str, Any]] = []
    original_search = SearchService.search

    async def tracked_search(self: SearchService, user: str, query: str, mode: SearchMode) -> Any:
        res = await original_search(self, user, query, mode)
        search_trace.append(
            {
                "files": [str(d.metadata.get("filename", "")) for d in res.documents],
                "timings_ms": dict(res.timings_ms),
            }
        )
        return res

    SearchService.search = tracked_search  # type: ignore[method-assign]
    results_path = out_dir / "results.jsonl"
    try:
        build_graph = any(g.startswith("G5") for g in groups) or setup_only
        kb, _ = await setup_knowledge_base(
            runtime,
            docs,
            out_dir,
            offline=offline,
            build_graph=build_graph,
            graph_max_units=graph_max_units,
            graph_max_http=graph_max_http,
        )
        if setup_only:
            return {"status": "setup_complete", "kb": kb, "meta": run_meta}

        selected_questions = [
            q
            for q in suite.questions
            if categories is None or q.category in categories
        ]
        if max_questions is not None:
            selected_questions = selected_questions[:max_questions]

        existing = _load_existing_results(results_path)
        completed_keys = {
            (str(r["group"]), str(r["question_id"]), int(r.get("run_index") or 1))
            for r in existing
        }

        app = create_app(runtime=runtime, role="query")
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://ablation",
                headers={"Authorization": f"Bearer {token}"},
            ) as client,
        ):
            for group in groups:
                spec = GROUP_SPECS[group]
                runtime.settings.rerank_provider = spec["rerank_provider"]
                runtime.settings.rerank_enabled = spec["rerank_provider"] != "none"
                if offline and spec["rerank_provider"] == "cross_encoder":
                    runtime._reranker = OfflineCrossEncoderReranker()
                else:
                    runtime._reranker = None

                for q in selected_questions:
                    repeats = (
                        stability_repeats
                        if (q.is_stability_sample and group in {"G3", "G4", "G5", "G5_v2"})
                        else 1
                    )
                    for run_idx in range(1, repeats + 1):
                        if (group, q.id, run_idx) in completed_keys:
                            continue
                        metered.counts.clear()
                        if spec["policy"] == "single_pass":
                            raw = await _run_single_pass(runtime, kb, q, spec["mode"])
                        else:
                            raw = await _run_langgraph_api(
                                client, runtime, kb, q, spec["mode"], search_trace
                            )
                        usage = _extract_usage(metered.counts, raw.pop("observations"))
                        cite_ids = [
                            str(c.get("chunk_id", ""))
                            for c in (raw.get("citations") or [])
                        ]
                        record = {
                            "group": group,
                            "question_id": q.id,
                            "category": q.category,
                            "run_index": run_idx,
                            "knowledge_model": q.knowledge_model,
                            "knowledge_version": q.knowledge_version,
                            "fingerprint": answer_fingerprint(
                                group, q.id, run_idx, raw["answer"], cite_ids
                            ),
                            "usage": usage,
                            **raw,
                        }
                        _append_result(results_path, record)
                        existing.append(record)
                        completed_keys.add((group, q.id, run_idx))
                        if not offline:
                            sys.stdout.write(
                                f"[{group}] {q.id}#{run_idx} status={record['http_status']} "
                                f"outcome={record['outcome']} ms={record['api_ms']} "
                                f"chat={usage['chat_calls']} rr={usage['rerank_calls']} "
                                f"tok_in={usage['tokens_in']}\n"
                            )
                            sys.stdout.flush()
    finally:
        SearchService.search = original_search  # type: ignore[method-assign]
        await runtime.close()

    metrics = save_outputs(out_dir, existing, suite, run_meta)
    return {"status": "completed", "out_dir": str(out_dir), "metrics": metrics}


def main() -> None:
    """CLI entry point for TraceMind unified ablation evaluation."""
    parser = argparse.ArgumentParser(
        description="Run TraceMind controlled ablation experiments (G1..G5)."
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/ablation-runs")
        / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
    )
    parser.add_argument(
        "--groups",
        default="G1,G2,G3,G4,G5",
        help="Comma-separated group IDs from G1,G2,G3,G4,G4_chat,G5.",
    )
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--storage", choices=("sqlite", "live"), default="sqlite")
    parser.add_argument("--categories", default="", help="Optional filter e.g. S,M,G,N")
    parser.add_argument("--max-questions", type=int, default=None)
    parser.add_argument("--stability-repeats", type=int, default=1)
    parser.add_argument("--setup-only", action="store_true")
    parser.add_argument("--max-chat-calls", type=int, default=6)
    parser.add_argument(
        "--agent-policy", choices=("legacy", "adaptive"), default="legacy"
    )
    parser.add_argument("--graph-max-units", type=int, default=256)
    parser.add_argument("--graph-max-http", type=int, default=512)
    args = parser.parse_args()

    groups = [g.strip() for g in args.groups.split(",") if g.strip()]
    unknown = [g for g in groups if g not in GROUP_SPECS]
    if unknown:
        raise SystemExit(f"Unknown ablation groups: {unknown}")
    cats = (
        {c.strip().upper() for c in args.categories.split(",") if c.strip()}
        if args.categories.strip()
        else None
    )
    asyncio.run(
        run_ablation(
            out_dir=args.output,
            groups=groups,
            offline=args.offline,
            storage=args.storage,
            categories=cats,
            max_questions=args.max_questions,
            stability_repeats=args.stability_repeats,
            setup_only=args.setup_only,
            max_chat_calls=args.max_chat_calls,
            agent_policy=args.agent_policy,
            graph_max_units=args.graph_max_units,
            graph_max_http=args.graph_max_http,
        )
    )


if __name__ == "__main__":
    main()
