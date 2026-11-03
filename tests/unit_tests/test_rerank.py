import asyncio
import json

import pytest
from langchain_core.documents import Document

from retrieval_graph.providers.base import Completion

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "kind",
    ["valid", "forged", "duplicate", "missing", "bad_json", "timeout", "disabled"],
)
async def test_rerank_permutation_and_safe_fallback(runtime, monkeypatch, kind):
    from retrieval_graph.search.rerank import ChatReranker

    docs = [
        Document(page_content="source " + str(i), metadata={"chunk_id": str(i)})
        for i in range(3)
    ]
    seen = []

    async def complete(messages, **kwargs):
        seen.extend(messages)
        if kind == "timeout":
            await asyncio.sleep(0.03)
        value = {"chunk_ids": ["2", "1", "0"]}
        if kind == "forged":
            value["chunk_ids"] = ["2", "1", "fake"]
        if kind == "duplicate":
            value["chunk_ids"] = ["2", "1", "1"]
        if kind == "missing":
            value["chunk_ids"] = ["2", "1"]
        return Completion("bad" if kind == "bad_json" else json.dumps(value), 7, 2)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    runtime.settings.rerank_timeout_seconds = 0.01
    runtime.settings.rerank_enabled = kind != "disabled"
    result = await ChatReranker(runtime).rerank("source", docs)
    if kind == "valid":
        assert [d.metadata["chunk_id"] for d in result.documents] == ["2", "1", "0"]
        assert result.reason is None
    else:
        assert result.documents == docs and result.reason
    if kind == "disabled":
        assert seen == []


async def test_rerank_only_reorders_budgeted_subset(runtime, monkeypatch):
    from retrieval_graph.search.rerank import ChatReranker

    runtime.settings.max_context_tokens = 1500
    docs = [
        Document(page_content="x" * 300, metadata={"chunk_id": str(i)})
        for i in range(10)
    ]

    async def complete(messages, **kwargs):
        evidence = json.loads(messages[0]["content"].split("证据：", 1)[1])
        assert 0 < len(evidence) < len(docs)
        return Completion(
            json.dumps({"chunk_ids": [d["chunk_id"] for d in reversed(evidence)]})
        )

    monkeypatch.setattr(runtime.provider, "complete", complete)
    result = await ChatReranker(runtime).rerank("x", docs)
    assert result.reason is None and len(result.documents) == len(docs)
    assert result.documents[-1] == docs[-1]
