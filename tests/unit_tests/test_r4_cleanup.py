"""Keep deletion durable, hidden and generation-fenced before vector cleanup."""

import pytest
from datetime import timedelta
from uuid import uuid4
from sqlalchemy import func, select, update

from retrieval_graph.offline.ingestion import IngestionService
from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import ChunkRow, DocumentRow, utcnow

pytestmark = pytest.mark.anyio


async def test_expired_cleanup_lease_cannot_commit_and_new_worker_can_retry(runtime):
    document, _ = await runtime.ingestion().ingest(
        "alice",
        "expired.md",
        b"# Cleanup lease\nRetain pending deletion for a valid worker.",
    )
    document_id = document["document_id"]
    await runtime.metadata.schedule_cleanup("alice", document_id)
    expired = await runtime.metadata.claim_cleanup(document_id)
    async with runtime.metadata.uow() as session:
        await session.execute(
            update(DocumentRow)
            .where(DocumentRow.document_id == document_id)
            .values(lease_until=utcnow() - timedelta(seconds=1))
        )
    with pytest.raises(AppError) as fenced:
        await runtime.metadata.finish_delete(expired)
    assert fenced.value.code == "OPERATION_SUPERSEDED"
    async with runtime.metadata.uow() as session:
        assert (await session.get(DocumentRow, document_id)).status == "deleting"
        assert (
            await session.scalar(
                select(func.count())
                .select_from(ChunkRow)
                .where(ChunkRow.document_id == document_id)
            )
            == 1
        )
    replacement = await runtime.metadata.claim_cleanup(document_id)
    assert replacement is not None and replacement.lease_token != expired.lease_token
    result = await runtime.ingestion().cleanup_document(replacement)
    assert result["status"] == "deleted"


async def test_scheduled_cleanup_hides_sql_and_retries_without_model(runtime):
    document, _ = await runtime.ingestion().ingest(
        "alice", "delete.md", b"# Deletion\nRemove this synthetic personal fixture."
    )
    result = await runtime.metadata.schedule_cleanup("alice", document["document_id"])
    assert result["status"] == "deleting"
    assert not await runtime.metadata.ready_generations("alice")
    assert result["document_id"] in await runtime.metadata.cleanup_candidates()
    row = await runtime.metadata.claim_cleanup(result["document_id"])
    assert (
        row is not None
        and await runtime.metadata.claim_cleanup(result["document_id"]) is None
    )
    original = runtime.vectors.delete

    async def unavailable(*args):
        raise RuntimeError("synthetic vector unavailable")

    runtime.vectors.delete = unavailable
    service = IngestionService(
        runtime.settings, runtime.metadata, runtime.vectors, None
    )
    with pytest.raises(RuntimeError):
        await service.cleanup_document(row)
    runtime.vectors.delete = original
    retry = await runtime.metadata.claim_cleanup(result["document_id"])
    assert retry is not None and retry.lease_token != row.lease_token
    assert (await service.cleanup_document(retry))["status"] == "deleted"
    assert await runtime.metadata.claim_cleanup(result["document_id"]) is None
    async with runtime.metadata.uow() as session:
        assert (
            await session.get(DocumentRow, result["document_id"])
        ).status == "deleted"


async def test_cleanup_cannot_acknowledge_deletion_in_a_different_collection(runtime):
    document, _ = await runtime.ingestion().ingest(
        "alice",
        "target.md",
        b"# Target\nDelete only the original collection generation.",
    )
    await runtime.metadata.schedule_cleanup("alice", document["document_id"])
    runtime.settings.milvus_collection = "other_collection"
    with pytest.raises(AppError) as unavailable:
        await runtime.metadata.claim_cleanup(document["document_id"])
    assert unavailable.value.code == "VERSION_CONFIGURATION_UNAVAILABLE"
    async with runtime.metadata.uow() as session:
        assert (
            await session.get(DocumentRow, document["document_id"])
        ).status == "deleting"


async def test_unsupported_first_page_cannot_starve_eligible_cleanup(runtime):
    from retrieval_graph.storage.manifests import active_config

    identities = [uuid4().hex for _ in range(26)]
    async with runtime.metadata.uow() as session:
        for index, identity in enumerate(identities):
            session.add(
                DocumentRow(
                    document_id=identity,
                    user_id="alice",
                    filename="cleanup.md",
                    sha256=str(index).zfill(64),
                    source_type="md",
                    status="deleting",
                    generation=uuid4().hex,
                    embedding_version=runtime.settings.embedding_version,
                    vector_target="0" * 24
                    if index < 25
                    else active_config(runtime.settings)["vector_target"],
                    lease_until=utcnow() - timedelta(seconds=5),
                    updated_at=utcnow() - timedelta(seconds=60 - index),
                )
            )
    first = await runtime.metadata.cleanup_candidates()
    assert len(first) == 25 and identities[-1] not in first
    for identity in first:
        with pytest.raises(AppError):
            await runtime.metadata.claim_cleanup(identity)
    assert identities[-1] in await runtime.metadata.cleanup_candidates()
    assert await runtime.metadata.claim_cleanup(identities[-1]) is not None
