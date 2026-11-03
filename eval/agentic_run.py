"""Compare fixed single-pass, legacy and adaptive policies with explicit execution modes."""

import argparse
import asyncio
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, perf_counter
from typing import Any
from uuid import uuid4

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from eval.agentic_data import AgenticCase, parse_cases, summarize_records
from eval.agentic_fixtures import AgenticProvider, AgenticVectors
from eval.models import digest_json
from eval.runner import BoundedProvider, RunBudget, source_fingerprint
from retrieval_graph.context.calls import CallBudget, current_budget
from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.graph_context import GraphContext, current_execution
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.search.models import SearchMode
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import (
    Base,
    ConversationRow,
    DocumentRow,
    MessageRow,
    TurnRow,
)
from retrieval_graph.storage.sql import MetadataStore

POLICIES = ("single_pass", "legacy", "adaptive")


async def single_pass(
    runtime: RagRuntime, user: str, question: str, mode: SearchMode
) -> dict[str, Any]:
    """Retrieve exactly once and use the same grounded answerer without agent planning."""
    budget = CallBudget(runtime.settings.agent_max_chat_calls)
    context = GraphContext(
        runtime,
        user,
        mode,
        budget,
        monotonic() + runtime.settings.request_timeout_seconds,
    )
    token, budget_token = current_execution.set(context), current_budget.set(budget)
    try:
        async with asyncio.timeout(runtime.settings.request_timeout_seconds):
            result = await SearchService(runtime).search(user, question, mode)
            response = await runtime.answer(
                user, result.documents, [HumanMessage(content=question)]
            )
            return {
                "answer": str(response["messages"][-1].content),
                "citations": response.get("citations", []),
                "reason": response.get("reason"),
                "outcome": "answered"
                if response.get("citations")
                else "insufficient_evidence",
                "agent_steps": 1,
                "tokens_in": budget.tokens_in,
                "tokens_out": budget.tokens_out,
                "retrieval": {
                    "requested_mode": mode,
                    "effective_modes": [result.effective_mode],
                    "fallback_reasons": result.fallback_reasons,
                },
            }
    finally:
        current_execution.reset(token)
        current_budget.reset(budget_token)


def contract(case: AgenticCase, response: dict[str, Any]) -> bool:
    """Check only draft outcome, exact terms and cited filenames, not semantic truth."""
    observed = response.get("outcome") or (
        "answered" if response.get("citations") else "insufficient_evidence"
    )
    text = response.get("answer", "").lower()
    cited = {c["filename"] for c in response.get("citations", [])}
    return (
        observed == case.expected_outcome
        and all(t.lower() in text for t in case.expected_terms)
        and set(case.expected_sources) <= cited
    )


async def cleanup(
    runtime: RagRuntime, user: str, documents: list[str], *, live: bool
) -> dict[str, Any]:
    """Clean only this run's random user and collection, preserving other projects."""
    complete = True
    try:
        threads = await runtime.conversations.list_threads(user, limit=100)
        for item in threads["conversations"]:
            await ConversationService(runtime).delete(user, item["thread_id"])
        async with runtime.metadata.session() as session:
            documents = list(
                await session.scalars(
                    select(DocumentRow.document_id).where(DocumentRow.user_id == user)
                )
            )
        for doc in documents:
            await runtime.delete_document(user, doc)
        async with runtime.metadata.session() as session:
            await session.execute(delete(MessageRow).where(MessageRow.user_id == user))
            await session.execute(delete(TurnRow).where(TurnRow.user_id == user))
            await session.execute(
                delete(ConversationRow).where(ConversationRow.user_id == user)
            )
    except Exception:
        complete = False
    if live:
        try:
            vectors = runtime.vectors
            if isinstance(vectors, MilvusStore) and await vectors._call(
                "has_collection", collection_name=runtime.settings.milvus_collection
            ):
                await vectors._call(
                    "drop_collection",
                    collection_name=runtime.settings.milvus_collection,
                )
        except Exception:
            complete = False
    return {"owned_resources_cleaned": complete}


async def run_agentic_comparison(
    cases: Path,
    policies: tuple[str, ...] = POLICIES,
    *,
    live: bool,
    output: Path = Path("data/agentic-eval"),
    max_cases: int = 20,
    max_chat_calls: int = 720,
    max_seconds: int = 1200,
    mode: SearchMode = "dense",
) -> Path:
    """Execute every planned sample or explicitly record a failed/skipped record."""
    if (
        not policies
        or len(set(policies)) != len(policies)
        or not set(policies) <= set(POLICIES)
    ):
        raise ValueError("Unknown or duplicate policy")
    if (
        not 1 <= max_cases <= 20
        or not 1 <= max_chat_calls <= 1000
        or not 10 <= max_seconds <= 3600
    ):
        raise ValueError("Use bounded cases, calls and runtime")
    raw_cases = cases.read_bytes()
    selected = parse_cases(raw_cases)[:max_cases]
    root = Path.cwd().resolve()
    output = output.resolve()
    if not any(
        output.is_relative_to(root / base) for base in ("data", "private-evidence")
    ):
        raise ValueError("Use a private data or evidence output folder")
    folder = output / (
        datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:8]
    )
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "cases.jsonl").write_bytes(raw_cases)
    budget = RunBudget(max_chat_calls, monotonic() + max_seconds)
    user = "agentic_" + uuid4().hex
    if live:
        base = Settings()
        dsn = make_url(base.require_storage()).set(database="tracemind_rag_test")
        settings = base.model_copy(
            update={
                "mysql_dsn": SecretStr(dsn.render_as_string(hide_password=False)),
                "milvus_collection": "tracemind_agentic_" + uuid4().hex[:12],
                "memory_enabled": False,
                "mcp_read_enabled": False,
                "rate_limit_enabled": False,
                "observability_enabled": False,
            }
        )
        provider: Any = CompatibleProvider(settings)
        vectors: Any = MilvusStore(settings)
        checkpointer: Any = None
    else:
        options: dict[str, Any] = {
            "_env_file": None,
            "mysql_dsn": SecretStr(
                "sqlite+aiosqlite:///" + str(folder / "runtime.sqlite")
            ),
            "chat_model": "agentic-fixture",
            "embedding_model": "agentic-fixture",
            "embedding_dimension": 256,
            "memory_enabled": False,
            "observability_enabled": False,
            "mcp_read_enabled": False,
            "rate_limit_enabled": False,
            "mcp_auth_tokens": {},
            "dev_auth_tokens": {},
        }
        settings = Settings(**options)
        provider, vectors, checkpointer = (
            AgenticProvider(),
            AgenticVectors(),
            InMemorySaver(),
        )
    metadata = MetadataStore(settings)
    if not live:
        async with metadata.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    runtime = RagRuntime(
        settings,
        metadata,
        vectors,
        BoundedProvider(provider, budget),
        checkpointer=checkpointer,
    )
    sources = {s.name: s for c in selected for s in c.sources}
    report: dict[str, Any] = {
        "protocol": "agentic-policy-comparison-v1",
        "evidence_kind": "supplier_execution_unreviewed"
        if live
        else "offline_fixture_validation",
        "policies": policies,
        "retrieval_mode": mode,
        "questions": len(selected),
        "planned_samples": len(selected) * len(policies),
        "dataset_sha256": hashlib.sha256(raw_cases).hexdigest(),
        "case_hashes": {c.id: c.content_sha256 for c in selected},
        "corpus_sha256": digest_json({n: s.sha256 for n, s in sources.items()}),
        "source_fingerprint": source_fingerprint(),
        "settings": {
            "chat_model": settings.chat_model,
            "embedding_model": settings.embedding_model,
            "embedding_dimension": settings.embedding_dimension,
            "top_k": settings.retrieval_top_k,
            "chunk_size": settings.chunk_size,
            "chunk_overlap": settings.chunk_overlap,
            "max_chat_calls": max_chat_calls,
            "max_seconds": max_seconds,
        },
        "human_review": "draft labels; semantic metrics remain null",
        "policy_order": "fixed cyclic rotation per case; identical corpus and settings",
        "supplier_calls": None if live else 0,
    }
    records: list[dict[str, Any]] = []
    documents: list[str] = []
    setup_error: str | None = None
    observations: list[dict[str, Any]] = []
    observation_token = current_observations.set(observations)
    try:
        await runtime.open()
        for source in sources.values():
            doc, _ = await runtime.ingest(user, source.name, source.text.encode())
            documents.append(doc["document_id"])
    except Exception as exc:
        setup_error = exc.code if isinstance(exc, AppError) else "SETUP_FAILED"
    try:
        with (folder / "records.jsonl").open("x", encoding="utf-8") as destination:
            for index, case in enumerate(selected):
                offset = index % len(policies)
                for policy in policies[offset:] + policies[:offset]:
                    record: dict[str, Any] = {
                        "case_id": case.id,
                        "category": case.category,
                        "policy": policy,
                        "status": "skipped",
                        "contract_match": False,
                        "tokens_in": None,
                        "tokens_out": None,
                        "latency_ms": None,
                    }
                    if setup_error or budget.stop_reason:
                        record["error_code"] = setup_error or budget.stop_reason
                    else:
                        started, before = perf_counter(), budget.calls
                        try:
                            budget.check()
                            runtime.settings.agent_policy = (
                                "adaptive" if policy == "adaptive" else "legacy"
                            )
                            if policy == "single_pass":
                                response = await single_pass(
                                    runtime, user, case.question, mode
                                )
                            else:
                                response = (
                                    await ConversationService(runtime).chat(
                                        user,
                                        ChatRequest(
                                            message=case.question, retrieval_mode=mode
                                        ),
                                        uuid4().hex,
                                        uuid4().hex,
                                    )
                                ).model_dump()
                            record.update(
                                status="completed",
                                response=response,
                                tokens_in=response.get("tokens_in"),
                                tokens_out=response.get("tokens_out"),
                                contract_match=contract(case, response),
                            )
                        except Exception as exc:
                            record.update(
                                status="failed",
                                error_code=exc.code
                                if isinstance(exc, AppError)
                                else "EXECUTION_FAILED",
                            )
                        record.update(
                            latency_ms=round((perf_counter() - started) * 1000, 2),
                            logical_chat_calls=budget.calls - before,
                        )
                    records.append(record)
                    destination.write(json.dumps(record, ensure_ascii=False) + "\n")
                    destination.flush()
    finally:
        report["cleanup"] = await cleanup(runtime, user, documents, live=live)
        await runtime.close()
        current_observations.reset(observation_token)
    report["supplier_http_attempts"] = {
        kind: sum(o.get("kind") == kind for o in observations)
        for kind in ("chat", "embedding")
    }
    embeddings = [o for o in observations if o.get("kind") == "embedding"]
    report["embedding_tokens_in"] = (
        sum(o["tokens_in"] for o in embeddings)
        if all(type(o.get("tokens_in")) is int for o in embeddings)
        else None
    )
    report["usage_scope"] = (
        "tokens_in/out summarize Chat usage; Embedding usage is separate; fixtures report unknown Chat usage as null"
    )
    if live:
        report["supplier_calls"] = len(observations)
    report.update(
        summary=summarize_records(records),
        by_policy={
            p: summarize_records([r for r in records if r["policy"] == p])
            for p in policies
        },
        logical_chat_calls=budget.calls,
    )
    report["status"] = (
        "completed"
        if report["summary"]["completed"] == report["planned_samples"]
        and report["cleanup"]["owned_resources_cleaned"]
        else "partial"
    )
    (folder / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (folder / "REPORT.md").write_text(
        "# 智能体策略对照记录\n\n"
        + f"证据类型：{report['evidence_kind']}。共{len(records)}个计划样本；完成{report['summary']['completed']}，失败{report['summary']['failed']}，未运行{report['summary']['skipped']}。\n\n"
        + "| 策略 | 执行完成 | 草稿机械契约匹配 |\n|---|---:|---:|\n"
        + "\n".join(
            f"| {p} | {report['by_policy'][p]['completed']} / {report['by_policy'][p]['total']} | {report['by_policy'][p]['contract_match_rate']} |"
            for p in policies
        )
        + "\n\n离线替身只验证协议。机械匹配基于未人审草稿，不等于模型准确率；引用支持、正确拒答与正确澄清语义指标均为null。原C4数据和人审记录未修改。\n",
        encoding="utf-8",
    )
    return folder


def main() -> None:
    """Require explicit mode and explicit budgets before any supplier execution."""
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--offline", action="store_true")
    selection.add_argument("--live", action="store_true")
    parser.add_argument("--cases", type=Path, default=Path("eval/agentic_cases.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("data/agentic-eval"))
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--max-chat-calls", type=int)
    parser.add_argument("--max-seconds", type=int)
    parser.add_argument(
        "--mode", choices=("dense", "hybrid", "hybrid_rerank"), default="dense"
    )
    args = parser.parse_args()
    if args.live and any(
        v is None for v in (args.max_cases, args.max_chat_calls, args.max_seconds)
    ):
        parser.error(
            "--live requires explicit --max-cases, --max-chat-calls and --max-seconds"
        )
    try:
        folder = asyncio.run(
            run_agentic_comparison(
                args.cases,
                live=args.live,
                output=args.output,
                max_cases=args.max_cases if args.max_cases is not None else 20,
                max_chat_calls=args.max_chat_calls
                if args.max_chat_calls is not None
                else 720,
                max_seconds=args.max_seconds if args.max_seconds is not None else 1200,
                mode=args.mode,
            )
        )
        result = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        sys.stdout.write(
            json.dumps(
                {
                    "status": result["status"],
                    "folder": str(folder),
                    "mode": "live" if args.live else "offline",
                }
            )
            + "\n"
        )
        if result["status"] != "completed":
            raise SystemExit(1)
    except Exception:
        sys.stdout.write(
            '{"status":"failed","code":"AGENTIC_EVAL_INVALID_OR_UNAVAILABLE"}\n'
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
