from datetime import timedelta
from uuid import uuid4

import pytest

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import utcnow

pytestmark = pytest.mark.anyio


async def claim(runtime, *, key=None, thread=None, message="hello"):
    from retrieval_graph.storage.conversations import ConversationStore

    return await ConversationStore(runtime.metadata).claim_turn(
        "alice", thread, key or uuid4().hex, message, message
    )


async def test_turn_commit_and_idempotent_replay_keeps_all_raw_messages(runtime):
    from retrieval_graph.storage.conversations import ConversationStore

    store = ConversationStore(runtime.metadata)
    key = uuid4().hex
    first = await claim(runtime, key=key, message="原始消息" * 2000)
    response = {"answer": "complete", "citations": [], "thread_id": first.thread_id}
    await store.complete_turn(first, response, [])
    again = await claim(runtime, key=key, message="原始消息" * 2000)
    assert again.replay and again.turn_id == first.turn_id
    assert again.response == response
    messages = await store.list_messages("alice", first.thread_id, limit=100)
    assert len(messages["messages"]) == 2
    assert messages["messages"][0]["content"] == "原始消息" * 2000
    with pytest.raises(AppError) as raised:
        await claim(runtime, key=key, message="changed")
    assert raised.value.code == "IDEMPOTENCY_CONFLICT"


async def test_turn_busy_and_expired_fence_cannot_commit(runtime):
    from retrieval_graph.storage.conversations import ConversationStore
    from retrieval_graph.storage.models import TurnRow

    store = ConversationStore(runtime.metadata)
    first = await claim(runtime)
    with pytest.raises(AppError) as raised:
        await claim(runtime, thread=first.thread_id)
    assert raised.value.code == "TURN_BUSY"
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, first.turn_id)
        row.lease_until = utcnow() - timedelta(seconds=1)
    resumed = await store.claim_turn(
        "alice", None, first.request_key, first.request_hash, "hello"
    )
    assert resumed.resumed and resumed.fence != first.fence
    with pytest.raises(AppError) as raised:
        await store.complete_turn(first, {"answer": "late"}, [])
    assert raised.value.code == "TURN_FENCED"


async def test_reservations_and_deadline_survive_reclaim(runtime):
    from retrieval_graph.storage.conversations import ConversationStore
    from retrieval_graph.storage.models import TurnRow

    store = ConversationStore(runtime.metadata)
    first = await claim(runtime)
    await store.reserve_action(first, "digest")
    await store.reserve_chat_call(first)
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, first.turn_id)
        row.lease_until = utcnow() - timedelta(seconds=1)
    resumed = await store.claim_turn(
        "alice", None, first.request_key, first.request_hash, "hello"
    )
    assert resumed.step_count == 1 and resumed.chat_calls == 1
    assert resumed.tokens_in is None and resumed.deadline == first.deadline
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, first.turn_id)
        row.deadline = utcnow() - timedelta(seconds=1)
        row.lease_until = row.deadline
    with pytest.raises(AppError) as raised:
        await store.claim_turn(
            "alice", None, first.request_key, first.request_hash, "hello"
        )
    assert raised.value.code == "TURN_INTERRUPTED"


async def test_thread_ownership_pagination_and_delete(runtime):
    from retrieval_graph.storage.conversations import ConversationStore

    store = ConversationStore(runtime.metadata)
    first = await claim(runtime)
    await store.complete_turn(first, {"answer": "one"}, [])
    second = await claim(runtime, thread=first.thread_id, message="next")
    await store.complete_turn(second, {"answer": "two"}, [])
    page = await store.list_messages("alice", first.thread_id, limit=2)
    assert len(page["messages"]) == 2 and page["next_cursor"]
    next_page = await store.list_messages(
        "alice", first.thread_id, after=page["next_cursor"], limit=2
    )
    assert next_page["messages"][0]["content"] == "next"
    with pytest.raises(AppError) as raised:
        await store.list_messages("bob", first.thread_id)
    assert raised.value.status == 404
    keys, pending = await store.begin_delete("alice", first.thread_id)
    assert not pending
    await store.finish_delete("alice", first.thread_id)
    with pytest.raises(AppError):
        await store.list_messages("alice", first.thread_id)
    assert (await store.list_threads("alice"))["conversations"] == []


async def test_cached_response_stale_after_source_delete(runtime):
    from retrieval_graph.storage.conversations import ConversationStore

    doc, _ = await runtime.ingest("alice", "a.txt", b"source")
    docs = await runtime.retrieve("alice", "source")
    versions = [
        {"chunk_id": d.metadata["chunk_id"], "generation": d.metadata["generation"]}
        for d in docs
    ]
    first = await claim(runtime)
    store = ConversationStore(runtime.metadata)
    await store.complete_turn(first, {"answer": "source"}, versions)
    await runtime.delete_document("alice", doc["document_id"])
    with pytest.raises(AppError) as raised:
        await store.claim_turn(
            "alice", None, first.request_key, first.request_hash, "hello"
        )
    assert raised.value.code == "RESULT_STALE"
