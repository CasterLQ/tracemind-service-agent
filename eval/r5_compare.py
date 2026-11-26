"""Compare three retrieval modes on one retained, unpublished R5 candidate."""

import argparse
import asyncio
import hashlib
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from eval.r5_baseline import (
    AttemptBudget,
    BudgetedProvider,
    evaluate,
    originals,
    write_json,
)
from eval.run_public_benchmark import dataset
from eval.runner import source_fingerprint
from retrieval_graph.api.app import create_app
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.manifests import active_config, require_configuration
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore


def digest(value):
    """Match the historical development-dataset receipt encoding."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def comparison_settings(base, receipt, candidate, token):
    """Reuse only the dedicated R5 namespace with matching index configuration."""
    database, collection = receipt["database"], receipt["collection"]
    identity = re.fullmatch(r"tracemind_r5_([0-9a-f]{12})_test", database)
    if identity is None or collection != "tracemind_r5_" + identity[1]:
        raise ValueError("DEDICATED_R5_NAMESPACE_REQUIRED")
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(base.require_storage())
                .set(database=database)
                .render_as_string(hide_password=False)
            ),
            "milvus_collection": collection,
            "auth_mode": "dev",
            "app_environment": "development",
            "dev_auth_tokens": {token: candidate["owner"]},
            "async_ingest_enabled": True,
            "processing_submissions_enabled": True,
            "legacy_sync_enabled": False,
            "agent_policy": receipt["policy"],
            "agent_max_chat_calls": receipt["max_chat_calls_per_question"],
            "max_retries": 0,
            "chunk_strategy": receipt["chunking"]["strategy"],
            "chunk_size": receipt["chunking"]["size"],
            "chunk_overlap": receipt["chunking"]["overlap"],
            "embedding_max_input_bytes": receipt["chunking"][
                "embedding_max_input_bytes"
            ],
            "metrics_enabled": False,
            "observability_enabled": False,
            "memory_enabled": False,
            "rate_limit_enabled": False,
            "mcp_read_enabled": False,
            "support_agent_enabled": False,
        }
    )
    if settings.chat_model != receipt["models"]["chat"]:
        raise ValueError("CHAT_MODEL_CHANGED")
    if not settings.rerank_enabled:
        raise ValueError("RERANK_MUST_BE_ENABLED")
    require_configuration(candidate["manifest"], settings)
    return settings


def query_profile(settings):
    """Snapshot an explicit allowlist without credentials, users or endpoint URLs."""
    fields = (
        "chat_model",
        "chat_thinking",
        "chat_json_mode",
        "embedding_model",
        "embedding_dimension",
        "embedding_send_dimensions",
        "embedding_max_input_bytes",
        "call_timeout_seconds",
        "request_timeout_seconds",
        "max_retries",
        "chunk_strategy",
        "chunk_size",
        "chunk_overlap",
        "embedding_batch_size",
        "retrieval_top_k",
        "min_similarity",
        "max_message_chars",
        "max_history_chars",
        "max_context_tokens",
        "context_output_tokens",
        "search_candidate_k",
        "bm25_max_chunks",
        "bm25_max_bytes",
        "rerank_enabled",
        "rerank_timeout_seconds",
        "agent_max_steps",
        "agent_policy",
        "agent_max_repeated_calls",
        "agent_max_chat_calls",
        "tool_timeout_seconds",
        "memory_enabled",
        "rate_limit_enabled",
        "support_agent_enabled",
        "mcp_read_enabled",
        "observability_enabled",
        "metrics_enabled",
        "turn_lease_seconds",
        "auth_mode",
        "app_environment",
        "async_ingest_enabled",
        "processing_submissions_enabled",
        "legacy_sync_enabled",
    )
    profile = {name: getattr(settings, name) for name in fields}
    url = make_url(settings.require_storage())
    profile.update(
        embedding_version=settings.embedding_version,
        active_index_config=active_config(settings),
        collection=settings.milvus_collection,
        database_target_sha256=hashlib.sha256(
            f"{url.host}|{url.port}|{url.database}".encode()
        ).hexdigest(),
        chat_endpoint_sha256=hashlib.sha256(
            settings.chat_base_url.encode()
        ).hexdigest(),
        embedding_endpoint_sha256=hashlib.sha256(
            settings.embedding_base_url.encode()
        ).hexdigest(),
    )
    return profile


def summarize(rows, observations):
    """Keep mechanical diagnostics separate from unfilled semantic annotations."""
    latencies = sorted(row["latency_seconds"] for row in rows)
    modes, fallbacks, reasons = Counter(), Counter(), Counter()
    for row in rows:
        answer = row.get("answer", {})
        metadata = answer.get("retrieval", {})
        modes.update(metadata.get("effective_modes", []))
        fallbacks.update(metadata.get("fallback_reasons", []))
        if answer.get("reason"):
            reasons[answer["reason"]] += 1
    return {
        "questions_attempted": len(rows),
        "normal_responses": sum(r["status"] == "success" for r in rows),
        "errors": dict(Counter(r["error_code"] for r in rows if r.get("error_code"))),
        "answerable_questions": sum(r["kind"] == "answer" for r in rows),
        "expected_source_hits": sum(r.get("expected_source_hit") is True for r in rows),
        "directive_coverage_hits": sum(
            r.get("required_directives_covered") is True for r in rows
        ),
        "effective_modes": dict(modes),
        "fallback_reasons": dict(fallbacks),
        "answer_reasons": dict(reasons),
        "scope_violations": sum(r.get("scope_correct") is False for r in rows),
        "p50_seconds": latencies[math.ceil(len(rows) * 0.50) - 1] if rows else None,
        "p95_seconds": latencies[math.ceil(len(rows) * 0.95) - 1] if rows else None,
        "semantic_correctness": None,
        "claim_support_rate": None,
        "human_review": "pending",
        "cost_amount": None,
        "usage": {
            kind: {
                "http_observations": sum(r["kind"] == kind for r in observations),
                "tokens_in_known": sum(
                    r.get("tokens_in") or 0 for r in observations if r["kind"] == kind
                ),
                "tokens_out_known": sum(
                    r.get("tokens_out") or 0 for r in observations if r["kind"] == kind
                ),
                "missing_usage_attempts": sum(
                    r.get("tokens_in") is None
                    for r in observations
                    if r["kind"] == kind
                ),
            }
            for kind in ("chat", "embedding")
        },
        "returned_models": sorted(
            {r["returned_model"] for r in observations if r.get("returned_model")}
        ),
    }


async def compare(baseline, directory, protocol_path, folder):
    """Run nine named batches without rebuilding, publishing or filling human scores."""
    sources = originals(directory)
    receipt = json.loads((baseline / "receipt.json").read_text(encoding="utf-8"))
    candidate = json.loads((baseline / "candidate.json").read_text(encoding="utf-8"))
    protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
    if protocol.get("threshold_approval") != "user_confirmed_2026-11-14":
        raise ValueError("THRESHOLD_APPROVAL_REQUIRED")
    cases = dataset()[0]["questions"]
    if digest(cases) != receipt["development_questions_sha256"]:
        raise ValueError("DEVELOPMENT_QUESTIONS_CHANGED")
    if {s["filename"]: s["sha256"] for s in sources} != receipt["source_sha256"]:
        raise ValueError("SOURCE_RECEIPT_MISMATCH")
    folder = folder.resolve()
    if not folder.is_relative_to(Path.cwd().resolve() / "private-evidence"):
        raise ValueError("Use the ignored private-evidence directory")
    folder.mkdir(parents=True, exist_ok=False)
    token = uuid4().hex
    settings = comparison_settings(Settings(), receipt, candidate, token)
    profile = query_profile(settings)
    # Keep the final holdout reserve outside this development-only run.
    remaining_chat = 1504 - receipt["attempts"]["chat"]
    remaining_embedding = 668 - receipt["attempts"]["embedding"]
    total_budget = AttemptBudget(
        folder, chat=remaining_chat, embedding=remaining_embedding, seconds=16200
    )
    provider = BudgetedProvider(settings, total_budget)
    runtime = RagRuntime(
        settings, MetadataStore(settings), MilvusStore(settings), provider
    )
    observations = []
    context_token = current_observations.set(observations)
    batches = []
    report = {
        "status": "running",
        "baseline": str(baseline),
        "kb": candidate["kb"],
        "version_id": candidate["version_id"],
        "manifest_hash": candidate["manifest_hash"],
        "source_code_sha256": source_fingerprint(),
        "protocol_sha256": hashlib.sha256(protocol_path.read_bytes()).hexdigest(),
        "development_questions_sha256": digest(cases),
        "modes": ["dense", "hybrid", "hybrid_rerank"],
        "repeats": 3,
        "order": "round-robin by repeat, then dense/hybrid/hybrid_rerank",
        "execution": "in-process candidate query service with real MySQL/Milvus/checkpoints/models",
        "candidate_review": "pending",
        "publication": "unpublished",
        "models": receipt["models"],
        "settings": profile,
        "settings_sha256": digest(profile),
        "batches": batches,
    }
    write_json(folder / "receipt.json", report)
    write_json(folder / "protocol.json", protocol)
    try:
        async with asyncio.timeout(16200):
            app = create_app(runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://r5-comparison",
                    headers={"Authorization": "Bearer " + token},
                ) as client:
                    for repeat in range(1, 4):
                        for mode in report["modes"]:
                            batch_folder = folder / f"{mode}-{repeat:02}"
                            batch_folder.mkdir()
                            budget = AttemptBudget(batch_folder, parent=total_budget)
                            provider.budget = budget
                            before = len(observations)
                            rows = []
                            termination_reason = None
                            try:
                                async with asyncio.timeout(1800):
                                    rows = await evaluate(
                                        client,
                                        runtime,
                                        candidate,
                                        cases,
                                        batch_folder,
                                        mode=mode,
                                    )
                            except TimeoutError:
                                termination_reason = "EVAL_TIME_LIMIT"
                                raise
                            except asyncio.CancelledError:
                                termination_reason = "EVAL_CANCELLED"
                                raise
                            finally:
                                if (batch_folder / "results.json").exists():
                                    rows = json.loads(
                                        (batch_folder / "results.json").read_text(
                                            encoding="utf-8"
                                        )
                                    )
                                usage = observations[before:]
                                result = {
                                    "mode": mode,
                                    "repeat": repeat,
                                    "manifest_hash": candidate["manifest_hash"],
                                    "attempts_reserved": budget.attempts.copy(),
                                    "termination_reason": termination_reason,
                                    **summarize(rows, usage),
                                }
                                result["status"] = (
                                    "completed"
                                    if len(rows) == 25
                                    and all(r["status"] == "success" for r in rows)
                                    else "partial"
                                )
                                write_json(batch_folder / "receipt.json", result)
                                write_json(batch_folder / "usage.json", usage)
                                batches.append(result)
                                write_json(folder / "receipt.json", report)
                                print(
                                    json.dumps(
                                        {
                                            k: result[k]
                                            for k in (
                                                "mode",
                                                "repeat",
                                                "status",
                                                "questions_attempted",
                                                "normal_responses",
                                                "expected_source_hits",
                                                "attempts_reserved",
                                            )
                                        }
                                    ),
                                    flush=True,
                                )
                            if any(
                                r.get("error_code", "").startswith("EVAL_")
                                or r.get("error_code")
                                in {
                                    "MANIFEST_INVALID",
                                    "CHECK_CHANGED",
                                    "MODEL_REJECTED",
                                }
                                for r in rows
                            ):
                                report["status"] = "partial"
                                report["stop_reason"] = "batch safety or budget stop"
                                return report
            report["status"] = (
                "completed"
                if all(b["status"] == "completed" for b in batches)
                else "partial"
            )
    except TimeoutError:
        report.update(status="partial", error_code="EVAL_TIME_LIMIT")
    except asyncio.CancelledError:
        report.update(status="partial", error_code="EVAL_CANCELLED")
        raise
    except Exception as exc:
        report.update(
            status="partial", error_code=getattr(exc, "code", type(exc).__name__)
        )
    finally:
        await runtime.close()
        current_observations.reset(context_token)
        report["attempts_reserved"] = total_budget.attempts
        write_json(folder / "usage.json", observations)
        write_json(folder / "receipt.json", report)
    return report


def main():
    """Require explicit live execution and new private output."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--originals", type=Path, required=True)
    parser.add_argument("--protocol", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    with asyncio.Runner(loop_factory=factory) as runner:
        result = runner.run(
            compare(args.baseline, args.originals, args.protocol, args.output)
        )
    print(
        json.dumps(
            {
                "status": result["status"],
                "batches": len(result["batches"]),
                "attempts": result["attempts_reserved"],
            }
        )
    )
    if result["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
