"""Check library isolation and construction using real repositories and offline providers."""

from uuid import uuid4

import pytest

pytestmark = pytest.mark.anyio
BOB = {"Authorization": "Bearer " + "b" * 32}


async def library(client, name="手册库"):
    response = await client.post("/api/knowledge-bases", json={"name": name})
    assert response.status_code == 201, response.text
    return response.json()["knowledge_base_id"]


async def source(client, kb, content=b"# Manual\nProject Iris port is 8101."):
    response = await client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("manual.md", content)})
    assert response.status_code == 201, response.text
    return response.json()["source_id"]


async def build(client, runtime, kb, sid):
    base = f"/api/knowledge-bases/{kb}/sources/{sid}"
    preview = await client.post(base + "/preview")
    assert preview.status_code == 200, preview.text
    before = runtime.provider.embed_calls
    response = await client.post(base + "/build", json={"preview_hash": preview.json()["preview_hash"]})
    assert response.status_code == 202, response.text
    assert runtime.provider.embed_calls == before
    await runtime.ingest_jobs.execute(response.json()["job_id"])
    row = await runtime.ingest_jobs.store.detail("kb:" + kb, response.json()["job_id"])
    assert row["status"] == "completed", row
    return row


async def test_library_roles_originals_preview_and_dedup(client, runtime):
    kb = await library(client)
    base = f"/api/knowledge-bases/{kb}"
    assert (await client.get(base, headers=BOB)).status_code == 404
    sid = await source(client, kb)
    assert sid == await source(client, kb)
    assert runtime.provider.embed_calls == 0
    preview = await client.post(f"{base}/sources/{sid}/preview")
    assert preview.json()["chunk_count"] >= 1
    assert "Iris" in preview.json()["chunks"][0]["text"]
    assert (await client.put(base + "/members", json={"user_id": "bob", "role": "reader"})).status_code == 200
    assert (await client.get(base, headers=BOB)).status_code == 200
    assert (await client.get(f"{base}/sources/{sid}/original", headers=BOB)).content.startswith(b"# Manual")
    assert (await client.post(base + "/sources", files={"file": ("x.txt", b"bad")}, headers=BOB)).status_code == 403
    assert (await client.get(base + "/members", headers=BOB)).status_code == 403
    assert (await client.put(base + "/members", json={"user_id": "alice", "role": "reader"})).status_code == 409
    assert (await client.delete(base + "/members/bob")).status_code == 204
    assert (await client.get(f"{base}/sources/{sid}/original", headers=BOB)).status_code == 404


@pytest.mark.parametrize("mode", ["dense", "hybrid", "hybrid_rerank"])
async def test_shared_knowledge_private_chat_and_cross_library_isolation(client, runtime, mode):
    runtime.settings.async_ingest_enabled = True
    first, second = await library(client), await library(client, "另一个库")
    sid = await source(client, first)
    job = await build(client, runtime, first, sid)
    base = f"/api/knowledge-bases/{first}"
    await client.put(base + "/members", json={"user_id": "bob", "role": "reader"})
    body = {"message": "资料说明什么？", "retrieval_mode": mode}
    key = uuid4().hex
    result = await client.post(base + "/chat", json=body, headers={**BOB, "Idempotency-Key": key})
    assert result.status_code == 200, result.text
    answer = result.json()
    assert answer["citations"][0]["document_id"] == job["document_id"]
    calls = runtime.provider.chat_calls
    replay = await client.post(base + "/chat", json=body, headers={**BOB, "Idempotency-Key": key})
    assert replay.status_code == 200 and runtime.provider.chat_calls == calls
    thread, turn = answer["thread_id"], answer["turn_id"]
    assert (await client.get(base + f"/conversations/{thread}/messages")).status_code == 404
    assert (await client.get(base + f"/conversations/{thread}/messages", headers=BOB)).status_code == 200
    cid = answer["citations"][0]["chunk_id"]
    assert (await client.get(base + f"/conversations/{thread}/turns/{turn}/citations/{cid}", headers=BOB)).status_code == 200
    other = await client.post(f"/api/knowledge-bases/{second}/chat", json=body)
    assert other.status_code == 200 and not other.json()["citations"]
    legacy = await client.post("/api/chat", json=body)
    assert legacy.status_code == 200 and not legacy.json()["citations"]
    assert (await client.post(f"/api/knowledge-bases/{second}/chat", json={**body, "thread_id": thread})).status_code == 404
    await client.delete(base + "/members/bob")
    assert (await client.post(base + "/chat", json=body, headers={**BOB, "Idempotency-Key": key})).status_code == 404


async def test_preview_binding_worker_snapshot_and_delete(client, runtime):
    runtime.settings.async_ingest_enabled = True
    kb = await library(client)
    sid = await source(client, kb)
    base = f"/api/knowledge-bases/{kb}"
    invalid = await client.post(f"{base}/sources/{sid}/build", json={"preview_hash": "0" * 64})
    assert invalid.status_code == 409
    job = await build(client, runtime, kb, sid)
    # Originals survive worker completion, whose transient bytes are removed.
    assert (await client.get(f"{base}/sources/{sid}/original")).status_code == 200
    assert (await client.delete(f"{base}/sources/{sid}")).status_code == 409
    assert (await client.delete(base + "/documents/" + job["document_id"])).status_code == 200
    assert (await client.delete(f"{base}/sources/{sid}")).status_code == 204
    assert (await client.delete(base)).status_code == 204
    assert (await client.get(base)).status_code == 404


async def test_revocation_during_answer_withholds_response(client, runtime):
    runtime.settings.async_ingest_enabled = True
    kb = await library(client)
    await build(client, runtime, kb, await source(client, kb))
    base = f"/api/knowledge-bases/{kb}"
    await client.put(base + "/members", json={"user_id": "bob", "role": "reader"})

    async def revoke():
        await client.delete(base + "/members/bob")

    runtime.provider.before_answer = revoke
    response = await client.post(base + "/chat", json={"message": "说明资料"}, headers=BOB)
    assert response.status_code == 404, response.text
    from sqlalchemy import func, select

    from retrieval_graph.knowledge_identity import session_owner
    from retrieval_graph.storage.models import MessageRow, TurnRow
    owner = session_owner(kb, "bob")
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TurnRow).where(
            TurnRow.user_id == owner, TurnRow.status == "completed"
        )) == 0
        assert await session.scalar(select(func.count()).select_from(MessageRow).where(
            MessageRow.user_id == owner, MessageRow.role == "ai"
        )) == 0
