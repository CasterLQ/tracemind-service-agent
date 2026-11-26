"""Protect legacy IDs and sealed namespaces through compatibility writes."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.storage.knowledge import LibraryRow
from retrieval_graph.storage.models import ChunkRow
from retrieval_graph.storage.processing import ProcessingJobs
from retrieval_graph.version_service import VersionInput, VersionService
from scripts.backfill_manifests import backfill

pytestmark = pytest.mark.anyio


async def test_initial_snapshot_missing_hash_is_rejected_on_query(runtime):
    _, kb, _ = await initial(runtime)
    await backfill(runtime.metadata, apply=True)
    async with runtime.metadata.uow() as session:
        library = await session.get(LibraryRow, kb)
        damaged = dict(library.legacy_manifest)
        damaged.pop("snapshot_hash")
        library.legacy_manifest = damaged
    with pytest.raises(AppError) as invalid:
        await runtime.metadata.ready_generations("kb:" + kb)
    assert invalid.value.code == "MANIFEST_INVALID"


async def initial(runtime):
    service = KnowledgeService(runtime)
    kb = (await service.create("alice", LibraryInput(name="Legacy snapshot")))[
        "knowledge_base_id"
    ]
    source = await service.upload(
        "alice",
        kb,
        "legacy.md",
        b"# Legacy\nRetain existing document and chunk identifiers.",
    )
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    preview = await jobs.submit(
        "alice", kb, "preview", uuid4().hex, source_id=source["source_id"]
    )
    await executor.execute(preview["job_id"])
    build = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        source_id=source["source_id"],
        preview_job_id=preview["job_id"],
    )
    await executor.execute(build["job_id"])
    return service, kb, source


async def test_first_explicit_version_freezes_legacy_namespace_without_reindex(runtime):
    service, kb, source = await initial(runtime)
    async with runtime.metadata.uow() as session:
        before = [
            (r.document_id, r.generation, r.chunk_id)
            for r in await session.scalars(
                select(ChunkRow).where(ChunkRow.user_id == "kb:" + kb)
            )
        ]
    await VersionService(service).create(
        "alice",
        kb,
        VersionInput(
            name="first",
            source_ids=[source["source_id"]],
            samples=[{"question": "retain", "source_id": source["source_id"]}],
        ),
    )
    async with runtime.metadata.uow() as session:
        library = await session.get(LibraryRow, kb)
        assert library.legacy_manifest["origin"] == "legacy_sql_snapshot"
        after = [
            (r.document_id, r.generation, r.chunk_id)
            for r in await session.scalars(
                select(ChunkRow).where(ChunkRow.user_id == "kb:" + kb)
            )
        ]
        assert after == before
    # Simulate an old writer still attempting to import into the original owner.
    with pytest.raises(AppError) as protected:
        await runtime.metadata.claim("kb:" + kb, "e" * 64, "old-writer.md", "md")
    assert protected.value.code == "VERSION_SEALED"


async def test_backfill_retains_ids_and_never_invents_old_quality(runtime):
    service, kb, source = await initial(runtime)
    versions = VersionService(service)
    candidate = await versions.create(
        "alice",
        kb,
        VersionInput(
            name="unbuilt",
            source_ids=[source["source_id"]],
            samples=[{"question": "retain", "source_id": source["source_id"]}],
        ),
    )
    async with runtime.metadata.uow() as session:
        before = [
            (r.document_id, r.generation, r.chunk_id)
            for r in await session.scalars(select(ChunkRow))
        ]
        library = await session.get(LibraryRow, kb)
        library.legacy_manifest = (
            None  # Mimic an existing R3 library after additive DDL.
        )
    result = await backfill(runtime.metadata, apply=True)
    assert kb in result["mapped"]
    assert {
        "namespace": candidate["version_id"],
        "reason": "VERSION_NOT_READY",
    } in result["pending"]
    async with runtime.metadata.uow() as session:
        library = await session.get(LibraryRow, kb)
        assert library.legacy_manifest["quality_report"] is None
        assert library.legacy_manifest["human_review"] is None
        assert before == [
            (r.document_id, r.generation, r.chunk_id)
            for r in await session.scalars(select(ChunkRow))
        ]
    second = await backfill(runtime.metadata, apply=True)
    assert not second["mapped"]


async def test_initial_index_rejects_changed_vector_target_before_first_version(
    runtime,
):
    _, kb, _ = await initial(runtime)
    runtime.settings.milvus_collection = "wrong_initial_target"
    with pytest.raises(AppError) as unsupported:
        await runtime.metadata.ready_generations("kb:" + kb)
    assert unsupported.value.code == "VERSION_CONFIGURATION_UNAVAILABLE"
