import json

import pytest
from langchain_core.documents import Document

from retrieval_graph.errors import AppError


def test_context_keeps_required_input_and_citation_ids():
    from retrieval_graph.context.builder import ContextBuilder, estimate

    builder = ContextBuilder(1800, 300)
    docs = [
        Document(page_content="中文\\代码\n" * 40, metadata={"chunk_id": str(i)})
        for i in range(8)
    ]
    result = builder.build(
        stage="answer", system="只依据证据回答 JSON", question="什么？", documents=docs
    )
    assert estimate(result.messages) + 300 <= 1800
    assert result.included_chunk_ids
    assert result.report["dropped_documents"] > 0
    assert result.report["counter"] == "utf8-upper-v1"
    assert "什么？" in result.messages[-1]["content"]
    for cid in result.included_chunk_ids:
        assert cid in result.messages[0]["content"]


def test_context_rejects_required_content_instead_of_truncating():
    from retrieval_graph.context.builder import ContextBuilder

    with pytest.raises(AppError) as raised:
        ContextBuilder(700, 300).build(
            stage="route", system="规则" * 500, question="保留当前请求"
        )
    assert raised.value.code == "CONTEXT_LIMIT"


@pytest.mark.parametrize("stage", ["verify", "adaptive_verify", "answer"])
def test_context_budget_preserves_distinct_requested_codes(stage):
    from retrieval_graph.context.builder import ContextBuilder, estimate

    docs = [
        Document(
            page_content=title + ". " + "Relevant manual text. " * 26,
            metadata={"chunk_id": chunk_id, "generation": "g"},
        )
        for chunk_id, title in [
            ("first", "04108 filament loading"),
            ("duplicate", "04108 more details; 042110 is a separate code"),
            ("second", "04211 selector temperature warning"),
        ]
    ]
    result = ContextBuilder(2100, 300).build(
        stage=stage, system="Evidence", question="04108和04211的处理方式是什么？",
        documents=docs,
    )
    assert result.included_chunk_ids == ["first", "second"]
    assert result.report["dropped_documents"] == 1
    assert estimate(result.messages) + 300 <= 2100


def test_context_keeps_authoritative_source_version_and_filename():
    from retrieval_graph.context.builder import ContextBuilder

    doc = Document(page_content="repl-diskless-sync yes", metadata={
        "chunk_id": "a" * 32, "generation": "b" * 32,
        "filename": "redis-7.2.7-redis-conf.txt", "knowledge_model": "redis",
        "knowledge_version": "7.2.7", "private_transport_token": "synthetic-hidden",
    })
    result = ContextBuilder(4096, 512).build(stage="answer", system="fixture", question="version?", documents=[doc])
    evidence = json.loads(result.messages[0]["content"].split("证据：", 1)[1])[0]
    assert evidence["filename"] == "redis-7.2.7-redis-conf.txt"
    assert evidence["knowledge_model"] == "redis"
    assert evidence["knowledge_version"] == "7.2.7"
    assert "private_transport_token" not in evidence


def test_history_summary_is_versioned_projection():
    from retrieval_graph.context.builder import ContextBuilder, estimate

    history = [
        {
            "id": str(i),
            "role": "user" if i % 2 == 0 else "assistant",
            "content": "历史条目" * 100,
        }
        for i in range(12)
    ]
    original = json.dumps(history)
    result = ContextBuilder(2400, 300).build(
        stage="rewrite", system="改写", question="它是什么？", history=history
    )
    assert estimate(result.messages) + 300 <= 2400
    assert json.dumps(history) == original
    data = json.loads(result.messages[-1]["content"])
    assert data["summary"]["version"] == "extractive-v1"
    assert data["summary"]["source_ids"]
    assert len(data["summary"]["source_hash"]) == 64


@pytest.mark.anyio
async def test_runtime_context_limit_prevents_external_chat(runtime):
    runtime.settings.max_context_tokens = 900
    with pytest.raises(AppError) as raised:
        await runtime.complete(stage="route", system="规则", question="中" * 1000)
    assert raised.value.code == "CONTEXT_LIMIT"
    assert runtime.provider.chat_calls == 0


@pytest.mark.anyio
async def test_stage_usage_trace_excludes_prompt_text(runtime, caplog):
    caplog.set_level("INFO", logger="tracemind")
    await runtime.complete(
        stage="rewrite", system="改写", question="private-prompt-unique"
    )
    entries = [
        json.loads(r.message) for r in caplog.records if r.message.startswith("{")
    ]
    stages = [e for e in entries if e.get("event") == "chat_stage_finished"]
    assert stages and stages[0]["stage"] == "rewrite"
    assert stages[0]["tokens_in"] == 5 and stages[0]["latency_ms"] >= 0
    assert "private-prompt-unique" not in "".join(r.message for r in caplog.records)
