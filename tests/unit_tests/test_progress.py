"""Pin streaming ownership, fencing, bounded history and execution identity."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import TurnEventRow, TurnRow, utcnow

pytestmark = pytest.mark.anyio


def frames(text):
    return [
        json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")
    ]


async def test_stream_and_json_share_idempotency(client, runtime):
    await runtime.ingest("alice", "source.txt", b"Source facts.")
    key = uuid4().hex
    streamed = await client.post(
        "/api/chat/stream",
        json={"message": "Source?"},
        headers={"Idempotency-Key": key},
    )
    assert streamed.status_code == 200, streamed.text
    events = frames(streamed.text)
    assert events[0]["type"] == "accepted" and events[-1]["type"] == "terminal"
    assert "Source facts" not in streamed.text
    calls = runtime.provider.chat_calls
    response = await client.post(
        "/api/chat", json={"message": "Source?"}, headers={"Idempotency-Key": key}
    )
    assert (
        response.status_code == 200
        and response.json()["turn_id"] == events[0]["payload"]["turn_id"]
    )
    assert runtime.provider.chat_calls == calls
    replay_stream = await client.post(
        "/api/chat/stream",
        json={"message": "Source?"},
        headers={"Idempotency-Key": key},
    )
    assert (
        frames(replay_stream.text)[0]["payload"]["turn_id"]
        == response.json()["turn_id"]
    )
    assert runtime.provider.chat_calls == calls
    thread, turn = response.json()["thread_id"], response.json()["turn_id"]
    read = await client.get(f"/api/conversations/{thread}/turns/{turn}/events")
    assert (
        frames(read.text)[-1]["type"] == "terminal"
        and runtime.provider.chat_calls == calls
    )
    tail = await client.get(
        f"/api/conversations/{thread}/turns/{turn}/events",
        headers={"Last-Event-ID": str(events[-1]["sequence"])},
    )
    assert tail.status_code == 200 and not frames(tail.text)
    alien = await client.get(
        f"/api/conversations/{thread}/turns/{turn}/events",
        headers={"Authorization": "Bearer " + "b" * 32},
    )
    assert alien.status_code == 404
    await client.delete(f"/api/conversations/{thread}")
    async with runtime.metadata.session() as session:
        assert (
            await session.scalar(
                select(func.count())
                .select_from(TurnEventRow)
                .where(TurnEventRow.turn_id == turn)
            )
            == 0
        )


async def test_terminal_requires_commit_and_old_fence_cannot_append(runtime):
    claim = await runtime.conversations.claim_turn(
        "alice", None, uuid4().hex, "hash", "question"
    )
    with pytest.raises(AppError):
        await runtime.progress.append(claim, "terminal", {})
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, claim.turn_id)
        row.lease_until = utcnow() - timedelta(seconds=1)
    fresh = await runtime.conversations.claim_turn(
        "alice", None, claim.request_key, "hash", "question"
    )
    with pytest.raises(AppError):
        await runtime.progress.append(claim, "planning", {})
    await runtime.progress.append(
        fresh, "planning", {"stage": "route", "secret": "must disappear"}
    )
    page = await runtime.progress.list_after("alice", claim.thread_id, claim.turn_id, 0)
    assert "must disappear" not in json.dumps(page)


async def test_stream_rejects_invalid_requests_before_headers(client):
    assert (
        await client.post(
            "/api/chat/stream", json={"message": "hello"}, headers={"Authorization": ""}
        )
    ).status_code == 401
    key = uuid4().hex
    assert (
        await client.post(
            "/api/chat/stream",
            json={"message": "hello"},
            headers={"Idempotency-Key": key},
        )
    ).status_code == 200
    conflict = await client.post(
        "/api/chat/stream",
        json={"message": "different"},
        headers={"Idempotency-Key": key},
    )
    assert conflict.status_code == 409 and conflict.headers["content-type"].startswith(
        "application/json"
    )


async def test_progress_cap_preserves_terminal(runtime):
    claim = await runtime.conversations.claim_turn(
        "alice", None, uuid4().hex, "hash", "question"
    )
    for _ in range(202):
        await runtime.progress.append(claim, "planning", {"stage": "route"})
    await runtime.conversations.complete_turn(
        claim, {"answer": "done", "citations": []}, []
    )
    await runtime.progress.append(claim, "terminal", {"status": "completed"})
    async with runtime.metadata.session() as session:
        rows = (
            await session.scalars(
                select(TurnEventRow)
                .where(TurnEventRow.turn_id == claim.turn_id)
                .order_by(TurnEventRow.sequence)
            )
        ).all()
    assert len(rows) == 200 and rows[-1].event_type == "terminal"
