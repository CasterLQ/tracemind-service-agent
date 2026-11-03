import json
from uuid import uuid4

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from retrieval_graph.errors import AppError

pytestmark = pytest.mark.anyio


async def test_application_graph_round_resume_and_new_turn_reset(runtime):
    from time import monotonic

    from retrieval_graph.context.calls import CallBudget
    from retrieval_graph.graph import build_graph
    from retrieval_graph.graph_context import GraphContext

    saver = InMemorySaver()
    cfg = {"configurable": {"thread_id": "synthetic"}, "recursion_limit": 40}
    ctx = GraphContext(runtime, "alice", "dense", CallBudget(12), monotonic() + 30)
    interrupted = build_graph(saver, interrupt_after=["agent_act"])
    await runtime.ingest("alice", "a.txt", b"source")
    first = await interrupted.ainvoke(
        {"messages": [HumanMessage(content="source?")]}, cfg, context=ctx
    )
    assert first["step_count"] == 1
    graph = build_graph(saver)
    resumed = await graph.ainvoke(None, cfg, context=ctx)
    assert resumed["citations"] and resumed["step_count"] == 1
    clean_ctx = GraphContext(
        runtime, "alice", "dense", CallBudget(12), monotonic() + 30
    )
    second = await graph.ainvoke(
        {"messages": [HumanMessage(content="你好")]}, cfg, context=clean_ctx
    )
    assert second["reason"] == "direct" and second["step_count"] == 0
    assert second["retrieved_docs"] == [] and second["search_report"] == []
    state = await graph.aget_state(cfg)
    assert "rag_runtime" not in json.dumps(state.metadata, default=str)


async def test_api_idempotency_and_persistent_history(client, runtime):
    key = uuid4().hex
    headers = {"Idempotency-Key": key}
    await runtime.ingest("alice", "a.txt", b"source")
    first = await client.post("/api/chat", json={"message": "source?"}, headers=headers)
    assert first.status_code == 200
    calls = runtime.provider.chat_calls
    again = await client.post("/api/chat", json={"message": "source?"}, headers=headers)
    assert again.status_code == 200 and again.json() == first.json()
    assert runtime.provider.chat_calls == calls
    thread = first.json()["thread_id"]
    messages = await client.get(f"/api/conversations/{thread}/messages")
    assert messages.status_code == 200 and len(messages.json()["messages"]) == 2
    assert (
        await client.post("/api/chat", json={"message": "changed"}, headers=headers)
    ).status_code == 409


async def test_thread_delete_and_stale_replay_are_safe(client, runtime):
    key = uuid4().hex
    doc, _ = await runtime.ingest("alice", "a.txt", b"source")
    first = (
        await client.post(
            "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
        )
    ).json()
    await runtime.delete_document("alice", doc["document_id"])
    stale = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "RESULT_STALE"
    thread = first["thread_id"]
    assert (await client.delete(f"/api/conversations/{thread}")).status_code == 200
    assert (
        await client.get(f"/api/conversations/{thread}/messages")
    ).status_code == 404


async def test_saver_connection_credentials_are_decoded_without_logging():
    from pydantic import SecretStr

    from retrieval_graph.settings import Settings
    from retrieval_graph.storage.checkpoints import connection_options

    settings = Settings(
        _env_file=None, db_user=SecretStr("test"), db_password=SecretStr("fake@:/#%")
    )
    assert connection_options(settings)["password"] == "fake@:/#%"


async def test_api_safe_interrupt_resumes_without_repeating_completed_action(
    client, runtime
):
    from sqlalchemy import select

    from retrieval_graph.graph import build_graph
    from retrieval_graph.storage.models import MessageRow, TurnRow

    await runtime.ingest("alice", "a.txt", b"source")
    runtime.app_graph = build_graph(runtime.checkpoints, interrupt_after=["agent_act"])
    key = uuid4().hex
    first = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert (
        first.status_code == 409 and first.json()["error"]["code"] == "TURN_INTERRUPTED"
    )
    embeds = runtime.provider.embed_calls
    runtime.app_graph = build_graph(runtime.checkpoints)
    resumed = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert resumed.status_code == 200 and resumed.json()["citations"]
    assert runtime.provider.embed_calls == embeds and resumed.json()["agent_steps"] == 1
    async with runtime.metadata.session() as session:
        turns = (await session.scalars(select(TurnRow))).all()
        messages = (await session.scalars(select(MessageRow))).all()
    assert len(turns) == 1 and len(messages) == 2


async def test_final_checkpoint_recovers_business_commit_without_new_model_call(
    client, runtime, monkeypatch
):
    await runtime.ingest("alice", "a.txt", b"source")
    original = runtime.conversations.complete_turn
    calls = 0

    async def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise AppError("STORAGE_UNAVAILABLE", "synthetic commit failure")
        return await original(*args, **kwargs)

    monkeypatch.setattr(runtime.conversations, "complete_turn", fail_once)
    key = uuid4().hex
    first = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert first.status_code == 503
    model_calls = runtime.provider.chat_calls
    second = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert second.status_code == 200 and runtime.provider.chat_calls == model_calls


async def test_deletion_hides_active_thread_before_waiting_for_cleanup(client, runtime):
    from retrieval_graph.graph import build_graph

    await runtime.ingest("alice", "a.txt", b"source")
    runtime.app_graph = build_graph(runtime.checkpoints, interrupt_after=["agent_act"])
    key = uuid4().hex
    await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    threads = (await client.get("/api/conversations")).json()["conversations"]
    thread = threads[0]["thread_id"]
    assert (await client.delete(f"/api/conversations/{thread}")).status_code == 200
    result = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert result.status_code == 404


async def test_checkpoint_transient_read_failure_keeps_safe_resume(
    client, runtime, monkeypatch
):
    from retrieval_graph.graph import build_graph

    await runtime.ingest("alice", "a.txt", b"source")
    key = uuid4().hex
    runtime.app_graph = build_graph(runtime.checkpoints, interrupt_after=["agent_act"])
    assert (
        await client.post(
            "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
        )
    ).status_code == 409
    runtime.app_graph = build_graph(runtime.checkpoints)
    original = runtime.checkpoints.saver.aget_tuple

    async def broken(*args, **kwargs):
        raise OSError("synthetic private driver message")

    monkeypatch.setattr(runtime.checkpoints.saver, "aget_tuple", broken)
    failed = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert (
        failed.status_code == 503
        and failed.json()["error"]["code"] == "CHECKPOINT_UNAVAILABLE"
    )
    assert "private driver" not in failed.text
    monkeypatch.setattr(runtime.checkpoints.saver, "aget_tuple", original)
    recovered = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert recovered.status_code == 200 and recovered.json()["citations"]


async def test_resume_before_answer_drops_deleted_source_without_model_call(
    client, runtime
):
    from retrieval_graph.graph import build_graph

    doc, _ = await runtime.ingest("alice", "a.txt", b"deleted synthetic source")
    key = uuid4().hex
    runtime.app_graph = build_graph(
        runtime.checkpoints, interrupt_after=["agent_verify"]
    )
    assert (
        await client.post(
            "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
        )
    ).status_code == 409
    await runtime.delete_document("alice", doc["document_id"])
    before = runtime.provider.chat_calls
    runtime.app_graph = build_graph(runtime.checkpoints)
    result = await client.post(
        "/api/chat", json={"message": "source?"}, headers={"Idempotency-Key": key}
    )
    assert result.status_code == 200 and result.json()["citations"] == []
    assert runtime.provider.chat_calls == before


async def test_late_checkpoint_write_reopens_delete_cleanup_state(runtime, monkeypatch):
    import asyncio
    from datetime import timedelta
    from time import monotonic

    from langgraph.checkpoint.base import empty_checkpoint

    from retrieval_graph.context.calls import CallBudget
    from retrieval_graph.conversation_service import ConversationService
    from retrieval_graph.graph_context import GraphContext, current_execution
    from retrieval_graph.storage.models import ConversationRow, TurnRow, utcnow

    claim = await runtime.conversations.claim_turn(
        "alice", None, uuid4().hex, "digest", "synthetic"
    )
    cfg = {"configurable": {"thread_id": claim.checkpoint_key, "checkpoint_ns": ""}}
    context = GraphContext(
        runtime, "alice", "dense", CallBudget(12), monotonic() + 30, claim
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = runtime.checkpoints.saver.aput

    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(runtime.checkpoints.saver, "aput", delayed)
    cp = empty_checkpoint()
    cp["channel_values"] = {"value": "synthetic deleted text"}
    cp["channel_versions"] = {"value": "1"}
    token = current_execution.set(context)
    try:
        task = asyncio.create_task(
            runtime.checkpoints.aput(
                cfg, cp, {"source": "loop", "step": 0, "parents": {}}, {"value": "1"}
            )
        )
        await asyncio.wait_for(entered.wait(), 2)
        async with runtime.metadata.session() as session:
            row = await session.get(TurnRow, claim.turn_id)
            row.lease_until = utcnow() - timedelta(seconds=1)
        assert (await ConversationService(runtime).delete("alice", claim.thread_id))[
            "status"
        ] == "deleted"
        release.set()
        with pytest.raises(AppError):
            await task
        async with runtime.metadata.session() as session:
            row = await session.get(ConversationRow, claim.thread_id)
            assert row.status == "deleting"
        assert (await ConversationService(runtime).delete("alice", claim.thread_id))[
            "status"
        ] == "deleted"
        assert await runtime.checkpoints.saver.aget_tuple(cfg) is None
    finally:
        release.set()
        current_execution.reset(token)
