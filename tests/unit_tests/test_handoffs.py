"""Exercise consent, ownership fencing and human conversation transitions."""

from uuid import uuid4

import pytest

from retrieval_graph.handoff_service import decision
from retrieval_graph.schemas.models import ChatResponse

pytestmark = pytest.mark.anyio
BOB = {"Authorization": "Bearer " + "b" * 32}


async def library(client):
    return (await client.post("/api/knowledge-bases", json={"name": "人工接管测试"})).json()["knowledge_base_id"]


async def source(client, kb):
    return (await client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("manual.md", b"# Manual\nProject Iris port is 8101.")})).json()["source_id"]


async def build(client, runtime, kb, sid):
    base = f"/api/knowledge-bases/{kb}/sources/{sid}"
    preview = (await client.post(base + "/preview")).json()
    job = (await client.post(base + "/build", json={"preview_hash": preview["preview_hash"]})).json()
    await runtime.ingest_jobs.execute(job["job_id"])


async def setup_case(client):
    kb = await library(client)
    base = f"/api/knowledge-bases/{kb}"
    await client.put(base + "/members", json={"user_id": "bob", "role": "reader"})
    thread = (await client.post(base + "/conversations", headers=BOB)).json()["thread_id"]
    path = base + f"/conversations/{thread}/handoff"
    body = {"request_key": uuid4().hex, "content": "请人工核对设备告警，不共享其他私人聊天。"}
    result = await client.post(path, json=body, headers=BOB)
    assert result.status_code == 200, result.text
    return base, thread, result.json(), body


async def command(client, base, case, action, content="", headers=None, key=None):
    return await client.post(base + f"/handoffs/{case['case_id']}/actions", headers=headers, json={"action": action, "content": content, "request_key": key or uuid4().hex, "expected_version": case["version"]})


async def test_explicit_permission_private_history_and_idempotency(client, runtime):
    base, thread, case, body = await setup_case(client)
    assert (await client.get(base + "/handoffs")).status_code == 403
    assert (await client.get(base + f"/handoffs/{case['case_id']}")).status_code == 404
    repeat = await client.post(base + f"/conversations/{thread}/handoff", json=body, headers=BOB)
    assert repeat.json()["version"] == 1
    conflict = await client.post(base + f"/conversations/{thread}/handoff", json=body | {"content": "different"}, headers=BOB)
    assert conflict.status_code == 409
    await client.put(base + "/members/alice/service-access", json={"enabled": True})
    assert len((await client.get(base + "/handoffs")).json()["cases"]) == 1
    assert (await client.get(base + f"/conversations/{thread}/messages")).status_code == 404
    assert (await client.get(base + f"/handoffs/{case['case_id']}")).status_code == 200
    blocked = await client.post(base + "/chat", json={"message": "继续", "thread_id": thread}, headers=BOB)
    assert blocked.json()["error"]["code"] == "HUMAN_CONTROL"
    assert runtime.provider.chat_calls == 0
    assert (await client.delete(base)).json()["error"]["code"] == "HANDOFF_ACTIVE"
    assert (await client.put(base + "/members/bob/service-access", headers=BOB, json={"enabled": True})).status_code == 403
    other = await library(client)
    assert (await client.get(f"/api/knowledge-bases/{other}/handoffs/{case['case_id']}")).status_code == 404


async def test_completed_answer_replay_blocked_and_minimal_context(client):
    kb = await library(client)
    base = f"/api/knowledge-bases/{kb}"
    key = uuid4().hex
    answer = await client.post(base + "/chat", json={"message": "未建立资料时如何处理？"}, headers={"Idempotency-Key": key})
    assert answer.status_code == 200
    thread = answer.json()["thread_id"]
    case = await client.post(base + f"/conversations/{thread}/handoff", json={"request_key": uuid4().hex, "content": "请求人工帮助"})
    assert case.status_code == 200
    assert "messages" not in case.json()["summary"]
    replay = await client.post(base + "/chat", json={"message": "未建立资料时如何处理？"}, headers={"Idempotency-Key": key})
    assert replay.json()["error"]["code"] == "HUMAN_CONTROL"


async def test_claim_reply_close_reopen_and_resume(client):
    base, thread, case, _ = await setup_case(client)
    await client.put(base + "/members/alice/service-access", json={"enabled": True})
    result = await command(client, base, case, "claim")
    assert result.status_code == 200, result.text
    claimed = result.json()
    await client.put(base + "/members/bob/service-access", json={"enabled": True})
    assert (await command(client, base, claimed, "claim", headers=BOB)).status_code == 409
    key = uuid4().hex
    reply = await command(client, base, claimed, "reply", "请先断电并按手册检查。", key=key)
    assert reply.status_code == 200
    replay = await command(client, base, claimed, "reply", "请先断电并按手册检查。", key=key)
    assert replay.json()["version"] == reply.json()["version"]
    assert (await command(client, base, claimed, "close", "旧版本结案")).status_code == 409
    closed = (await command(client, base, reply.json(), "close", "已确认解决。" )).json()
    assert closed["control_mode"] == "closed"
    assert (await command(client, base, closed, "resume_ai")).status_code == 409
    reopened = (await command(client, base, closed, "reopen", headers=BOB)).json()
    assert reopened["status"] == "waiting"
    reclaimed = (await command(client, base, reopened, "claim")).json()
    closed = (await command(client, base, reclaimed, "close", "再次核对完成")).json()
    resumed = await command(client, base, closed, "resume_ai", headers=BOB)
    assert resumed.json()["control_mode"] == "ai"
    history = (await client.get(base + f"/handoffs/{case['case_id']}", headers=BOB)).json()
    assert len([e for e in history["events"] if e["action"] == "reply"]) == 1
    assert (await client.delete(base + f"/conversations/{thread}", headers=BOB)).status_code == 200
    assert (await client.get(base + f"/handoffs/{case['case_id']}")).status_code == 404


async def test_takeover_fences_running_answer_and_replay(client, runtime):
    runtime.settings.async_ingest_enabled = True
    kb = await library(client)
    await build(client, runtime, kb, await source(client, kb))
    base = f"/api/knowledge-bases/{kb}"
    thread = (await client.post(base + "/conversations")).json()["thread_id"]
    key = uuid4().hex

    async def takeover():
        result = await client.post(base + f"/conversations/{thread}/handoff", json={"request_key": uuid4().hex, "content": "生成中转人工"})
        assert result.status_code == 200, result.text

    runtime.provider.before_answer = takeover
    body = {"message": "说明资料", "thread_id": thread}
    response = await client.post(base + "/chat", json=body, headers={"Idempotency-Key": key})
    assert response.status_code == 409, response.text
    messages = (await client.get(base + f"/conversations/{thread}/messages")).json()["messages"]
    assert [m["role"] for m in messages] == ["human"]
    assert (await client.post(base + "/chat", json=body, headers={"Idempotency-Key": key})).status_code == 409


async def test_revocation_and_expired_lease_reassignment(client, runtime):
    from datetime import timedelta

    from sqlalchemy import select

    from retrieval_graph.storage.handoffs import HandoffRow
    from retrieval_graph.storage.models import utcnow

    base, _, case, _ = await setup_case(client)
    for user in ("alice", "bob"):
        await client.put(base + f"/members/{user}/service-access", json={"enabled": True})
    claimed = (await command(client, base, case, "claim")).json()
    async with runtime.metadata.session() as session:
        row = await session.scalar(select(HandoffRow).where(HandoffRow.case_id == case["case_id"]))
        row.lease_until = utcnow() - timedelta(seconds=1)
    assert (await command(client, base, claimed, "reply", "expired")).status_code == 409
    reassigned = (await command(client, base, claimed, "claim", headers=BOB)).json()
    assert reassigned["assignee_id"] == "bob"
    await client.put(base + "/members/bob/service-access", json={"enabled": False})
    assert (await command(client, base, reassigned, "close", "revoked", headers=BOB)).status_code == 409
    claimed = (await command(client, base, reassigned, "claim")).json()
    assert claimed["assignee_id"] == "alice"
    await client.delete(base + "/members/bob")
    assert (await client.get(base + f"/handoffs/{case['case_id']}", headers=BOB)).status_code == 404


@pytest.mark.parametrize("reason,outcome,category", [
    ("conflicting_evidence", "needs_clarification", "conflict"),
    ("knowledge_scope_required", "needs_clarification", "clarify"),
    ("tool_timeout", None, "dependency_failed"),
    ("no_evidence", None, "insufficient_evidence"),
    ("step_limit", None, "budget_exhausted"),
    (None, "answered", "answered"),
])
async def test_safe_agent_decision(reason, outcome, category):
    response = ChatResponse(answer="safe", citations=[], thread_id="t", trace_id="x", reason=reason, outcome=outcome)
    assert decision(response)["category"] == category
