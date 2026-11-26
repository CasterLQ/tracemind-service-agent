from datetime import timedelta

import pytest
from sqlalchemy import func, select

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import utcnow
from retrieval_graph.support.models import ActionRow, DeviceRow, TicketRow
from retrieval_graph.support.service import SupportService


@pytest.mark.anyio
async def test_owned_device_and_ticket(runtime):
    service = SupportService(runtime.metadata)
    await service.seed("alice")
    assert (await service.device("alice", "A102"))["synthetic"] is True
    with pytest.raises(AppError) as exc:
        await service.device("bob", "A102")
    assert exc.value.status == 404
    with pytest.raises(AppError):
        await service.ticket("bob", "missing")


@pytest.mark.anyio
async def test_missing_device_clarifies(runtime):
    from retrieval_graph.support.graph import drive

    service = SupportService(runtime.metadata)
    run, created = await service.start("alice", "a" * 32, "设备故障", None)
    assert created
    await drive(runtime, "alice", run["run_id"])
    assert (await service.run("alice", run["run_id"]))["status"] == "needs_input"
    await service.seed("alice")
    async with runtime.metadata.session() as session:
        from uuid import uuid4

        session.add(
            DeviceRow(
                device_id=uuid4().hex, user_id="alice", asset_code="B202", model="demo"
            )
        )
    ambiguous, _ = await service.start(
        "alice", "f" * 32, "A102还是B202我不确定，报E07帮我安排维修", None
    )
    assert (await drive(runtime, "alice", ambiguous["run_id"]))[
        "status"
    ] == "needs_input"
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TicketRow)) == 0


async def draft(runtime):
    service = SupportService(runtime.metadata)
    await service.seed("alice")
    run, _ = await service.start("alice", "c" * 32, "A102故障", "A102")
    await service.set_state("alice", run["run_id"], "running", {})
    document, _ = await runtime.ingest(
        "alice", "demo.txt", "TracePump-Demo E07表示滤网堵塞。".encode(), knowledge_model="TracePump-Demo", knowledge_version="demo-v1"
    )
    from retrieval_graph.storage.models import ChunkRow

    async with runtime.metadata.session() as session:
        chunk = await session.scalar(
            select(ChunkRow).where(ChunkRow.document_id == document["document_id"])
        )
        refs = [
            {
                "chunk_id": chunk.chunk_id,
                "generation": chunk.generation,
                "document_id": chunk.document_id,
                "filename": "demo.txt",
            }
        ]
    facts = [{"kind": "get_device", "value": await service.device("alice", "A102")}]
    action = await service.prepare("alice", run["run_id"], "检测故障", refs, facts)
    return service, action["action_id"]


@pytest.mark.anyio
async def test_confirmation_is_idempotent(runtime):
    service, action = await draft(runtime)
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TicketRow)) == 0
    first = await service.confirm("alice", action)
    second = await service.confirm("alice", action)
    assert first["ticket_id"] == second["ticket_id"]
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TicketRow)) == 1
    with pytest.raises(AppError):
        await service.confirm("bob", action)


@pytest.mark.anyio
async def test_expiry_revision_and_cancel(runtime):
    service, action = await draft(runtime)
    async with runtime.metadata.session() as session:
        row = await session.get(ActionRow, action)
        row.expires_at = utcnow() - timedelta(seconds=1)
    with pytest.raises(AppError):
        await service.confirm("alice", action)
    async with runtime.metadata.session() as session:
        row = await session.get(ActionRow, action)
        row.expires_at = utcnow() + timedelta(minutes=1)
        from retrieval_graph.storage.models import DocumentRow

        document = await session.get(
            DocumentRow, row.payload["citations"][0]["document_id"]
        )
        document.status = "deleted"
    with pytest.raises(AppError):
        await service.confirm("alice", action)
    async with runtime.metadata.session() as session:
        row = await session.get(ActionRow, action)
        document = await session.get(
            DocumentRow, row.payload["citations"][0]["document_id"]
        )
        document.status = "ready"
        device = await session.get(DeviceRow, row.device_id)
        device.revision += 1
    with pytest.raises(AppError):
        await service.confirm("alice", action)
    await service.cancel("alice", action)
    with pytest.raises(AppError):
        await service.confirm("alice", action)


@pytest.mark.anyio
async def test_tool_validation_and_budget(runtime):
    from pydantic import ValidationError

    from retrieval_graph.support.schemas import Decision

    with pytest.raises(ValidationError):
        Decision.model_validate({"tool": "execute_sql", "arguments": {}})
    service = SupportService(runtime.metadata)
    run, _ = await service.start("alice", "d" * 32, "test", None)
    await service.set_state("alice", run["run_id"], "running", {})
    for _ in range(8):
        await service.reserve("alice", run["run_id"], "chat")
    with pytest.raises(AppError):
        await service.reserve("alice", run["run_id"], "chat")
    replay, created = await service.start("alice", "d" * 32, "test", None)
    assert not created and replay["chat_attempts"] == 8
    with pytest.raises(AppError):
        await service.start("alice", "d" * 32, "changed", None)
    # Exercise the actual support graph with explicit offline model decisions.
    import json

    from retrieval_graph.providers.base import Completion
    from retrieval_graph.support.graph import drive
    from retrieval_graph.support.tools import SupportTools

    with pytest.raises(ValidationError):
        await SupportTools(runtime).execute(
            "alice", "get_device", {"asset_code": "A102", "user_id": "bob"}
        )
    await service.seed("alice")
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    kb = (await KnowledgeService(runtime).create("alice", LibraryInput(name="graph manuals")))["knowledge_base_id"]
    await runtime.ingest("kb:"+kb, "graph.txt", "TracePump-Demo E07表示滤网堵塞。".encode(), knowledge_model="TracePump-Demo", knowledge_version="demo-v1")
    sequence = iter(
        [
            {"tool": "get_device", "arguments": {"asset_code": "A102"}},
            {"tool": "get_device_history", "arguments": {"asset_code": "A102"}},
            {"tool": "search_knowledge", "arguments": {"query": "TracePump-Demo E07"}},
            {
                "tool": "prepare_service_ticket",
                "arguments": {"summary": "E07滤网故障，待用户确认建单。"},
            },
        ]
    )

    async def complete(**kwargs):
        return Completion(json.dumps(next(sequence)), 1, 1)

    runtime.complete = complete
    run, _ = await service.start("alice", "e" * 32, "A102设备报E07，安排维修", "A102", kb)
    outcome = await drive(runtime, "alice", run["run_id"])
    assert outcome["status"] == "awaiting_confirmation"
    assert outcome["action"]["payload"]["citations"]
    assert outcome["tool_calls"] == 4


@pytest.mark.anyio
async def test_transaction_failure_does_not_create_ticket(runtime, monkeypatch):
    service, action = await draft(runtime)
    original = service.audit

    def fail(*args, **kwargs):
        raise RuntimeError("synthetic transaction failure")

    monkeypatch.setattr(service, "audit", fail)
    with pytest.raises(RuntimeError):
        await service.confirm("alice", action)
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TicketRow)) == 0
        assert (await session.get(ActionRow, action)).status == "pending"
    monkeypatch.setattr(service, "audit", original)
    assert (await service.confirm("alice", action))["status"] == "open"
