import pytest
from langchain_core.documents import Document

from retrieval_graph.errors import AppError


def test_bm25_exact_terms_chinese_and_zero_match():
    from retrieval_graph.search.bm25 import rank

    docs = [
        Document(page_content=text, metadata={"chunk_id": str(i), "generation": "g"})
        for i, text in enumerate(
            ["XZ900 设备校准周期是17天", "机房温度24度", "calibration of A17 is weekly"]
        )
    ]
    assert rank("XZ900 校准", docs, 5)[0].chunk_id == "0"
    assert rank("机房温度", docs, 5)[0].chunk_id == "1"
    assert rank("unmatchedword", docs, 5) == []


def test_rrf_deduplicates_each_branch_and_uses_ranks():
    from retrieval_graph.search.hybrid import rrf
    from retrieval_graph.search.models import SearchHit

    a, b = SearchHit("a", "g", 0.5), SearchHit("b", "g", 100)
    result = rrf([[a, a, b], [b, a]])
    assert [h.chunk_id for h in result] == ["a", "b"]
    assert result[0].score == pytest.approx(1 / 61 + 1 / 62)


@pytest.mark.anyio
async def test_lexical_corpus_scopes_user_and_ready_generation(runtime):
    from retrieval_graph.search.hybrid import SearchService

    a, _ = await runtime.ingest("alice", "a.txt", "XZ900 校准17天".encode())
    await runtime.ingest("bob", "b.txt", "XZ900 校准99天".encode())
    service = SearchService(runtime)
    result = await service.search("alice", "XZ900 校准", "hybrid")
    assert result.effective_mode == "hybrid"
    assert all(d.metadata["user_id"] == "alice" for d in result.documents)
    assert "17" in result.documents[0].page_content
    await runtime.delete_document("alice", a["document_id"])
    assert not (await service.search("alice", "XZ900", "hybrid")).documents
    await runtime.ingest("alice", "a.txt", "XZ900 校准17天".encode())
    assert len((await service.search("alice", "XZ900", "hybrid")).documents) == 1


@pytest.mark.anyio
async def test_corpus_limit_degrades_without_silent_sampling(runtime, monkeypatch):
    from retrieval_graph.search.hybrid import SearchService

    await runtime.ingest("alice", "a.txt", b"first source")
    await runtime.ingest("alice", "b.txt", b"second source")
    runtime.settings.bm25_max_chunks = 1
    result = await SearchService(runtime).search("alice", "source", "hybrid")
    assert result.effective_mode == "dense"
    assert "BM25_CORPUS_LIMIT" in result.fallback_reasons

    async def unavailable(*args):
        raise AppError("VECTOR_UNAVAILABLE", "synthetic")

    runtime.settings.bm25_max_chunks = 10
    monkeypatch.setattr(runtime.vectors, "search", unavailable)
    result = await SearchService(runtime).search("alice", "source", "hybrid")
    assert result.effective_mode == "bm25" and result.documents


@pytest.mark.anyio
async def test_generation_changed_after_recall_is_removed(runtime, monkeypatch):
    from retrieval_graph.search.hybrid import SearchService

    a, _ = await runtime.ingest("alice", "a.txt", b"unchanging source")
    original = runtime.metadata.evidence
    calls = 0

    async def replace_before_validation(user, ids):
        nonlocal calls
        calls += 1
        if calls == 2:
            await runtime.delete_document(user, a["document_id"])
            await runtime.ingest(user, "a.txt", b"unchanging source")
        return await original(user, ids)

    monkeypatch.setattr(runtime.metadata, "evidence", replace_before_validation)
    result = await SearchService(runtime).search("alice", "source", "hybrid")
    assert result.documents == []
