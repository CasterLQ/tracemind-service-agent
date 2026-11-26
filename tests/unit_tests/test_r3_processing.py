"""Exercise durable offline tasks independently of broker delivery."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.storage.models import utcnow


async def library_source(runtime):
    service = KnowledgeService(runtime)
    library = await service.create("alice", LibraryInput(name="R3 tasks"))
    kb = library["knowledge_base_id"]
    source = await service.upload("alice", kb, "manual.md", b"# Manual\nE07 filter blocked. Stop before inspection.")
    return service, kb, source


@pytest.mark.anyio
async def test_preview_task_is_durable_idempotent_and_checks_permissions(runtime):
    from retrieval_graph.storage.processing import ProcessingJobs

    service, kb, source = await library_source(runtime)
    jobs = ProcessingJobs(runtime.metadata)
    first = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    second = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    assert first == second
    assert first["schema_version"] == 2 and first["status"] == "queued"
    other = await service.upload("alice", kb, "other.txt", b"Another immutable original.")
    with pytest.raises(AppError) as conflict:
        await jobs.submit("alice", kb, "preview", "a" * 32, source_id=other["source_id"])
    assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(AppError) as forbidden:
        await jobs.detail("bob", kb, first["job_id"])
    assert forbidden.value.status == 404
    assert first["job_id"] in await jobs.dispatch_candidates()


@pytest.mark.anyio
async def test_processing_artifact_is_fenced_and_hash_verified(runtime):
    from retrieval_graph.storage.processing import (
        ArtifactRow,
        ProcessingJobRow,
        ProcessingJobs,
    )

    _, kb, source = await library_source(runtime)
    jobs = ProcessingJobs(runtime.metadata)
    job = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    old = await jobs.claim(job["job_id"])
    assert old is not None and await jobs.claim(job["job_id"]) is None
    async with runtime.metadata.uow() as session:
        row = await session.get(ProcessingJobRow, job["job_id"])
        row.lease_until = utcnow() - timedelta(seconds=1)
    current = await jobs.claim(job["job_id"])
    with pytest.raises(AppError) as stale:
        await jobs.complete(old, {"chunks": []})
    assert stale.value.code == "JOB_FENCED"
    await jobs.complete(current, {"chunks": [{"text": "actual result"}]})
    assert (await jobs.result("alice", kb, job["job_id"]))["chunks"][0]["text"] == "actual result"
    async with runtime.metadata.uow() as session:
        artifact = await session.scalar(select(ArtifactRow).where(ArtifactRow.job_id == job["job_id"]))
        artifact.payload = {"chunks": [{"text": "tampered"}]}
    with pytest.raises(AppError) as corrupt:
        await jobs.result("alice", kb, job["job_id"])
    assert corrupt.value.code == "ARTIFACT_INVALID"


@pytest.mark.anyio
async def test_revoked_submitter_cannot_complete_or_retry_processing(runtime):
    from retrieval_graph.storage.processing import ProcessingJobs

    service, kb, source = await library_source(runtime)
    await service.member("alice", kb, "bob", "editor")
    jobs = ProcessingJobs(runtime.metadata)
    job = await jobs.submit("bob", kb, "preview", "b" * 32, source_id=source["source_id"])
    lease = await jobs.claim(job["job_id"])
    await service.member("alice", kb, "bob", None)
    with pytest.raises(AppError):
        await jobs.complete(lease, {"chunks": []})
    await jobs.fail(lease, "TASK_AUTHORIZATION_REVOKED")
    await service.member("alice", kb, "bob", "editor")
    with pytest.raises(AppError) as retry:
        await jobs.retry("bob", kb, job["job_id"])
    assert retry.value.code == "JOB_NOT_RETRYABLE"


@pytest.mark.anyio
async def test_pipeline_reuses_full_preview_without_parsing_during_build(runtime, monkeypatch):
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobs

    _, kb, source = await library_source(runtime)
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(runtime.settings, runtime.metadata, runtime.vectors, runtime.provider)

    async def no_embedding(texts):
        raise AssertionError("Preview cannot call embedding")

    original_embed = runtime.provider.embed
    runtime.provider.embed = no_embedding
    preview = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    await executor.execute(preview["job_id"])
    result = await jobs.result("alice", kb, preview["job_id"])
    assert result["sources"][0]["prepared_chunks"]
    runtime.provider.embed = original_embed

    def no_parser(*args, **kwargs):
        raise AssertionError("Build must reuse persisted chunks")

    monkeypatch.setattr("retrieval_graph.offline.ingestion.load_pages", no_parser)
    monkeypatch.setattr("retrieval_graph.offline.ingestion.make_chunks", no_parser)
    build = await jobs.submit("alice", kb, "build", "b" * 32, source_id=source["source_id"], preview_job_id=preview["job_id"])
    await executor.execute(build["job_id"])
    await executor.execute(build["job_id"])
    assert (await jobs.detail("alice", kb, build["job_id"]))["status"] == "completed"
    assert len(await runtime.metadata.list_documents("kb:" + kb)) == 1


@pytest.mark.anyio
async def test_pipeline_rejects_unknown_protocol_and_revocation_before_ready(runtime):
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobRow, ProcessingJobs

    service, kb, source = await library_source(runtime)
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(runtime.settings, runtime.metadata, runtime.vectors, runtime.provider)
    unknown = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    async with runtime.metadata.uow() as session:
        row = await session.get(ProcessingJobRow, unknown["job_id"])
        row.schema_version = 999
    await executor.execute(unknown["job_id"])
    assert (await jobs.detail("alice", kb, unknown["job_id"]))["last_error"] == "PROTOCOL_UNSUPPORTED"
    await service.member("alice", kb, "bob", "editor")
    preview = await jobs.submit("bob", kb, "preview", "b" * 32, source_id=source["source_id"])
    await executor.execute(preview["job_id"])
    build = await jobs.submit("bob", kb, "build", "c" * 32, source_id=source["source_id"], preview_job_id=preview["job_id"])

    async def revoke():
        await service.member("alice", kb, "bob", None)

    runtime.vectors.before_upsert = revoke
    await executor.execute(build["job_id"])
    assert (await jobs.detail("alice", kb, build["job_id"]))["last_error"] == "TASK_AUTHORIZATION_REVOKED"
    assert not await runtime.metadata.ready_generations("kb:" + kb)


@pytest.mark.anyio
async def test_version_check_binds_completed_manifest_and_sealed_version_rejects_retries(runtime):
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.version_service import (
        ReviewInput,
        VersionInput,
        VersionService,
    )

    service, kb, source = await library_source(runtime)
    versions = VersionService(service)
    version = await versions.create("alice", kb, VersionInput(name="v2 pipeline", source_ids=[source["source_id"]], samples=[{"question": "E07", "source_id": source["source_id"]}]))
    vid = version["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(runtime.settings, runtime.metadata, runtime.vectors, runtime.provider)
    preview = await jobs.submit("alice", kb, "preview", "a" * 32, version_id=vid)
    await executor.execute(preview["job_id"])
    build = await jobs.submit("alice", kb, "build", "b" * 32, version_id=vid, preview_job_id=preview["job_id"])
    await executor.execute(build["job_id"])
    check = await jobs.submit("alice", kb, "check", "c" * 32, version_id=vid)
    await executor.execute(check["job_id"])
    report = await jobs.result("alice", kb, check["job_id"])
    assert report["check"]["passed"] and report["check"]["manifest_hash"]
    await versions.review("alice", kb, vid, ReviewInput(note="Synthetic gate test only"))
    with pytest.raises(AppError) as sealed:
        await jobs.submit("alice", kb, "build", "d" * 32, version_id=vid, preview_job_id=preview["job_id"])
    assert sealed.value.code == "VERSION_SEALED"


@pytest.mark.anyio
async def test_child_ingestion_leases_do_not_outlive_the_processing_fence(runtime):
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.models import DocumentRow, IngestJobRow
    from retrieval_graph.storage.processing import ProcessingJobRow, ProcessingJobs

    _, kb, source = await library_source(runtime)
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(runtime.settings, runtime.metadata, runtime.vectors, runtime.provider)
    preview = await jobs.submit("alice", kb, "preview", "a" * 32, source_id=source["source_id"])
    await executor.execute(preview["job_id"])
    runtime.settings.processing_lease_seconds = 60
    build = await jobs.submit("alice", kb, "build", "b" * 32, source_id=source["source_id"], preview_job_id=preview["job_id"])
    captured = []

    async def check_leases():
        async with runtime.metadata.uow() as session:
            task = await session.get(ProcessingJobRow, build["job_id"])
            child = await session.scalar(select(IngestJobRow).where(IngestJobRow.user_id == "kb:" + kb))
            document = await session.scalar(select(DocumentRow).where(DocumentRow.user_id == "kb:" + kb))
            captured.append((child.lease_until, document.lease_until, task.lease_until))

    runtime.provider.before_embed = check_leases
    await executor.execute(build["job_id"])
    assert captured
    assert all(child <= parent and document <= parent for child, document, parent in captured)


@pytest.mark.anyio
async def test_check_retry_respects_active_peer_and_invalidates_old_report(runtime):
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.storage.versions import VersionRow
    from retrieval_graph.version_service import VersionInput, VersionService

    service, kb, source = await library_source(runtime)
    versions = VersionService(service)
    version = await versions.create("alice", kb, VersionInput(name="retry", source_ids=[source["source_id"]], samples=[{"question": "E07", "source_id": source["source_id"]}]))
    vid = version["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(runtime.settings, runtime.metadata, runtime.vectors, runtime.provider)
    preview = await jobs.submit("alice", kb, "preview", "a" * 32, version_id=vid)
    await executor.execute(preview["job_id"])
    build = await jobs.submit("alice", kb, "build", "b" * 32, version_id=vid, preview_job_id=preview["job_id"])
    await executor.execute(build["job_id"])
    first = await jobs.submit("alice", kb, "check", "c" * 32, version_id=vid)
    lease = await jobs.claim(first["job_id"])
    await jobs.fail(lease, "MODEL_UNAVAILABLE")
    second = await jobs.submit("alice", kb, "check", "d" * 32, version_id=vid)
    with pytest.raises(AppError) as busy:
        await jobs.retry("alice", kb, first["job_id"])
    assert busy.value.code == "TASK_BUSY"
    await executor.execute(second["job_id"])
    await jobs.retry("alice", kb, first["job_id"])
    async with runtime.metadata.uow() as session:
        row = await session.get(VersionRow, vid)
        assert row.check == {"passed": False, "attempt": first["job_id"]}
    await executor.execute(first["job_id"])
    assert (await jobs.result("alice", kb, first["job_id"]))["check"]["passed"]
