"""Execute bounded mode comparisons using the application's existing services."""

import asyncio
import csv
import hashlib
import json
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, perf_counter
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langsmith import tracing_context
from sqlalchemy import select

from eval.metrics import retrieval_scores, summarize
from eval.models import Case, SourceRef, digest_json
from eval.prepare import CHUNKING, PROTOCOL_VERSION
from eval.validate import Bundle
from retrieval_graph.context.calls import CallBudget, current_budget
from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.graph_context import GraphContext, current_execution
from retrieval_graph.providers.base import Completion, ModelProvider
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.search.models import SearchMode
from retrieval_graph.services import RagRuntime
from retrieval_graph.storage.models import ChunkRow

MODES: list[SearchMode] = ["dense", "hybrid", "hybrid_rerank"]


@dataclass
class RunBudget:
    """Reserve logical Chat calls before supplier contact and retain a fixed deadline."""

    maximum: int
    deadline: float
    calls: int = 0
    stop_reason: str | None = None

    def check(self, *, chat: bool = False) -> None:
        """Never renew time or silently retry a completed evaluation run."""
        if monotonic() >= self.deadline:
            self.stop_reason = "EVAL_TIME_LIMIT"
        if chat and self.calls >= self.maximum:
            self.stop_reason = "EVAL_CHAT_LIMIT"
        if self.stop_reason:
            raise AppError(self.stop_reason, "评估预算已达上限，保存部分结果。", 429)
        if chat:
            self.calls += 1


class BoundedProvider:
    """Bound all ingestion/search/rerank/answer calls, including Agent regression."""

    def __init__(self, provider: ModelProvider, budget: RunBudget) -> None:
        """Wrap an explicit provider without a production fake fallback."""
        self.provider, self.budget = provider, budget

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Apply the global time boundary even during corpus ingestion."""
        self.budget.check()
        async with asyncio.timeout(max(0, self.budget.deadline - monotonic())):
            return await self.provider.embed(texts)

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_output: bool = False,
        max_output_tokens: int | None = None,
    ) -> Completion:
        """Charge before sending, including rejected or cancelled calls."""
        self.budget.check(chat=True)
        async with asyncio.timeout(max(0, self.budget.deadline - monotonic())):
            return await self.provider.complete(
                messages, json_output=json_output, max_output_tokens=max_output_tokens
            )

    async def close(self) -> None:
        """Close the wrapped transport once with the shared runtime."""
        await self.provider.close()


def _write(path: Path, value: Any) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def source_fingerprint() -> str:
    """Freeze production and evaluator source/configuration, excluding private data."""
    root = Path.cwd()
    files = [
        p for base in ("src", "eval", "migrations") for p in (root / base).rglob("*.py")
    ]
    files += [root / n for n in ("pyproject.toml", "uv.lock", "langgraph.json")]
    return digest_json(
        {
            p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(files)
        }
    )


async def import_and_map(
    runtime: RagRuntime, user: str, bundle: Bundle, snapshot: Path | None = None
) -> dict[str, str]:
    """Import once and verify every runtime chunk against frozen local labels."""
    mapping = {}
    by_path = {SourceRef.model_validate(r).path for r in bundle.manifest["sources"]}
    for path in sorted(by_path):
        raw = (bundle.path.parent / path).read_bytes()
        # Read bytes again immediately before ingestion; mutation after validation fails closed.
        expected = [
            SourceRef.model_validate(r)
            for r in bundle.manifest["sources"]
            if r["path"] == path
        ]
        if any(hashlib.sha256(raw).hexdigest() != ref.file_sha256 for ref in expected):
            raise AppError("EVAL_SOURCE_CHANGED", "评估语料哈希已变化。")
        if snapshot is not None:
            destination = snapshot / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(raw)
        document, duplicate = await runtime.ingest(user, Path(path).name, raw)
        if duplicate:
            raise AppError("EVAL_RESOURCE_COLLISION", "评估用户不是全新独立资源。")
        async with runtime.metadata.session() as session:
            rows = (
                await session.scalars(
                    select(ChunkRow).where(
                        ChunkRow.user_id == user,
                        ChunkRow.document_id == document["document_id"],
                    )
                )
            ).all()
        actual = {
            (
                r.page_number,
                r.chunk_index,
                hashlib.sha256(r.text.encode()).hexdigest(),
            ): r.chunk_id
            for r in rows
        }
        if set(actual) != {
            (r.page_number, r.chunk_index, r.text_sha256) for r in expected
        }:
            raise AppError("EVAL_CHUNK_MISMATCH", "导入块与人工标注不匹配。")
        mapping.update(
            {
                r.identity(): actual[r.page_number, r.chunk_index, r.text_sha256]
                for r in expected
            }
        )
    return mapping


def _pending(case: Case, mode: str, gold: list[str]) -> dict[str, Any]:
    return {
        "sample_id": case.id + ":" + mode,
        "id": case.id,
        "mode": mode,
        "category": case.category,
        "question": case.question,
        "history": [h.model_dump() for h in case.history],
        "expected_answer": case.expected_answer,
        "expected_behavior": case.expected_behavior,
        "relevant_sources": [r.model_dump() for r in case.relevant_sources],
        "status": "not_run",
        "search_status": "not_run",
        "error_code": None,
        "reason": None,
        "answer": None,
        "citations": [],
        "retrieved_ids": [],
        "gold_ids": gold,
        "recall_at_5": None,
        "mrr_at_5": None,
        "effective_mode": None,
        "fallback_reasons": [],
        "rerank_complete": None,
        "thread_id": None,
        "timings_ms": {},
        "usage": {"chat": [], "embedding": []},
        "context_reports": [],
    }


def export(
    folder: Path,
    rows: list[dict[str, Any]],
    manifest: dict[str, Any],
    cases: list[Case],
) -> None:
    """Checkpoint JSON/CSV after each attempt, never label not-run samples successful."""
    for row in rows:
        row["recall_at_5"], row["mrr_at_5"] = retrieval_scores(
            row["retrieved_ids"], row["gold_ids"], row["search_status"]
        )
    _write(folder / "results.json", rows)
    manifest["results_sha256"] = hashlib.sha256(
        (folder / "results.json").read_bytes()
    ).hexdigest()
    _write(folder / "manifest.json", manifest)
    _write(
        folder / "metrics.json",
        {
            "evidence_kind": manifest["evidence_kind"],
            "protocol": manifest["protocol"],
            "formal": manifest.get("formal", False),
            **summarize(rows, manifest["modes"]),
        },
    )
    # Refuse spreadsheet formula execution in human-readable CSV projections.
    with (folder / "results.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        columns = [
            "sample_id",
            "category",
            "mode",
            "status",
            "question",
            "answer",
            "effective_mode",
            "error_code",
            "recall_at_5",
            "mrr_at_5",
            "fallback_reasons",
            "timings_ms",
        ]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            cells = {
                k: json.dumps(row[k], ensure_ascii=False)
                if isinstance(row[k], (dict, list))
                else row.get(k)
                for k in columns
            }
            writer.writerow(
                {
                    k: "'" + v
                    if isinstance(v, str) and v.startswith(("=", "+", "-", "@"))
                    else v
                    for k, v in cells.items()
                }
            )
    # This run directory is new: no human work exists while the runner writes it.
    reviews = []
    for row in rows:
        immutable = {
            k: row[k]
            for k in (
                "sample_id",
                "category",
                "status",
                "question",
                "answer",
                "citations",
                "relevant_sources",
                "expected_answer",
                "expected_behavior",
            )
        }
        reviews.append(
            {
                **immutable,
                "sample_sha256": digest_json(immutable),
                "review_status": "draft",
                "reviewed_by": None,
                "reviewed_at": None,
                "claims": [],
                "correct_refusal": None,
                "correct_clarification": None,
            }
        )
    (folder / "answers_review.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reviews),
        encoding="utf-8",
    )


async def execute(
    runtime: RagRuntime,
    user: str,
    bundle: Bundle,
    folder: Path,
    *,
    cases: list[Case],
    modes: list[SearchMode],
    budget: RunBudget,
    evidence_kind: str,
    protocol: str = "retrieval_comparison",
    seed: int = 73,
) -> Path:
    """Use equal inputs for core comparisons and separate Agent functional runs."""
    if runtime.settings.memory_enabled:
        raise ValueError("EVAL_MEMORY_MUST_BE_DISABLED")
    if not 1 <= len(cases) <= 50 or budget.maximum > 240 or not 0 <= budget.maximum:
        raise ValueError("EVAL_LIMIT_INVALID")
    folder.mkdir(parents=True, exist_ok=False)
    rows = [_pending(c, mode, []) for c in cases for mode in modes]
    manifest: dict[str, Any] = {
        "status": "partial",
        "protocol_version": PROTOCOL_VERSION,
        "evidence_kind": evidence_kind,
        "protocol": protocol,
        "formal": False,
        "formal_eligible": evidence_kind == "live"
        and len(cases) == 50
        and modes == MODES
        and protocol == "retrieval_comparison"
        and all(c.review_status == "human_approved" for c in cases),
        "started_at": datetime.now(UTC).isoformat(),
        "seed": seed,
        "modes": modes,
        "questions": len(cases),
        "dataset_sha256": hashlib.sha256(bundle.path.read_bytes()).hexdigest(),
        "corpus_manifest": bundle.manifest,
        "source_sha256": source_fingerprint(),
        "memory_enabled": False,
        "chunking": CHUNKING,
        "models": {
            "chat_requested": runtime.settings.chat_model,
            "embedding_requested": runtime.settings.embedding_model,
            "embedding_dimension": runtime.settings.embedding_dimension,
            "embedding_version": runtime.settings.embedding_version,
            "chat_endpoint_sha256": hashlib.sha256(
                runtime.settings.chat_base_url.encode()
            ).hexdigest(),
            "embedding_endpoint_sha256": hashlib.sha256(
                runtime.settings.embedding_base_url.encode()
            ).hexdigest(),
        },
        "retrieval_algorithms": {
            "bm25_tokenizer": "han-bigram-v1",
            "bm25_k1": 1.5,
            "bm25_b": 0.75,
            "rrf_k": 60,
            "chat_temperature": 0,
        },
        "parameters": {
            k: getattr(runtime.settings, k)
            for k in (
                "retrieval_top_k",
                "search_candidate_k",
                "min_similarity",
                "bm25_max_chunks",
                "bm25_max_bytes",
                "rerank_enabled",
                "rerank_timeout_seconds",
                "max_context_tokens",
                "context_output_tokens",
                "max_retries",
                "request_timeout_seconds",
                "call_timeout_seconds",
                "agent_max_steps",
                "agent_max_chat_calls",
            )
        },
        "max_chat_calls": budget.maximum,
        "logical_chat_calls": 0,
        "stop_reason": None,
        "ingestion_usage": [],
        "returned_models": {"chat": [], "embedding": []},
        "latency_boundary": "per-sample: search/revalidate/rerank plus answer; excludes ingestion and cleanup; sequential mode samples",
        "execution_order": [],
    }
    observations: list[dict[str, Any]] = []
    obs_token = current_observations.set(observations)
    export(folder, rows, manifest, cases)
    (folder / "dataset_snapshot.jsonl").write_text(
        bundle.path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    try:
        mapping = await import_and_map(runtime, user, bundle, folder)
        manifest["source_to_chunk_id"] = mapping
        manifest["ingestion_usage"] = list(observations)
        for row in rows:
            case = next(c for c in cases if c.id == row["id"])
            row["gold_ids"] = [mapping[s.identity()] for s in case.relevant_sources]
        generator = random.Random(seed)
        order: list[tuple[Case, SearchMode]] = []
        for case in cases:
            shuffled = list(modes)
            generator.shuffle(shuffled)
            order.extend((case, mode) for mode in shuffled)
        for case, mode in order:
            if monotonic() >= budget.deadline or budget.calls >= budget.maximum:
                budget.stop_reason = (
                    "EVAL_TIME_LIMIT"
                    if monotonic() >= budget.deadline
                    else "EVAL_CHAT_LIMIT"
                )
                break
            row = next(r for r in rows if r["id"] == case.id and r["mode"] == mode)
            manifest["execution_order"].append(row["sample_id"])
            offset = len(observations)
            started = perf_counter()
            call_budget = CallBudget(runtime.settings.agent_max_chat_calls)
            ctx = GraphContext(
                runtime,
                user,
                mode,
                call_budget,
                min(
                    budget.deadline,
                    monotonic() + runtime.settings.request_timeout_seconds,
                ),
            )
            ctx_token = current_execution.set(ctx)
            call_token = current_budget.set(call_budget)
            stage, stage_started = "retrieval", perf_counter()
            try:
                async with asyncio.timeout(max(0, ctx.deadline - monotonic())):
                    with tracing_context(enabled=False):
                        if protocol == "agent_regression":
                            if case.history:
                                raise AppError(
                                    "EVAL_AGENT_HISTORY_UNSUPPORTED",
                                    "Agent 回归不隐式注入历史。",
                                    422,
                                )
                            response = await ConversationService(runtime).chat(
                                user,
                                ChatRequest(
                                    message=case.question,
                                    retrieval_mode=mode,
                                    memory_enabled=False,
                                ),
                                uuid4().hex,
                                uuid4().hex,
                            )
                            row.update(
                                answer=response.answer,
                                citations=[c.model_dump() for c in response.citations],
                                reason=response.reason,
                                thread_id=response.thread_id,
                                agent_steps=response.agent_steps,
                                effective_mode=response.retrieval.get(
                                    "effective_modes"
                                ),
                                fallback_reasons=response.retrieval.get(
                                    "fallback_reasons", []
                                ),
                                search_status="not_run",
                            )
                        else:
                            row["thread_id"] = uuid4().hex
                            found = await SearchService(runtime).search(
                                user, case.question, mode
                            )
                            row.update(
                                retrieved_ids=[
                                    d.metadata["chunk_id"] for d in found.documents
                                ],
                                search_status="success",
                                effective_mode=found.effective_mode,
                                fallback_reasons=found.fallback_reasons,
                                timings_ms=dict(found.timings_ms),
                            )
                            partial = any(
                                report["stage"] == "rerank"
                                and report["dropped_documents"] > 0
                                for report in call_budget.reports
                            )
                            row["rerank_complete"] = (
                                mode == "hybrid_rerank"
                                and found.effective_mode == "hybrid_rerank"
                                and not partial
                            )
                            if partial:
                                row["fallback_reasons"] = [
                                    *row["fallback_reasons"],
                                    "RERANK_PARTIAL_CONTEXT",
                                ]
                            stage, stage_started = "answer", perf_counter()
                            history = [
                                (HumanMessage if h.role == "human" else AIMessage)(
                                    content=h.content
                                )
                                for h in case.history
                            ]
                            answer = await runtime.answer(
                                user,
                                found.documents,
                                [*history, HumanMessage(content=case.question)],
                                query=case.question,
                            )
                            row.update(
                                answer=str(answer["messages"][-1].content),
                                citations=answer["citations"],
                                reason=answer.get("reason"),
                            )
                            row["timings_ms"]["answer"] = (
                                perf_counter() - stage_started
                            ) * 1000
                        # Citation membership/authority is a structural check, not assertion support.
                        ids = [c["chunk_id"] for c in row["citations"]]
                        current = await runtime.metadata.evidence(user, ids)
                        valid = {d.metadata["chunk_id"] for d in current}
                        for citation in row["citations"]:
                            citation["valid"] = citation["chunk_id"] in valid and (
                                protocol == "agent_regression"
                                or citation["chunk_id"] in row["retrieved_ids"]
                            )
                        row["status"] = "success"
            except (Exception, asyncio.CancelledError) as exc:
                if isinstance(exc, asyncio.CancelledError):
                    budget.stop_reason = "CANCELLED"
                row["status"] = "failed"
                row["error_code"] = (
                    exc.code
                    if isinstance(exc, AppError)
                    else "TIMEOUT"
                    if isinstance(exc, TimeoutError)
                    else "EVAL_SAMPLE_FAILED"
                )
                if row["search_status"] == "not_run" and protocol != "agent_regression":
                    row["search_status"] = "failed"
                row["timings_ms"][stage] = (perf_counter() - stage_started) * 1000
            finally:
                current_execution.reset(ctx_token)
                current_budget.reset(call_token)
                row["timings_ms"]["total"] = (perf_counter() - started) * 1000
                row["context_reports"] = call_budget.reports
                row["usage"] = {
                    kind: [o for o in observations[offset:] if o["kind"] == kind]
                    for kind in ("chat", "embedding")
                }
                manifest["logical_chat_calls"] = budget.calls
                export(folder, rows, manifest, cases)
            if budget.stop_reason:
                break
        manifest["status"] = (
            "completed" if all(r["status"] != "not_run" for r in rows) else "partial"
        )
        manifest["stop_reason"] = budget.stop_reason
    except (Exception, asyncio.CancelledError) as exc:
        manifest["stop_reason"] = (
            exc.code if isinstance(exc, AppError) else "EVAL_SETUP_FAILED"
        )
        if "source_to_chunk_id" not in manifest:
            manifest["ingestion_usage"] = list(observations)
    finally:
        current_observations.reset(obs_token)
        manifest["logical_chat_calls"] = budget.calls
        manifest["finished_at"] = datetime.now(UTC).isoformat()
        manifest["formal"] = (
            manifest["formal_eligible"] and manifest["status"] == "completed"
        )
        manifest["returned_models"] = {
            kind: sorted(
                {
                    o["returned_model"]
                    for o in observations
                    if o["kind"] == kind and o.get("returned_model")
                }
            )
            for kind in ("chat", "embedding")
        }
        export(folder, rows, manifest, cases)
    return folder
