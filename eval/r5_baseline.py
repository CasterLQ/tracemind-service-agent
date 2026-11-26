"""Evaluate pinned Redis originals through the R4 unpublished-candidate workflow."""

import argparse
import asyncio
import hashlib
import json
import math
import sys
from pathlib import Path
from time import monotonic, perf_counter
from uuid import uuid4

import httpx
from sqlalchemy import text

from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import index_scope, session_owner
from retrieval_graph.knowledge_service import KnowledgeService
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.storage.manifests import require_configuration, verify_hash
from retrieval_graph.version_service import VersionService


def write_json(path, value):
    """Replace a run-local checkpoint atomically without exporting credentials."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(path)


def originals(directory):
    """Verify immutable upstream bytes before provisioning resources or making calls."""
    manifest = json.loads(
        (Path(__file__).parent / "public_sources.json").read_text(encoding="utf-8")
    )
    result = []
    for source in manifest["sources"]:
        filename = f"redis-{source['tag']}-redis-conf.txt"
        content = (directory / filename).read_bytes()
        if hashlib.sha256(content).hexdigest() != source["upstream_sha256"]:
            raise ValueError("SOURCE_HASH_MISMATCH")
        result.append(
            {
                "filename": filename,
                "version": source["tag"],
                "content": content,
                "sha256": source["upstream_sha256"],
                "upstream_url": source["url"],
            }
        )
    return result


class AttemptBudget:
    """Reserve real HTTP attempts, including failures, before supplier contact."""

    def __init__(self, folder, *, chat=150, embedding=64, seconds=1800, parent=None):
        if min(chat, embedding, seconds) <= 0:
            raise ValueError("Budgets must be positive")
        self.folder = folder
        self.limits = {"chat": chat, "embedding": embedding}
        self.attempts = {"chat": 0, "embedding": 0}
        self.deadline = monotonic() + seconds
        self.seconds = seconds
        self.parent = parent

    def reserve(self, kind):
        """Keep rejected attempts out of transport and preserve the consumed budget."""
        budgets = [self]
        if self.parent is not None:
            budgets.append(self.parent)
        now = monotonic()
        for budget in budgets:
            if now >= budget.deadline:
                raise AppError("EVAL_TIME_LIMIT", "评估时间上限已达。", 429)
            if budget.attempts[kind] >= budget.limits[kind]:
                raise AppError(
                    "EVAL_" + kind.upper() + "_LIMIT", "评估请求上限已达。", 429
                )
        for budget in budgets:
            budget.attempts[kind] += 1
            write_json(
                budget.folder / "budget.json",
                {
                    "attempts": budget.attempts,
                    "limits": budget.limits,
                    "maximum_seconds": budget.seconds,
                },
            )


class BudgetedProvider(CompatibleProvider):
    """Apply the same attempt cap to ingestion, checking and online generation."""

    def __init__(self, settings, budget, client=None):
        super().__init__(settings, client=client)
        self.budget = budget

    async def _send(self, kind, url, key, payload):
        self.budget.reserve(kind)
        return await super()._send(kind, url, key, payload)


async def request_json(client, method, path, **kwargs):
    """Preserve safe HTTP error codes while excluding raw error bodies."""
    response = await client.request(method, path, **kwargs)
    if not response.is_success:
        code = response.json().get("error", {}).get("code", "EVAL_HTTP_ERROR")
        raise AppError(code, "评估HTTP步骤失败。", response.status_code)
    return response.json()


async def build_candidate(client, runtime, user, sources, questions, folder, *, recipe=None):
    """Create real HTTP originals/jobs and seal an unpublished evaluation candidate."""
    library = await request_json(
        client,
        "POST",
        "/api/knowledge-bases",
        json={"name": "R5 Redis originals baseline", **({"recipe": recipe} if recipe else {})},
    )
    kb = library["knowledge_base_id"]
    source_ids = {}
    for source in sources:
        if hashlib.sha256(source["content"]).hexdigest() != source["sha256"]:
            raise ValueError("SOURCE_HASH_MISMATCH")
        uploaded = await request_json(
            client,
            "POST",
            f"/api/knowledge-bases/{kb}/sources",
            files={"file": (source["filename"], source["content"], "text/plain")},
            data={"knowledge_model": "redis", "knowledge_version": source["version"]},
        )
        source_ids[source["version"]] = uploaded["source_id"]
    samples = []
    for version, sid in source_ids.items():
        question = next(
            q
            for q in questions
            if q["kind"] == "answer" and q["knowledge_version"] == version
        )
        samples.append({"question": question["question"], "source_id": sid})
    version = await request_json(
        client,
        "POST",
        f"/api/knowledge-bases/{kb}/versions",
        json={
            "name": "R5 Dense candidate",
            "source_ids": list(source_ids.values()),
            "samples": samples,
        },
    )
    vid = version["version_id"]
    executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.embedding_client
    )

    async def task(kind, body=None):
        job = await request_json(
            client,
            "POST",
            f"/api/v2/knowledge-bases/{kb}/versions/{vid}/{kind}-jobs",
            json=body,
            headers={"Idempotency-Key": uuid4().hex},
        )
        await executor.execute(job["job_id"])
        status = await request_json(
            client, "GET", f"/api/v2/knowledge-bases/{kb}/jobs/{job['job_id']}"
        )
        if status["status"] != "completed":
            raise AppError(
                status.get("last_error") or "EVAL_JOB_FAILED",
                "评估候选任务未完成。",
                409,
            )
        return job["job_id"]

    preview = await task("preview")
    build = await task("build", {"preview_job_id": preview})
    check = await task("check")
    listing = await request_json(client, "GET", f"/api/knowledge-bases/{kb}/versions")
    sealed = next(v for v in listing["versions"] if v["version_id"] == vid)
    candidate = {
        "kb": kb,
        "version_id": vid,
        "owner": user,
        "manifest_hash": sealed["manifest_hash"],
        "manifest": sealed["manifest"],
        "check": sealed["check"],
        "jobs": {"preview": preview, "build": build, "check": check},
        "source_ids": source_ids,
        "review_status": "pending",
        "publication_status": "unpublished",
        "offline_execution": "inline PipelineExecutor on evaluation host",
    }
    write_json(folder / "candidate.json", candidate)
    return candidate


async def evaluate(client, runtime, candidate, questions, folder, *, mode="dense"):
    """Use the normal query service with explicit administrative candidate binding."""
    versions = VersionService(KnowledgeService(runtime))
    kb, vid, user = candidate["kb"], candidate["version_id"], candidate["owner"]

    async def authorized(session):
        row = await versions.row(session, user, kb, vid, "admin")
        manifest = verify_hash(row)
        if row.manifest_hash != candidate["manifest_hash"]:
            raise AppError("CHECK_CHANGED", "评估候选manifest已变化。", 409)
        require_configuration(manifest, runtime.settings)

    service = ConversationService(runtime, authorize_commit=authorized)
    principal = session_owner(kb, user)
    results = []
    observations = current_observations.get()
    binding = index_scope.set((kb, vid))
    try:
        for question in questions:
            started = perf_counter()
            before = len(observations) if observations is not None else 0
            row = {
                "id": question["id"],
                "kind": question["kind"],
                "question": question["question"],
                "knowledge_version": question["knowledge_version"],
                "manifest_hash": candidate["manifest_hash"],
                "status": "failed",
                "human_review": {
                    "correct_answer": None,
                    "all_claims_supported": None,
                    "correct_refusal": None,
                },
            }
            cancellation = None
            try:
                async with runtime.metadata.uow() as session:
                    await authorized(session)
                answer = await service.chat(
                    principal,
                    ChatRequest(
                        message=question["question"],
                        memory_enabled=False,
                        knowledge_model="redis"
                        if question["knowledge_version"]
                        else None,
                        knowledge_version=question["knowledge_version"],
                        retrieval_mode=mode,
                    ),
                    uuid4().hex,
                    uuid4().hex,
                )
                response = answer.model_dump(mode="json")
                row.update(status="success", answer=response, source_blocks=[])
                reason = response.get("reason") or ""
                if reason.startswith("eval_"):
                    raise AppError(reason.upper(), "评估预算已耗尽。", 429)
                citations = response["citations"]
                row["scope_correct"] = all(
                    c.get("knowledge_model") == "redis"
                    and (
                        c.get("knowledge_version") == question["knowledge_version"]
                        if question["knowledge_version"]
                        else c.get("knowledge_version") in candidate["source_ids"]
                    )
                    for c in citations
                )
                if not row["scope_correct"]:
                    raise AppError("EVAL_SCOPE_VIOLATION", "评估发现跨版本引用。", 409)
                row["citations_readable"] = True
                for citation in citations:
                    block = await request_json(
                        client,
                        "GET",
                        f"/api/knowledge-bases/{kb}/conversations/{response['thread_id']}/turns/{response['turn_id']}/citations/{citation['chunk_id']}",
                    )
                    row["source_blocks"].append(block)
                expected = None
                if question["kind"] == "answer":
                    expected = next(
                        d["document_id"]
                        for d in candidate["manifest"]["documents"]
                        if d["source_id"]
                        == candidate["source_ids"][question["knowledge_version"]]
                    )
                row["expected_source_hit"] = (
                    any(c["document_id"] == expected for c in citations)
                    if question["kind"] == "answer"
                    else None
                )
                row["required_directives_covered"] = (
                    all(
                        any(key in block["text"] for block in row["source_blocks"])
                        for key in question.get("required_directives", [])
                    )
                    if question["kind"] == "answer"
                    else None
                )
            except asyncio.CancelledError as exc:
                cancellation = exc
                row.update(status="failed", error_code="EVAL_CANCELLED")
            except Exception as exc:
                row.update(
                    status="failed",
                    error_code=exc.code
                    if isinstance(exc, AppError)
                    else type(exc).__name__,
                )
            row["latency_seconds"] = round(perf_counter() - started, 3)
            row["attempts"] = observations[before:] if observations is not None else []
            results.append(row)
            write_json(folder / "results.json", results)
            if cancellation is not None:
                raise cancellation
            if row.get("error_code", "").startswith("EVAL_") or row.get(
                "error_code"
            ) in {"MANIFEST_INVALID", "CHECK_CHANGED", "MODEL_REJECTED"}:
                break
    finally:
        index_scope.reset(binding)
    return results


async def live_run(directory, folder, *, maximum_questions=25):
    """Provision only a fresh owned schema/collection and retain auditable evidence."""
    from alembic import command
    from alembic.config import Config
    from pydantic import SecretStr
    from sqlalchemy.engine import make_url
    from sqlalchemy.ext.asyncio import create_async_engine

    from eval.run_public_benchmark import dataset
    from eval.runner import source_fingerprint
    from retrieval_graph.api.app import create_app
    from retrieval_graph.services import RagRuntime
    from retrieval_graph.settings import Settings
    from retrieval_graph.storage.checkpoints import CheckpointAdapter
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.sql import MetadataStore

    sources = originals(directory)
    questions, _ = dataset()
    cases = questions["questions"][:maximum_questions]
    root = Path.cwd().resolve()
    folder = folder.resolve()
    if not folder.is_relative_to(root / "private-evidence"):
        raise ValueError("Use the ignored private-evidence directory")
    folder.mkdir(parents=True, exist_ok=False)
    base = Settings()
    identity = uuid4().hex[:12]
    database, collection = (
        "tracemind_r5_" + identity + "_test",
        "tracemind_r5_" + identity,
    )
    user, other = "r5_admin_" + identity, "r5_other_" + identity
    token, other_token = uuid4().hex, uuid4().hex
    url = make_url(base.require_storage())
    if url.drivername != "mysql+asyncmy":
        raise ValueError("R5 live baseline requires MySQL")
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                url.set(database=database).render_as_string(hide_password=False)
            ),
            "milvus_collection": collection,
            "auth_mode": "dev",
            "app_environment": "development",
            "dev_auth_tokens": {token: user, other_token: other},
            "async_ingest_enabled": True,
            "processing_submissions_enabled": True,
            "legacy_sync_enabled": False,
            "agent_policy": "adaptive",
            "agent_max_chat_calls": 6,
            "max_retries": 0,
            "chunk_strategy": "structure",
            "chunk_size": 1000,
            "chunk_overlap": 150,
            "metrics_enabled": False,
            "observability_enabled": False,
            "memory_enabled": False,
            "rate_limit_enabled": False,
            "mcp_read_enabled": False,
            "support_agent_enabled": False,
        }
    )
    budget = AttemptBudget(folder)
    metadata = MetadataStore(settings)
    vectors = MilvusStore(settings)
    provider = BudgetedProvider(settings, budget)
    runtime = RagRuntime(settings, metadata, vectors, provider)
    observations = []
    observation_token = current_observations.set(observations)
    report = {
        "status": "running",
        "dataset": "25 historical development questions",
        "planned_questions": len(cases),
        "storage": "real MySQL/Milvus",
        "models": {
            "chat": settings.chat_model,
            "embedding": settings.embedding_model,
            "dimension": settings.embedding_dimension,
        },
        "mode": "dense",
        "database": database,
        "collection": collection,
        "semantic_correctness": None,
        "claim_support_rate": None,
        "human_review": "pending",
        "cost_amount": None,
        "source_sha256": {s["filename"]: s["sha256"] for s in sources},
        "execution": "in-process HTTP lifecycle, inline v2 executor, admin candidate query service",
    }
    report.update(
        source_code_sha256=source_fingerprint(),
        development_questions_sha256=hashlib.sha256(
            json.dumps(cases, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
        chunking={
            "strategy": settings.chunk_strategy,
            "size": settings.chunk_size,
            "overlap": settings.chunk_overlap,
            "embedding_max_input_bytes": settings.embedding_max_input_bytes,
        },
        policy=settings.agent_policy,
        max_chat_calls_per_question=settings.agent_max_chat_calls,
    )
    write_json(folder / "receipt.json", report)
    results = []
    try:
        async with asyncio.timeout(1800):
            admin = create_async_engine(
                url.set(database="information_schema"),
                hide_parameters=True,
                connect_args={"connect_timeout": 5},
            )
            try:
                async with admin.begin() as connection:
                    await connection.execute(
                        text(
                            f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                        )
                    )
            finally:
                await admin.dispose()
            async with metadata.engine.begin() as connection:

                def migrate(sync):
                    config = Config(str(root / "alembic.ini"))
                    config.attributes["connection"] = sync
                    command.upgrade(config, "head")

                await connection.run_sync(migrate)
            checkpoints = await CheckpointAdapter.open(settings, setup=True)
            await checkpoints.close()
            await vectors.ensure()
            app = create_app(runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://r5-evaluation",
                    headers={"Authorization": "Bearer " + token},
                ) as client:
                    candidate = await build_candidate(
                        client, runtime, user, sources, questions["questions"], folder
                    )
                    report.update(
                        kb=candidate["kb"],
                        version_id=candidate["version_id"],
                        manifest_hash=candidate["manifest_hash"],
                    )
                    write_json(folder / "receipt.json", report)
                    forbidden = await client.get(
                        f"/api/knowledge-bases/{candidate['kb']}",
                        headers={"Authorization": "Bearer " + other_token},
                    )
                    report["unauthorized_library_status"] = forbidden.status_code
                    if forbidden.status_code != 404:
                        raise AppError(
                            "EVAL_ACCESS_VIOLATION", "无权评估用户读取了知识库。", 409
                        )
                    results = await evaluate(client, runtime, candidate, cases, folder)
            report["status"] = (
                "completed"
                if len(results) == len(cases)
                and all(r["status"] == "success" for r in results)
                else "partial"
            )
    except Exception as exc:
        report.update(
            status="partial",
            error_code=exc.code if isinstance(exc, AppError) else type(exc).__name__,
        )
    finally:
        await runtime.close()
        current_observations.reset(observation_token)
        if (folder / "results.json").exists():
            results = json.loads((folder / "results.json").read_text(encoding="utf-8"))
        latencies = sorted(r["latency_seconds"] for r in results)
        report.update(
            questions_attempted=len(results),
            questions_succeeded=sum(r["status"] == "success" for r in results),
            expected_source_hits=sum(
                r.get("expected_source_hit") is True for r in results
            ),
            directive_coverage_hits=sum(
                r.get("required_directives_covered") is True for r in results
            ),
            answerable_questions=sum(q["kind"] == "answer" for q in cases),
            attempts=budget.attempts,
            p50_seconds=latencies[math.ceil(len(latencies) * 0.5) - 1]
            if latencies
            else None,
            p95_seconds=latencies[math.ceil(len(latencies) * 0.95) - 1]
            if latencies
            else None,
            returned_models=sorted(
                {r["returned_model"] for r in observations if r.get("returned_model")}
            ),
            resources="retained dedicated test schema and collection for review",
        )
        report["usage"] = {
            kind: {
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
        }
        write_json(folder / "usage.json", observations)
        write_json(folder / "receipt.json", report)
        write_json(
            folder / "answers-review.json",
            [
                {
                    "id": r["id"],
                    "question": r["question"],
                    "answer": r.get("answer"),
                    "source_blocks": r.get("source_blocks", []),
                    "human_review": r["human_review"],
                }
                for r in results
            ],
        )
    return report


def main():
    """Require an explicit live invocation and a new private run directory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--originals", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-questions", type=int, choices=range(1, 26), default=25)
    args = parser.parse_args()
    try:
        # asyncmy 0.2.17 cannot resize large receive buffers under Windows IOCP.
        # Keep the workaround local to this CLI rather than changing app policy.
        factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
        with asyncio.Runner(loop_factory=factory) as runner:
            result = runner.run(
                live_run(
                    args.originals, args.output, maximum_questions=args.max_questions
                )
            )
    except Exception as exc:
        parser.exit(1, "R5 preflight failed: " + type(exc).__name__ + "\n")
    print(
        json.dumps(
            {
                key: result.get(key)
                for key in (
                    "status",
                    "questions_attempted",
                    "questions_succeeded",
                    "attempts",
                    "error_code",
                )
            }
        )
    )
    if result["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
