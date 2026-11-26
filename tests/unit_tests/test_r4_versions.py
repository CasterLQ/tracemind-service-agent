"""Bind build, review and publication to immutable version artifacts."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.pipeline import PipelineExecutor
from retrieval_graph.storage.processing import ProcessingJobs, fingerprint
from retrieval_graph.storage.versions import ReleaseRow, VersionRow
from retrieval_graph.storage.models import DocumentRow
from retrieval_graph.version_service import (
    PublishInput,
    ReviewInput,
    VersionInput,
    VersionService,
)

pytestmark = pytest.mark.anyio


async def built(runtime, *, name="candidate"):
    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="R4")))["knowledge_base_id"]
    source = await knowledge.upload(
        "alice", kb, "r4.md", b"# Pump\nE07 filter blocked. Stop before inspection."
    )
    versions = VersionService(knowledge)
    version = await versions.create(
        "alice",
        kb,
        VersionInput(
            name=name,
            source_ids=[source["source_id"]],
            samples=[{"question": "E07", "source_id": source["source_id"]}],
        ),
    )
    vid = version["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    preview = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
    await executor.execute(preview["job_id"])
    build = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=vid,
        preview_job_id=preview["job_id"],
    )
    await executor.execute(build["job_id"])
    assert (await jobs.detail("alice", kb, build["job_id"]))["status"] == "completed"
    return knowledge, versions, jobs, executor, kb, vid, preview, build


async def checked(runtime):
    result = await built(runtime)
    _, _, jobs, executor, kb, vid, _, _ = result
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
    await executor.execute(check["job_id"])
    return result


async def test_sealed_manifest_and_release_share_hash(runtime):
    _, versions, jobs, _, kb, vid, _, build = await checked(runtime)
    listing = await versions.listing("alice", kb)
    version = listing["versions"][0]
    assert version["manifest_hash"] == fingerprint(version["manifest"])
    assert version["manifest_revision"] == 1
    document = version["manifest"]["documents"][0]
    assert document["chunk_count"] == len(document["chunks"]) == 1
    assert len(document["chunks"][0]["sha256"]) == 64
    assert version["check"]["manifest_hash"] == version["manifest_hash"]
    await versions.review(
        "alice",
        kb,
        vid,
        ReviewInput(note="Synthetic test review, not quality evidence."),
    )
    await versions.publish("alice", kb, vid, PublishInput(expected_current=None))
    async with runtime.metadata.uow() as session:
        release = await session.scalar(
            select(ReleaseRow).where(ReleaseRow.target_id == vid)
        )
        assert release.manifest_hash == version["manifest_hash"]
        assert release.review["manifest_hash"] == release.manifest_hash
        assert release.expected_current is None
    assert (await jobs.result("alice", kb, build["job_id"])) == version["manifest"]


async def test_rebuild_increments_revision_and_invalidates_report(runtime):
    _, versions, jobs, executor, kb, vid, preview, _ = await checked(runtime)
    old = (await versions.listing("alice", kb))["versions"][0]
    rebuild = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=vid,
        preview_job_id=preview["job_id"],
    )
    with pytest.raises(AppError):
        await versions.review(
            "alice", kb, vid, ReviewInput(note="Must wait for rebuilt check")
        )
    await executor.execute(rebuild["job_id"])
    new = (await versions.listing("alice", kb))["versions"][0]
    assert new["manifest_revision"] == old["manifest_revision"] + 1
    assert new["manifest_hash"] != old["manifest_hash"]
    assert not new["check"].get("passed") and not new["reviewer_id"]


async def test_tampered_manifest_or_stale_report_cannot_be_reviewed(runtime):
    _, versions, _, _, kb, vid, _, _ = await checked(runtime)
    async with runtime.metadata.uow() as session:
        row = await session.get(VersionRow, vid)
        row.check = dict(row.check, manifest_hash="0" * 64)
    with pytest.raises(AppError) as stale:
        await versions.review("alice", kb, vid, ReviewInput(note="stale report"))
    assert stale.value.code == "CHECK_CHANGED"


async def test_wrong_embedding_config_fails_before_query_model(runtime):
    _, versions, _, _, kb, vid, _, _ = await checked(runtime)
    await versions.review("alice", kb, vid, ReviewInput(note="Synthetic fixture"))
    await versions.publish("alice", kb, vid, PublishInput(expected_current=None))
    runtime.settings.embedding_model = "different-model"
    with pytest.raises(AppError) as unsupported:
        async with versions.scope("alice", kb):
            await runtime.metadata.ready_generations("kb:" + vid)
    assert unsupported.value.code == "VERSION_CONFIGURATION_UNAVAILABLE"


async def test_direct_business_retrieval_rejects_wrong_index_configuration(runtime):
    _, _, _, _, _, vid, _, _ = await checked(runtime)
    runtime.settings.embedding_model = "unavailable-old-config"
    with pytest.raises(AppError) as unsupported:
        await runtime.metadata.ready_generations("kb:" + vid)
    assert unsupported.value.code == "VERSION_CONFIGURATION_UNAVAILABLE"


async def test_manifest_records_actual_markdown_parser(runtime):
    _, versions, _, _, kb, _, _, _ = await checked(runtime)
    manifest = (await versions.listing("alice", kb))["versions"][0]["manifest"]
    assert manifest["sources"][0]["parser"] == "utf8-text-v1"


async def test_legacy_sync_build_cannot_rewrite_reviewed_version(runtime):
    runtime.settings.async_ingest_enabled = True
    _, versions, _, _, kb, vid, _, _ = await checked(runtime)
    await versions.review("alice", kb, vid, ReviewInput(note="Synthetic fixture"))
    async with runtime.metadata.uow() as session:
        row = await session.get(VersionRow, vid)
        digest = versions.fingerprint(row)
    with pytest.raises(AppError) as sealed:
        await versions.build("alice", kb, vid, digest)
    assert sealed.value.code == "VERSION_SEALED"


async def test_direct_delete_cannot_hide_a_retained_version_document(runtime):
    _, _, _, _, kb, vid, _, _ = await checked(runtime)
    doc = (await runtime.metadata.list_documents("kb:" + vid))[0]
    with pytest.raises(AppError) as protected:
        await runtime.metadata.begin_delete("kb:" + vid, doc["document_id"])
    assert protected.value.code == "VERSION_RETAINED"
    async with runtime.metadata.uow() as session:
        assert (await session.get(DocumentRow, doc["document_id"])).status == "ready"


async def test_sealed_candidate_rejects_unbound_legacy_import(runtime):
    _, _, _, _, _, vid, _, _ = await checked(runtime)
    with pytest.raises(AppError) as protected:
        await runtime.metadata.claim("kb:" + vid, "e" * 64, "unbound.md", "md")
    assert protected.value.code == "VERSION_SEALED"


async def test_legacy_build_cannot_remove_a_candidate_seal(runtime):
    runtime.settings.async_ingest_enabled = True
    _, versions, _, _, kb, vid, _, _ = await checked(runtime)
    before = (await versions.listing("alice", kb))["versions"][0]
    async with runtime.metadata.uow() as session:
        row = await session.get(VersionRow, vid)
        preview = versions.fingerprint(row)
    with pytest.raises(AppError) as sealed:
        await versions.build("alice", kb, vid, preview)
    assert sealed.value.code == "VERSION_SEALED"
    after = (await versions.listing("alice", kb))["versions"][0]
    assert after["manifest_hash"] == before["manifest_hash"]
