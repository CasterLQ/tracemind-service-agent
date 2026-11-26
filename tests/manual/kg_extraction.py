"""Verify KG-01/02 on a new real MySQL namespace with explicitly synthetic manual text."""

import argparse
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from uuid import uuid4

import httpx
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import func, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from eval.r5_baseline import AttemptBudget, BudgetedProvider, request_json, write_json
from eval.runner import source_fingerprint
from retrieval_graph.api.app import create_app
from retrieval_graph.contracts.knowledge_graph import GraphProfile
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CheckpointAdapter
from retrieval_graph.storage.graph_extractions import GraphExtractionStore
from retrieval_graph.storage.graph_models import GraphExtractionRow
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import ReleaseRow
from scripts.extract_knowledge_graph import extract

MANUAL = """# 合成技术手册 AX-1，版本 v1

本文件为验收专用虚构资料，允许用于本项目工程测试。

设备型号 AX-1 的核心组件是滤网 F-01。
设备 AX-1 定义故障代码 E07，E07 对应错误现象“风量不足”。
故障 E07 可能涉及滤网 F-01。
出现 E07 时，建议先停机，再检查滤网 F-01。
检查滤网的对象为滤网 F-01，检查滤网之前必须停机。
""".encode()


async def run(folder):
    folder = folder.resolve()
    if not folder.is_relative_to(Path.cwd().resolve() / "private-evidence"):
        raise ValueError("Use a fresh private-evidence output directory")
    folder.mkdir(parents=True, exist_ok=False)
    identity = uuid4().hex[:12]
    database = "tracemind_kg_" + identity + "_test"
    collection = "tracemind_kg_" + identity
    actor, token = "kg_operator_" + identity, uuid4().hex
    base = Settings()
    url = make_url(base.require_storage())
    if url.drivername != "mysql+asyncmy":
        raise ValueError("Real MySQL required for this manual acceptance")
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                url.set(database=database).render_as_string(hide_password=False)
            ),
            "milvus_collection": collection,
            "auth_mode": "dev",
            "app_environment": "development",
            "dev_auth_tokens": {token: actor},
            "async_ingest_enabled": True,
            "legacy_sync_enabled": False,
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
    report = {
        "status": "running",
        "database": database,
        "collection": collection,
        "corpus_kind": "synthetic",
        "original_sha256": hashlib.sha256(MANUAL).hexdigest(),
        "original_bytes": len(MANUAL),
        "source_fingerprint": source_fingerprint(),
        "real_manual_semantic_quality": None,
        "checks": {},
    }
    write_json(folder / "receipt.json", report)
    (folder / "synthetic-manual.md").write_bytes(MANUAL)
    metadata, vectors = MetadataStore(settings), MilvusStore(settings)
    setup_budget = AttemptBudget(folder, chat=4, embedding=12, seconds=600)
    provider = BudgetedProvider(settings, setup_budget)
    runtime = RagRuntime(settings, metadata, vectors, provider)
    try:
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
                config = Config(str(Path.cwd() / "alembic.ini"))
                config.attributes["connection"] = sync
                command.upgrade(config, "head")
                assert "tm_graph_extraction_units" in inspect(sync).get_table_names()

            await connection.run_sync(migrate)
        checkpoints = await CheckpointAdapter.open(settings, setup=True)
        await checkpoints.close()
        await vectors.ensure()
        app = create_app(runtime=runtime)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://kg-acceptance",
                headers={"Authorization": "Bearer " + token},
            ) as client:
                library = await request_json(
                    client,
                    "POST",
                    "/api/knowledge-bases",
                    json={"name": "KG synthetic manual extraction"},
                )
                kb = library["knowledge_base_id"]
                uploaded = await request_json(
                    client,
                    "POST",
                    f"/api/knowledge-bases/{kb}/sources",
                    files={"file": ("kg-synthetic.md", MANUAL, "text/markdown")},
                    data={"knowledge_model": "AX-1", "knowledge_version": "v1"},
                )
                version = await request_json(
                    client,
                    "POST",
                    f"/api/knowledge-bases/{kb}/versions",
                    json={
                        "name": "KG synthetic source v1",
                        "source_ids": [uploaded["source_id"]],
                        "samples": [
                            {"question": "E07", "source_id": uploaded["source_id"]}
                        ],
                    },
                )
                vid = version["version_id"]
                executor = PipelineExecutor(settings, metadata, vectors, provider)

                async def execute(kind, body=None):
                    job = await request_json(
                        client,
                        "POST",
                        f"/api/v2/knowledge-bases/{kb}/versions/{vid}/{kind}-jobs",
                        json=body,
                        headers={"Idempotency-Key": uuid4().hex},
                    )
                    await executor.execute(job["job_id"])
                    status = await request_json(
                        client,
                        "GET",
                        f"/api/v2/knowledge-bases/{kb}/jobs/{job['job_id']}",
                    )
                    if status["status"] != "completed":
                        raise RuntimeError(
                            status.get("last_error") or "KG_SETUP_FAILED"
                        )
                    return job["job_id"]

                preview = await execute("preview")
                build = await execute("build", {"preview_job_id": preview})
                checks = await execute("check")
                report.update(kb=kb, version_id=vid, jobs=[preview, build, checks])
                write_json(folder / "receipt.json", report)
                store = GraphExtractionStore(metadata)
                chunk_ids = await store.chunks(actor, kb, vid)
                profile = GraphProfile(
                    model=settings.chat_model,
                    endpoint_hash=hashlib.sha256(
                        settings.chat_base_url.encode()
                    ).hexdigest(),
                    output_tokens=512,
                    corpus_kind="synthetic",
                    scope_confirmed=True,
                    chat_thinking=settings.chat_thinking,
                    json_mode=settings.chat_json_mode,
                )
                draft = await store.prepare(actor, kb, vid, chunk_ids[0], profile)
                old = await store.claim(actor, draft["unit_id"])
                assert await store.claim(actor, draft["unit_id"]) is None
                await store.fail(
                    old,
                    "SYNTHETIC_INTERRUPTION",
                    {"tokens_in": None, "tokens_out": None},
                )
                recovered = await store.claim(actor, draft["unit_id"])
                try:
                    await store.reserve(old, 3)
                    raise AssertionError("Old lease unexpectedly accepted")
                except Exception as exc:
                    assert getattr(exc, "code", None) == "GRAPH_SUPERSEDED"
                await store.fail(recovered, "SYNTHETIC_RECOVERY_PROBE", {})
                report["checks"].update(
                    real_mysql_claim_conflict=True,
                    old_fence_rejected=True,
                    failed_attempts_preserved=True,
                )
                # Actual provider run uses a distinct declared corpus profile so probe attempts do not consume its retry slots.
                live = await extract(
                    settings,
                    actor=actor,
                    kb=kb,
                    version=vid,
                    output=folder / "actual-model",
                    maximum_units=8,
                    maximum_http=8,
                    seconds=300,
                    corpus_kind="synthetic",
                )
                report["actual_model_run"] = {
                    key: live.get(key)
                    for key in ("status", "actual_http", "elapsed_seconds")
                }
                report["actual_model_profile_corpus_note"] = (
                    "Source is explicitly synthetic. A distinct output budget isolates the retry probe profile from the actual supplier run."
                )
                report["checks"]["model_candidate_completed"] = (
                    live["status"] == "completed"
                )
                if live["status"] == "completed":
                    repeated = await extract(
                        settings,
                        actor=actor,
                        kb=kb,
                        version=vid,
                        output=folder / "replay",
                        maximum_units=8,
                        maximum_http=8,
                        seconds=300,
                        corpus_kind="synthetic",
                    )
                    assert (
                        repeated["status"] == "completed"
                        and repeated["actual_http"] == 0
                    )
                    report["checks"]["completed_replay_http_calls"] = 0
                async with metadata.uow() as session:
                    rows = list(await session.scalars(select(GraphExtractionRow)))
                    releases = await session.scalar(
                        select(func.count()).select_from(ReleaseRow)
                    )
                    assert releases == 0
                    report["checks"]["release_count"] = releases
                    report["sql_units"] = [
                        {
                            "unit_id": row.unit_id,
                            "status": row.status,
                            "attempts": row.attempts,
                            "http_calls": row.http_calls,
                        }
                        for row in rows
                    ]
                report["status"] = (
                    "completed"
                    if report["checks"]["model_candidate_completed"]
                    else "partial"
                )
    except Exception as exc:
        report.update(
            status="partial", error_code=getattr(exc, "code", type(exc).__name__)
        )
    finally:
        await runtime.close()
        report["setup_http_attempts"] = setup_budget.attempts
        write_json(folder / "receipt.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        report = runner.run(run(args.output))
    print(
        json.dumps(
            {
                key: report.get(key)
                for key in (
                    "status",
                    "error_code",
                    "checks",
                    "actual_model_run",
                    "setup_http_attempts",
                )
            }
        )
    )
    if report["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
