import copy
from uuid import uuid4

import pytest

from retrieval_graph.storage.models import ChunkRow, DocumentRow, TurnRow

pytestmark = pytest.mark.anyio


async def answered(client):
    upload = await client.post(
        "/api/documents",
        files={
            "file": (
                "guide.md",
                b"Synthetic retention is 30 days. Application needs approval.",
                "text/markdown",
            )
        },
    )
    assert upload.status_code == 201
    reply = await client.post("/api/chat", json={"message": "What is the retention?"})
    assert reply.status_code == 200
    value = reply.json()
    assert value.get("turn_id")
    return value, f"/api/conversations/{value['thread_id']}/turns/{value['turn_id']}"


async def test_owned_summary_and_full_chunk_are_read_only(client, runtime):
    reply, path = await answered(client)
    async with runtime.metadata.session() as session:
        turn = await session.get(TurnRow, reply["turn_id"])
        before = copy.deepcopy(
            {c.name: getattr(turn, c.name) for c in TurnRow.__table__.columns}
        )
        turn.response = {
            **turn.response,
            "checkpoint_key": "DO_NOT_EXPOSE",
            "memory": {**turn.response["memory"], "private": "DO_NOT_EXPOSE"},
        }
    counts = runtime.provider.chat_calls, runtime.provider.embed_calls
    detail = await client.get(path)
    assert detail.status_code == 200
    value = detail.json()
    assert value["status"] == "completed" and value["historical"] is True
    assert value["citations"][0]["source_status"] == "current"
    assert "DO_NOT_EXPOSE" not in detail.text
    assert (
        not {
            "fence",
            "lease_until",
            "deadline",
            "request_key",
            "request_hash",
            "checkpoint_key",
            "response",
        }
        & value.keys()
    )
    chunk = await client.get(path + "/citations/" + reply["citations"][0]["chunk_id"])
    assert chunk.status_code == 200 and "30 days" in chunk.json()["text"]
    assert not {"generation", "user_id", "embedding_version"} & chunk.json().keys()
    assert counts == (runtime.provider.chat_calls, runtime.provider.embed_calls)
    async with runtime.metadata.session() as session:
        turn = await session.get(TurnRow, reply["turn_id"])
        after = {c.name: getattr(turn, c.name) for c in TurnRow.__table__.columns}
        assert all(before[k] == after[k] for k in before if k != "response")


async def test_cross_user_thread_turn_and_unused_chunk_are_not_found(client):
    reply, path = await answered(client)
    chunk_path = path + "/citations/" + reply["citations"][0]["chunk_id"]
    for target in [path, chunk_path]:
        assert (
            await client.get(target, headers={"Authorization": "Bearer " + "b" * 32})
        ).status_code == 404
        assert (
            await client.get(target, headers={"Authorization": ""})
        ).status_code == 401
    assert (
        await client.get(path.replace(reply["thread_id"], uuid4().hex))
    ).status_code == 404
    assert (await client.get(path + "/citations/" + uuid4().hex)).status_code == 404
    other = (
        await client.post("/api/chat", json={"message": "another question"})
    ).json()
    assert (
        await client.get(path.replace(reply["turn_id"], other["turn_id"]))
    ).status_code == 404


@pytest.mark.parametrize(
    "change", ["deleted", "reimported", "embedding", "chunk_embedding"]
)
async def test_changed_source_never_serves_saved_excerpt_or_new_generation(
    client, runtime, change
):
    reply, path = await answered(client)
    citation = reply["citations"][0]
    if change in {"deleted", "reimported"}:
        assert (
            await client.delete("/api/documents/" + citation["document_id"])
        ).status_code == 200
        if change == "reimported":
            assert (
                await client.post(
                    "/api/documents",
                    files={
                        "file": (
                            "guide.md",
                            b"Synthetic retention is 30 days. Application needs approval.",
                            "text/markdown",
                        )
                    },
                )
            ).status_code == 201
    else:
        async with runtime.metadata.session() as session:
            row = await session.get(
                DocumentRow if change == "embedding" else ChunkRow,
                citation["document_id"]
                if change == "embedding"
                else citation["chunk_id"],
            )
            if change == "embedding":
                row.embedding_version = "changed"
            else:
                row.embedding_model_version = "changed"
    detail = (await client.get(path)).json()
    assert detail["citations"][0]["source_status"] == "stale"
    assert "snippet" not in detail["citations"][0]
    chunk = await client.get(path + "/citations/" + citation["chunk_id"])
    assert (
        chunk.status_code == 409 and chunk.json()["error"]["code"] == "CITATION_STALE"
    )


async def test_old_saved_response_without_turn_id_and_incomplete_turn(client, runtime):
    reply, path = await answered(client)
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, reply["turn_id"])
        row.response = {k: v for k, v in row.response.items() if k != "turn_id"}
    assert (await client.get(path)).json()["turn_id"] == reply["turn_id"]
    claim = await runtime.conversations.claim_turn(
        "alice", None, uuid4().hex, "synthetic", "pending"
    )
    pending = f"/api/conversations/{claim.thread_id}/turns/{claim.turn_id}"
    result = (await client.get(pending)).json()
    assert (
        result["status"] == "running"
        and result["summary"] is None
        and result["citations"] == []
    )
    assert (
        await client.get(pending + "/citations/" + reply["citations"][0]["chunk_id"])
    ).status_code == 404
    assert (
        await client.delete("/api/conversations/" + reply["thread_id"])
    ).status_code == 200
    assert (await client.get(path)).status_code == 404


async def test_memory_revocation_marks_historical_summary_without_reading_old_values(
    client, runtime, monkeypatch
):
    from unit_tests.test_memory import enable, extraction

    extraction(
        runtime,
        monkeypatch,
        [
            {
                "type": "preference",
                "key": "response_style",
                "value": "简洁",
                "confidence": 0.95,
            }
        ],
    )
    await enable(client, runtime)
    reply = (
        await client.post("/api/chat", json={"message": "请记住：回答简洁"})
    ).json()
    path = f"/api/conversations/{reply['thread_id']}/turns/{reply['turn_id']}"
    assert (await client.get(path)).json()["memory_state"] == "current"
    await client.delete("/api/memories/" + reply["memory"]["saved_ids"][0])
    detail = await client.get(path)
    assert detail.json()["memory_state"] == "changed"
    assert "简洁" not in detail.text


async def test_existing_owned_but_uncited_chunk_is_not_readable(client, runtime):
    reply, path = await answered(client)
    await client.post(
        "/api/documents",
        files={
            "file": (
                "other.md",
                b"Another completely separate synthetic source.",
                "text/markdown",
            )
        },
    )
    from sqlalchemy import select

    async with runtime.metadata.session() as session:
        unused = await session.scalar(
            select(ChunkRow.chunk_id).where(
                ChunkRow.document_id != reply["citations"][0]["document_id"]
            )
        )
    assert unused
    assert (await client.get(path + "/citations/" + unused)).status_code == 404


async def test_summary_nested_fields_are_bounded_and_unknown_values_not_exported(
    client, runtime
):
    reply, path = await answered(client)
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, reply["turn_id"])
        row.response = {
            **row.response,
            "retrieval": {
                "requested_mode": "dense",
                "effective_modes": ["dense", {"private": "SECRET"}],
                "fallback_reasons": ["x" * 1000] * 30,
                "runtime": "SECRET",
            },
            "memory": {"status": {"secret": "SECRET"}},
        }
    response = await client.get(path)
    summary = response.json()["summary"]
    assert "SECRET" not in response.text
    assert summary["retrieval"]["effective_modes"] == ["dense"]
    assert len(summary["retrieval"]["fallback_reasons"]) == 16
    assert max(map(len, summary["retrieval"]["fallback_reasons"])) == 128
    assert response.headers["cache-control"] == "no-store"
    async with runtime.metadata.session() as session:
        chunk = await session.get(ChunkRow, reply["citations"][0]["chunk_id"])
        chunk.text = "z" * 8001
    oversized = await client.get(
        path + "/citations/" + reply["citations"][0]["chunk_id"]
    )
    assert (
        oversized.status_code == 413
        and oversized.json()["error"]["code"] == "EVIDENCE_LIMIT"
    )


@pytest.mark.parametrize("change", ["global", "disabled", "expired", "revision"])
async def test_historical_memory_validity_is_checked_without_mutation(
    client, runtime, monkeypatch, change
):
    from datetime import timedelta

    from retrieval_graph.storage.models import MemoryRow, utcnow
    from unit_tests.test_memory import enable, extraction

    extraction(
        runtime,
        monkeypatch,
        [
            {
                "type": "preference",
                "key": "response_style",
                "value": "简洁",
                "confidence": 0.95,
            }
        ],
    )
    await enable(client, runtime)
    reply = (
        await client.post("/api/chat", json={"message": "请记住：回答简洁"})
    ).json()
    path = f"/api/conversations/{reply['thread_id']}/turns/{reply['turn_id']}"
    if change == "global":
        runtime.settings.memory_enabled = False
    elif change == "disabled":
        await client.put("/api/memories/settings", json={"enabled": False})
    else:
        async with runtime.metadata.session() as session:
            memory = await session.get(MemoryRow, reply["memory"]["saved_ids"][0])
            if change == "expired":
                memory.expires_at = utcnow() - timedelta(seconds=1)
            else:
                memory.revision += 1
    assert (await client.get(path)).json()["memory_state"] == "changed"


def test_browser_check_does_not_allow_implicit_live_execution(monkeypatch):
    from scripts.workbench_check import main

    monkeypatch.setattr(
        "sys.argv", ["workbench_check", "--folder", "private-evidence/not-created"]
    )
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0
