"""Exercise R5 contention, interrupted construction and revocation on owned real resources."""

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx
from sqlalchemy import func, select

from eval.r5_baseline import (
    AttemptBudget,
    BudgetedProvider,
    build_candidate,
    evaluate,
    originals,
    request_json,
    write_json,
)
from eval.r5_compare import comparison_settings, query_profile, summarize
from eval.run_public_benchmark import dataset
from eval.runner import source_fingerprint
from retrieval_graph.api.app import create_app
from retrieval_graph.knowledge_identity import session_owner
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.knowledge import LibraryRow
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import MessageRow, TurnRow
from retrieval_graph.storage.processing_models import ArtifactRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.versions import VersionRow
from r5_final import BASELINE, FINAL, previous_attempts, previous_seconds


class PausableProvider(BudgetedProvider):
    """Pause before supplier contact for explicit cancellation and revocation probes."""

    def __init__(self, settings, budget):
        super().__init__(settings, budget)
        self.pause_embedding = False
        self.pause_chat = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def embed(self, texts):
        if self.pause_embedding:
            self.entered.set()
            await self.release.wait()
        return await super().embed(texts)

    async def complete(self, messages, **kwargs):
        if self.pause_chat:
            self.pause_chat = False
            self.entered.set()
            await self.release.wait()
        return await super().complete(messages, **kwargs)

    def reset_gate(self):
        self.entered, self.release = asyncio.Event(), asyncio.Event()


async def operations(folder):
    consumed = previous_attempts()
    elapsed_before = previous_seconds()
    seconds = min(1800, 18000 - elapsed_before)
    started_run = perf_counter()
    folder = folder.resolve()
    if not folder.is_relative_to((Path.cwd() / FINAL).resolve()):
        raise ValueError("Use a new owned private R5 output directory")
    folder.mkdir(parents=True, exist_ok=False)
    receipt = json.loads((BASELINE / "receipt.json").read_text(encoding="utf-8"))
    original = json.loads((BASELINE / "candidate.json").read_text(encoding="utf-8"))
    token, outsider_token, actor_token = uuid4().hex, uuid4().hex, uuid4().hex
    actor = "r5_revocation_" + uuid4().hex[:12]
    settings = comparison_settings(Settings(), receipt, original, token)
    settings.dev_auth_tokens.update({outsider_token: "r5_outsider", actor_token: actor})
    budget = AttemptBudget(
        folder,
        chat=min(180, 1504 - consumed["chat"]),
        embedding=min(64, 668 - consumed["embedding"]),
        seconds=seconds,
    )
    provider = PausableProvider(settings, budget)
    runtime = RagRuntime(
        settings, MetadataStore(settings), MilvusStore(settings), provider
    )
    report = {
        "status": "running",
        "execution": "in-process PipelineExecutor and candidate query, real shared SQL/Milvus/models, injected cancellation and supplier-boundary pause",
        "previous_attempts": consumed,
        "source_fingerprint": source_fingerprint(),
        "profile": query_profile(settings),
        "original_manifest_hash": original["manifest_hash"],
        "workload": {
            "query_concurrency": 1,
            "construction_concurrency": 1,
            "original_files": 2,
            "original_chunks": 275,
        },
        "checks": {},
    }
    checks = report["checks"]
    write_json(folder / "receipt.json", report)
    observations = []
    context = current_observations.set(observations)
    cases = dataset()[0]["questions"]
    sources = originals(Path("private-evidence/r5-20261114/originals"))
    try:
        async with asyncio.timeout(seconds):
            app = create_app(runtime=runtime)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://r5-operations",
                    headers={"Authorization": "Bearer " + token},
                ) as client:
                    isolated = folder / "query-alone"
                    isolated.mkdir()
                    offset = len(observations)
                    rows = await evaluate(
                        client, runtime, original, cases[:5], isolated
                    )
                    checks["query_alone"] = summarize(rows, observations[offset:])
                    if any(r["status"] != "success" for r in rows):
                        raise RuntimeError("QUERY_ALONE_FAILED")
                    concurrent = folder / "query-during-build"
                    concurrent.mkdir()
                    new_folder = folder / "new-candidate"
                    new_folder.mkdir()
                    started = perf_counter()
                    parallel_observation_start = len(observations)
                    async with asyncio.TaskGroup() as tasks:
                        query_task = tasks.create_task(
                            evaluate(client, runtime, original, cases[:5], concurrent)
                        )
                        build_task = tasks.create_task(
                            build_candidate(
                                client,
                                runtime,
                                original["owner"],
                                sources,
                                cases,
                                new_folder,
                            )
                        )
                    query_rows, candidate = query_task.result(), build_task.result()
                    query_summary = summarize(query_rows, [])
                    query_summary.pop("usage")
                    query_summary.pop("returned_models")
                    checks["parallel"] = {
                        "elapsed_seconds": round(perf_counter() - started, 3),
                        "queries": query_summary,
                        "shared_interval_usage": summarize(
                            query_rows, observations[parallel_observation_start:]
                        )["usage"],
                        "usage_attribution": "query and construction combined, concurrent calls share the interval",
                        "build_jobs": candidate["jobs"],
                        "new_manifest_hash": candidate["manifest_hash"],
                    }
                    if any(r["status"] != "success" for r in query_rows):
                        raise RuntimeError("PARALLEL_QUERY_FAILED")
                    kb, vid = candidate["kb"], candidate["version_id"]
                    executor = PipelineExecutor(
                        settings, runtime.metadata, runtime.vectors, provider
                    )
                    updated = (
                        sources[0]["content"]
                        + b"\n# R5 isolated update acceptance marker\n"
                    )
                    upload = await request_json(
                        client,
                        "POST",
                        f"/api/knowledge-bases/{kb}/sources",
                        files={
                            "file": (
                                "redis-6.2.16-update-test.txt",
                                updated,
                                "text/plain",
                            )
                        },
                        data={
                            "knowledge_model": "redis",
                            "knowledge_version": "6.2.16",
                        },
                    )
                    version = await request_json(
                        client,
                        "POST",
                        f"/api/knowledge-bases/{kb}/versions",
                        json={
                            "name": "R5 update and recovery probe",
                            "source_ids": [upload["source_id"]],
                            "samples": [
                                {
                                    "question": cases[0]["question"],
                                    "source_id": upload["source_id"],
                                }
                            ],
                        },
                    )
                    update_vid = version["version_id"]
                    prefix = f"/api/v2/knowledge-bases/{kb}"

                    async def submit(kind, body=None):
                        return await request_json(
                            client,
                            "POST",
                            f"{prefix}/versions/{update_vid}/{kind}-jobs",
                            json=body,
                            headers={"Idempotency-Key": uuid4().hex},
                        )

                    preview = await submit("preview")
                    before = budget.attempts.copy()
                    await executor.execute(preview["job_id"])
                    assert budget.attempts == before
                    job = await submit("build", {"preview_job_id": preview["job_id"]})
                    provider.reset_gate()
                    provider.pause_embedding = True
                    build = asyncio.create_task(executor.execute(job["job_id"]))
                    try:
                        await asyncio.wait_for(provider.entered.wait(), timeout=30)
                        build.cancel()
                        with suppress(asyncio.CancelledError):
                            await build
                    finally:
                        provider.pause_embedding = False
                        provider.release.set()
                        if not build.done():
                            build.cancel()
                            with suppress(asyncio.CancelledError):
                                await build
                    failed = await request_json(
                        client, "GET", f"{prefix}/jobs/{job['job_id']}"
                    )
                    assert failed["status"] == "failed" and failed["can_retry"]
                    assert budget.attempts == before
                    await request_json(
                        client, "POST", f"{prefix}/jobs/{job['job_id']}/retry"
                    )
                    await executor.execute(job["job_id"])
                    resumed = await request_json(
                        client, "GET", f"{prefix}/jobs/{job['job_id']}"
                    )
                    assert resumed["status"] == "completed" and resumed["attempts"] == 2
                    async with runtime.metadata.uow() as session:
                        count = await session.scalar(
                            select(func.count())
                            .select_from(ArtifactRow)
                            .where(ArtifactRow.job_id == job["job_id"])
                        )
                        old = await session.get(VersionRow, vid)
                        new = await session.get(VersionRow, update_vid)
                        assert old.manifest_hash == candidate["manifest_hash"]
                        assert new.manifest_hash != old.manifest_hash
                        assert count == 1
                    checks["update_and_recovery"] = {
                        "cancelled_before_supplier_contact": True,
                        "failed_status": failed["status"],
                        "retry_status": resumed["status"],
                        "attempts": resumed["attempts"],
                        "artifact_count": count,
                        "old_manifest_unchanged": True,
                        "updated_manifest_distinct": True,
                        "preview_model_calls": 0,
                        "fault_type": "asyncio task cancellation at controlled embedding boundary, process SIGKILL covered separately by R3",
                    }
                    await request_json(
                        client,
                        "PUT",
                        f"/api/knowledge-bases/{kb}/members",
                        json={"user_id": actor, "role": "admin"},
                    )
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://r5-operations",
                        headers={"Authorization": "Bearer " + actor_token},
                    ) as actor_client:
                        actor_candidate = dict(candidate, owner=actor)
                        allowed = folder / "authorized-query"
                        allowed.mkdir()
                        actor_rows = await evaluate(
                            actor_client, runtime, actor_candidate, cases[:1], allowed
                        )
                        assert (
                            actor_rows[0]["status"] == "success"
                            and actor_rows[0]["answer"]["citations"]
                        )
                        answer = actor_rows[0]["answer"]
                        citation = answer["citations"][0]["chunk_id"]
                        citation_path = f"/api/knowledge-bases/{kb}/conversations/{answer['thread_id']}/turns/{answer['turn_id']}/citations/{citation}"
                        assert (
                            await actor_client.get(citation_path)
                        ).status_code == 200
                        inflight_folder = folder / "inflight-revocation"
                        inflight_folder.mkdir()
                        provider.reset_gate()
                        provider.pause_chat = True
                        inflight = asyncio.create_task(
                            evaluate(
                                actor_client,
                                runtime,
                                actor_candidate,
                                cases[1:2],
                                inflight_folder,
                            )
                        )
                        try:
                            await asyncio.wait_for(provider.entered.wait(), timeout=20)
                            revoked = await client.delete(
                                f"/api/knowledge-bases/{kb}/members/{actor}"
                            )
                            assert revoked.status_code == 204
                        finally:
                            provider.pause_chat = False
                            provider.release.set()
                        rejected_rows = await inflight
                        assert rejected_rows[0]["status"] == "failed"
                        paths = {
                            "library": f"/api/knowledge-bases/{kb}",
                            "source": f"/api/knowledge-bases/{kb}/sources/{next(iter(candidate['source_ids'].values()))}/download",
                            "job": f"{prefix}/jobs/{candidate['jobs']['build']}",
                            "artifact": f"{prefix}/jobs/{candidate['jobs']['build']}/result",
                            "citation": citation_path,
                        }
                        statuses = {
                            name: (await actor_client.get(path)).status_code
                            for name, path in paths.items()
                        }
                        assert all(status == 404 for status in statuses.values())
                        before = budget.attempts.copy()
                        denied = await actor_client.post(
                            f"/api/knowledge-bases/{kb}/chat",
                            json={
                                "message": "port?",
                                "knowledge_model": "redis",
                                "knowledge_version": "6.2.16",
                            },
                        )
                        assert denied.status_code == 404 and budget.attempts == before
                        async with runtime.metadata.uow() as session:
                            actor_turns = list(
                                await session.scalars(
                                    select(TurnRow).where(
                                        TurnRow.user_id == session_owner(kb, actor)
                                    )
                                )
                            )
                            ai = await session.scalar(
                                select(func.count())
                                .select_from(MessageRow)
                                .join(TurnRow, TurnRow.turn_id == MessageRow.turn_id)
                                .where(
                                    TurnRow.user_id == session_owner(kb, actor),
                                    MessageRow.role == "ai",
                                )
                            )
                        assert len(actor_turns) == 2 and ai == 1
                        checks["revocation"] = {
                            "authorized_citation_status": 200,
                            "revoked_statuses": statuses,
                            "inflight_error": rejected_rows[0].get("error_code"),
                            "denied_query_model_calls": 0,
                            "actor_turns_observed": len(actor_turns),
                            "assistant_rows_observed": ai,
                        }
                    unauthorized = await client.get(
                        f"/api/knowledge-bases/{kb}",
                        headers={"Authorization": "Bearer " + outsider_token},
                    )
                    assert unauthorized.status_code == 404
                    async with runtime.metadata.uow() as session:
                        first = await session.get(VersionRow, original["version_id"])
                        library = await session.get(LibraryRow, kb)
                        assert (
                            first.manifest_hash == original["manifest_hash"]
                            and library.published_index is None
                        )
                    checks["outsider_library_status"] = 404
                    checks["original_candidate_unchanged"] = True
                    checks["publication"] = "unpublished, human review pending"
                    report["status"] = "completed"
    except Exception as exc:
        report.update(
            status="partial", error_code=getattr(exc, "code", type(exc).__name__)
        )
    finally:
        await runtime.close()
        current_observations.reset(context)
        report["attempts"] = budget.attempts
        report.update(
            elapsed_seconds=round(perf_counter() - started_run, 3),
            previous_seconds=elapsed_before,
            seconds_cap=seconds,
        )
        write_json(folder / "receipt.json", report)
        write_json(folder / "usage.json", observations)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        report = runner.run(operations(args.output))
    print(
        json.dumps(
            {
                "status": report["status"],
                "checks": list(report["checks"]),
                "attempts": report["attempts"],
                "error": report.get("error_code"),
            }
        ),
        flush=True,
    )
    if report["status"] != "completed":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
