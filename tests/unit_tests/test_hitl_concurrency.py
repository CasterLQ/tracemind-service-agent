"""Verify active AI preemption on handoff, heartbeat fence cancel, state machine, and LangGraph interrupt()."""

import asyncio
import json
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.handoff_service import (
    HANDOFF_TRANSITIONS,
    HandoffInput,
    HandoffService,
    validate_transition,
)
from retrieval_graph.knowledge_identity import session_owner
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.providers.base import Completion
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.storage.models import ConversationRow, MessageRow, TurnRow
from retrieval_graph.support.graph import support_checkpoint_key
from retrieval_graph.support.models import DeviceRow, TicketRow
from retrieval_graph.version_service import VersionService

pytestmark = pytest.mark.anyio


def test_handoff_state_machine_table_and_illegal_transitions():
    assert validate_transition("ai", "request") == ("waiting", "waiting")
    assert validate_transition("waiting", "claim") == ("human", "human")
    assert validate_transition("human", "close") == ("closed", "closed")
    assert validate_transition("closed", "resume_ai") == ("closed", "ai")
    assert validate_transition("closed", "reopen") == ("waiting", "waiting")
    assert ("waiting", "close") not in HANDOFF_TRANSITIONS
    for mode, act, code in (
        ("ai", "claim", "HANDOFF_FORBIDDEN"),
        ("waiting", "resume_ai", "HANDOFF_FORBIDDEN"),
        ("human", "resume_ai", "HANDOFF_FORBIDDEN"),
        ("closed", "reply", "HANDOFF_CLOSED"),
        ("closed", "claim", "HANDOFF_FORBIDDEN"),
    ):
        with pytest.raises(AppError) as exc:
            validate_transition(mode, act)
        assert exc.value.code == code


async def test_handoff_preempts_inflight_ai_immediately_and_emits_sse_event(
    runtime, monkeypatch
):
    await runtime.open()
    knowledge = KnowledgeService(runtime)
    handoff = HandoffService(knowledge)
    kb = (await knowledge.create("alice", LibraryInput(name="hitl-preempt")))[
        "knowledge_base_id"
    ]
    await runtime.ingest("kb:" + kb, "manual.txt", b"04211 Selector TMC overheat")
    thread_id = (await handoff.new_thread("alice", kb))["thread_id"]

    entered_model = asyncio.Event()
    calls = 0

    async def slow_complete(messages, **kwargs):
        nonlocal calls
        del messages, kwargs
        calls += 1
        entered_model.set()
        await asyncio.sleep(10)
        return Completion('{"answer":"should never commit","chunk_ids":[]}', 10, 5)

    monkeypatch.setattr(runtime.provider, "complete", slow_complete)

    async def run_chat():
        async with VersionService(knowledge).scope("alice", kb, thread_id):
            return await ConversationService(runtime).chat(
                session_owner(kb, "alice"),
                ChatRequest(message="04211 如何处理", thread_id=thread_id),
                uuid4().hex,
                "trace-preempt",
            )

    chat_task = asyncio.create_task(run_chat())
    await asyncio.wait_for(entered_model.wait(), timeout=5)

    # Human takeover occurs while AI is blocked inside model call
    case = await handoff.request(
        "alice",
        kb,
        thread_id,
        HandoffInput(request_key=uuid4().hex, content="请人工接管"),
    )
    assert case["control_mode"] == "waiting"

    # In-flight AI must be cancelled promptly (well before the 10s sleep!)
    with pytest.raises(AppError) as err:
        await asyncio.wait_for(chat_task, timeout=2.0)
    assert err.value.code == "HUMAN_CONTROL"
    assert calls == 1  # No subsequent LLM stages executed!

    # Zero AI messages persisted, turn marked interrupted, SSE has preempted event
    async with runtime.metadata.session() as session:
        ai_count = await session.scalar(
            select(func.count())
            .select_from(MessageRow)
            .where(MessageRow.thread_id == thread_id, MessageRow.role == "ai")
        )
        turn = await session.scalar(
            select(TurnRow).where(TurnRow.thread_id == thread_id)
        )
    assert ai_count == 0
    assert turn is not None and turn.status == "interrupted"

    progress = await runtime.progress.list_after(
        session_owner(kb, "alice"), thread_id, turn.turn_id
    )
    types = [e["type"] for e in progress["events"]]
    assert "preempted" in types
    preempt_evt = next(e for e in progress["events"] if e["type"] == "preempted")
    assert preempt_evt["payload"] == {"status": "human_takeover"}


async def test_cross_process_fence_rotation_cancels_inflight_ai_via_heartbeat(
    runtime, monkeypatch
):
    await runtime.open()
    knowledge = KnowledgeService(runtime)
    handoff = HandoffService(knowledge)
    kb = (await knowledge.create("alice", LibraryInput(name="hitl-cross-proc")))[
        "knowledge_base_id"
    ]
    await runtime.ingest("kb:" + kb, "manual.txt", b"E07 fan inspection")
    thread_id = (await handoff.new_thread("alice", kb))["thread_id"]
    runtime.settings.turn_lease_seconds = 0.45  # heartbeat fires every 150ms

    entered_model = asyncio.Event()

    async def slow_complete(messages, **kwargs):
        del messages, kwargs
        entered_model.set()
        await asyncio.sleep(10)
        return Completion('{"answer":"late","chunk_ids":[]}', 10, 5)

    monkeypatch.setattr(runtime.provider, "complete", slow_complete)

    async def run_chat():
        async with VersionService(knowledge).scope("alice", kb, thread_id):
            return await ConversationService(runtime).chat(
                session_owner(kb, "alice"),
                ChatRequest(message="E07?", thread_id=thread_id),
                uuid4().hex,
                "trace-cross-proc",
            )

    chat_task = asyncio.create_task(run_chat())
    await asyncio.wait_for(entered_model.wait(), timeout=5)

    # Simulate another process rotating fence & flipping control_mode directly in SQL
    async with runtime.metadata.uow() as session:
        conv = await session.get(ConversationRow, thread_id)
        assert conv is not None
        conv.control_mode = "waiting"
        turn = await session.scalar(
            select(TurnRow).where(TurnRow.thread_id == thread_id)
        )
        assert turn is not None
        turn.fence = uuid4().hex

    with pytest.raises(AppError) as err:
        await asyncio.wait_for(chat_task, timeout=2.0)
    assert err.value.code in {"HUMAN_CONTROL", "TURN_FENCED"}

    async with runtime.metadata.session() as session:
        ai_count = await session.scalar(
            select(func.count())
            .select_from(MessageRow)
            .where(MessageRow.thread_id == thread_id, MessageRow.role == "ai")
        )
    assert ai_count == 0


@pytest.mark.parametrize("decision", ["confirm", "cancel"])
async def test_support_ticket_uses_langgraph_interrupt_and_command_resume(
    runtime, client, monkeypatch, decision
):
    runtime.settings.support_agent_enabled = True
    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="hitl-support")))[
        "knowledge_base_id"
    ]
    await runtime.ingest(
        "kb:" + kb,
        "pump.txt",
        b"E07 Pump fault: inspect intake valve and replace filter.",
        knowledge_model="TracePump-X1",
        knowledge_version="v1",
    )
    async with runtime.metadata.uow() as session:
        session.add(
            DeviceRow(
                device_id=uuid4().hex,
                user_id="alice",
                asset_code="A102",
                model="TracePump-X1",
                knowledge_version="v1",
                status="active",
                revision=1,
            )
        )

    step = 0

    async def scripted_complete(messages, **kwargs):
        nonlocal step
        del messages, kwargs
        step += 1
        if step == 1:
            return Completion(
                json.dumps(
                    {
                        "tool": "get_device",
                        "arguments": {"asset_code": "A102"},
                        "answer": "核对设备 A102。",
                    },
                    ensure_ascii=False,
                ),
                30,
                15,
            )
        if step == 2:
            return Completion(
                json.dumps(
                    {
                        "tool": "search_knowledge",
                        "arguments": {"query": "E07 Pump fault"},
                        "answer": "检索 E07 故障资料。",
                    },
                    ensure_ascii=False,
                ),
                30,
                15,
            )
        return Completion(
            json.dumps(
                {
                    "tool": "prepare_service_ticket",
                    "arguments": {
                        "summary": "A102 报 E07，建议检查进水阀并更换滤网（待确认草稿）。"
                    },
                    "answer": "已生成待确认工单草稿。",
                },
                ensure_ascii=False,
            ),
            40,
            20,
        )

    monkeypatch.setattr(runtime.provider, "complete", scripted_complete)

    start_resp = await client.post(
        "/api/support/runs",
        json={
            "message": "A102 报 E07，帮我安排维修工单",
            "asset_code": "A102",
            "knowledge_base_id": kb,
        },
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert start_resp.status_code == 200
    run = start_resp.json()
    assert run["status"] == "awaiting_confirmation"
    action_id = run["action"]["action_id"]

    # Verify LangGraph checkpointer actually holds a paused interrupt() snapshot!
    ckpt_key = support_checkpoint_key("alice", run["run_id"])
    saved_tuple = await runtime.checkpoints.saver.aget_tuple(
        {"configurable": {"thread_id": ckpt_key, "checkpoint_ns": ""}}
    )
    assert saved_tuple is not None
    assert saved_tuple.pending_writes  # LangGraph interrupt writes persisted!

    # Zero tickets exist before human confirmation
    async with runtime.metadata.session() as session:
        before_tickets = await session.scalar(
            select(func.count()).select_from(TicketRow)
        )
    assert before_tickets == 0

    # Resume paused LangGraph via confirm or cancel endpoint
    res = await client.post(f"/api/support/actions/{action_id}/{decision}")
    assert res.status_code == 200
    body = res.json()

    # Support checkpoint must be cleaned up after terminal resume
    after_tuple = await runtime.checkpoints.saver.aget_tuple(
        {"configurable": {"thread_id": ckpt_key, "checkpoint_ns": ""}}
    )
    assert after_tuple is None

    async with runtime.metadata.session() as session:
        after_tickets = await session.scalar(
            select(func.count()).select_from(TicketRow)
        )
    if decision == "confirm":
        assert after_tickets == 1
        assert body["ticket_id"]
        # Idempotent replay after checkpoint cleanup returns the exact same ticket
        replay = await client.post(f"/api/support/actions/{action_id}/confirm")
        assert replay.status_code == 200
        assert replay.json()["ticket_id"] == body["ticket_id"]
    else:
        assert after_tickets == 0
        assert body["status"] == "cancelled"
