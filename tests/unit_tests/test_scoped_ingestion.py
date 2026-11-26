import pytest
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_scope import KnowledgeScope, current_scope
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.storage.models import ChunkRow
from retrieval_graph.tools.registry import ToolRegistry


@pytest.mark.anyio
async def test_scope_applies_to_dense_lexical_and_read(runtime):
    await runtime.ingest(
        "alice",
        "a.md",
        b"# E07\nModel A uses filter check.",
        knowledge_model="A",
        knowledge_version="1",
    )
    other, _ = await runtime.ingest(
        "alice",
        "b.md",
        b"# E07\nModel B uses motor check.",
        knowledge_model="B",
        knowledge_version="1",
    )
    async with runtime.metadata.session() as db:
        wrong = await db.scalar(
            select(ChunkRow).where(ChunkRow.document_id == other["document_id"])
        )
        wrong_id = wrong.chunk_id
    token = current_scope.set(
        KnowledgeScope(knowledge_model="A", knowledge_version="1")
    )
    try:
        for mode in ["dense", "hybrid", "hybrid_rerank"]:
            result = await SearchService(runtime).search("alice", "E07", mode)
            assert result.documents and all(
                d.metadata["knowledge_model"] == "A" for d in result.documents
            )
        with pytest.raises(AppError):
            await ToolRegistry(runtime, "dense").execute(
                "read_chunk", {"chunk_id": wrong_id}, user="alice"
            )
        from retrieval_graph.tools.mcp_client import current_chunk

        assert await current_chunk(runtime.metadata, "alice", wrong_id) is None
    finally:
        current_scope.reset(token)
    token = current_scope.set(
        KnowledgeScope(knowledge_model="A", knowledge_version="2")
    )
    try:
        assert not (
            await SearchService(runtime).search("alice", "E07", "dense")
        ).documents
    finally:
        current_scope.reset(token)


@pytest.mark.anyio
async def test_scoped_upload_is_immutable(client):
    kb = (await client.post("/api/knowledge-bases", json={"name":"scopes"})).json()["knowledge_base_id"]
    response = await client.post(
        f"/api/knowledge-bases/{kb}/sources",
        files={"file": ("manual.txt", b"A manual", "text/plain")},
        data={"knowledge_model": "A", "knowledge_version": "1"},
    )
    assert response.status_code == 201 and response.json()["profile"]["knowledge_version"] == "1"
    response = await client.post(
        f"/api/knowledge-bases/{kb}/sources",
        files={"file": ("manual.txt", b"A manual", "text/plain")},
        data={"knowledge_model": "B", "knowledge_version": "1"},
    )
    assert response.status_code == 409
    response = await client.post(
        "/api/chat", json={"message": "E07?", "knowledge_model": "A"}
    )
    assert response.status_code == 422
    response = await client.post("/api/chat", json={"message": "E07怎么处理？"})
    assert response.status_code == 200 and not response.json()["citations"]


@pytest.mark.anyio
async def test_worker_uses_persisted_splitter_profile(runtime):
    runtime.settings.async_ingest_enabled = True
    runtime.settings.chunk_strategy = "structure"
    runtime.settings.chunk_size = 240
    runtime.settings.chunk_overlap = 30
    jobs = runtime.ingest_jobs
    job = await jobs.submit(
        "alice",
        "manual.md",
        "# A\n## E07\n滤网检查。".encode(),
        knowledge_model="A",
        knowledge_version="1",
    )
    runtime.settings.chunk_strategy = "chars"
    runtime.settings.chunk_size = 100
    with pytest.raises(AppError):
        await jobs.submit(
            "alice",
            "manual.md",
            "# A\n## E07\n滤网检查。".encode(),
            knowledge_model="A",
            knowledge_version="1",
        )
    await jobs.execute(job["job_id"])
    done = await jobs.store.detail("alice", job["job_id"])
    assert done["status"] == "completed"
    async with runtime.metadata.session() as db:
        rows = (
            await db.scalars(
                select(ChunkRow).where(ChunkRow.document_id == done["document_id"])
            )
        ).all()
        assert any(row.info["section_path"] == ["A", "E07"] for row in rows)
        assert all(
            row.info["chunking_strategy"] == "structure"
            and row.info["knowledge_model"] == "A"
            for row in rows
        )


@pytest.mark.anyio
async def test_worker_rejects_embedding_profile_drift(runtime):
    runtime.settings.async_ingest_enabled = True
    job = await runtime.ingest_jobs.submit("alice", "x.txt", b"profile check")
    runtime.settings.embedding_model = "different"
    await runtime.ingest_jobs.execute(job["job_id"])
    result = await runtime.ingest_jobs.store.detail("alice", job["job_id"])
    assert (
        result["status"] == "failed"
        and result["last_error"] == "INGEST_PROFILE_MISMATCH"
    )
    assert runtime.provider.embed_calls == 0


@pytest.mark.anyio
async def test_legacy_reupload_and_completed_profile_expiry(runtime):
    from datetime import timedelta

    from retrieval_graph.storage.models import IngestJobRow, utcnow

    runtime.settings.async_ingest_enabled = True
    jobs = runtime.ingest_jobs
    original = await jobs.submit("alice", "legacy.txt", b"legacy profile sample")
    async with runtime.metadata.session() as db:
        row = await db.get(IngestJobRow, original["job_id"])
        row.ingest_profile = None
    await jobs.execute(original["job_id"])
    assert (await jobs.store.detail("alice", original["job_id"]))[
        "last_error"
    ] == "INGEST_PROFILE_MISSING"
    new = await jobs.submit("alice", "legacy.txt", b"legacy profile sample")
    assert new["status"] == "queued"
    await jobs.execute(new["job_id"])
    async with runtime.metadata.session() as db:
        row = await db.get(IngestJobRow, new["job_id"])
        row.expires_at = utcnow() - timedelta(seconds=1)
    runtime.settings.chunk_size = 1100
    with pytest.raises(AppError):
        await jobs.submit("alice", "legacy.txt", b"legacy profile sample")
