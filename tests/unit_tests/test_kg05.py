"""Regress graph-enhanced retrieval through the existing grounded-answer workflow."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from retrieval_graph.knowledge_identity import (
    index_scope,
    knowledge_actor,
    session_owner,
)
from retrieval_graph.knowledge_scope import KnowledgeScope, current_scope
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.search.graph_recall import GraphRecall
from retrieval_graph.search.hybrid import SearchService

pytestmark = pytest.mark.anyio


async def test_budget_refusal_identifies_fixed_model_manual_and_cross_model_limit(runtime, client, graph_case, monkeypatch):
    from retrieval_graph.providers.base import Completion

    kb, _, _, _ = graph_case
    original = runtime.provider.complete
    async def insufficient(messages, **kwargs):
        if "阶段 verify" in messages[0]["content"]:
            return Completion('{"sufficient":false,"next_action":{"name":"search_knowledge","arguments":{"query":"E07?"}}}', 1, 1)
        return await original(messages, **kwargs)
    monkeypatch.setattr(runtime.provider, "complete", insufficient)
    runtime.settings.agent_max_chat_calls = 4
    response = await client.post(f"/api/knowledge-bases/{kb}/chat", json={"message": "BX-1设备的E07能直接套用AX-1的维修建议吗？请给BX-1的步骤。", "retrieval_mode": "graph_hybrid", "knowledge_model": "AX-1", "knowledge_version": "v1"})
    assert response.status_code == 200
    value = response.json()
    assert value["reason"] == "chat_call_limit"
    assert value["citations"] == []
    for fragment in ("AX-1", "v1", "调用上限", "其他型号", "不能跨型号", "目标型号"):
        assert fragment in value["answer"]
    assert value["outcome"] == "budget_exhausted"


def test_graph_hybrid_is_a_normal_request_mode():
    assert (
        ChatRequest(message="E07?", retrieval_mode="graph_hybrid").retrieval_mode
        == "graph_hybrid"
    )


@pytest.fixture
async def graph_case(runtime):
    from retrieval_graph.contracts.knowledge_graph import (
        GraphProfile,
        validate_extraction,
    )
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.storage.graph_snapshots import GraphSnapshots
    from retrieval_graph.storage.knowledge import LibraryRow
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.storage.versions import VersionRow
    from retrieval_graph.version_service import VersionInput, VersionService

    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="KG05 synthetic")))[
        "knowledge_base_id"
    ]
    sources = [
        await knowledge.upload(
            "alice", kb, "fault.txt", b"AX-1 E07 involves Fan.", "AX-1", "v1"
        ),
        await knowledge.upload(
            "alice",
            kb,
            "action.txt",
            b"AX-1 Inspect Fan only if stopped.",
            "AX-1",
            "v1",
        ),
    ]
    versions = VersionService(knowledge)
    vid = (
        await versions.create(
            "alice",
            kb,
            VersionInput(
                name="graph",
                source_ids=[s["source_id"] for s in sources],
                samples=[{"question": "E07", "source_id": sources[0]["source_id"]}],
            ),
        )
    )["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    pipeline = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    preview = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
    await pipeline.execute(preview["job_id"])
    task = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=vid,
        preview_job_id=preview["job_id"],
    )
    await pipeline.execute(task["job_id"])
    store = GraphExtractionStore(runtime.metadata)
    profile = GraphProfile(
        model=runtime.settings.chat_model,
        endpoint_hash=sha256(runtime.settings.chat_base_url.encode()).hexdigest(),
        scope_confirmed=True,
    )
    units = []
    for chunk_id in await store.chunks("alice", kb, vid):
        unit = await store.prepare("alice", kb, vid, chunk_id, profile)
        async with runtime.metadata.uow() as session:
            source, _ = await store.source(session, "alice", kb, vid, chunk_id)
        if "E07" in source.text:
            raw = {
                "entities": [
                    {
                        "key": "fault",
                        "type": "FaultCode",
                        "name": "E07",
                        "mentions": [{"quote": "E07"}],
                    },
                    {
                        "key": "fan",
                        "type": "Component",
                        "name": "Fan",
                        "mentions": [{"quote": "Fan"}],
                    },
                ],
                "assertions": [
                    {
                        "subject": "fault",
                        "predicate": "INVOLVES_COMPONENT",
                        "object": "fan",
                        "evidence": [{"quote": "E07 involves Fan."}],
                    }
                ],
            }
        else:
            raw = {
                "entities": [
                    {
                        "key": "inspect",
                        "type": "RepairAction",
                        "name": "Inspect Fan",
                        "mentions": [{"quote": "Inspect Fan"}],
                    },
                    {
                        "key": "fan",
                        "type": "Component",
                        "name": "Fan",
                        "mentions": [{"quote": "Fan only if stopped."}],
                    },
                ],
                "assertions": [
                    {
                        "subject": "inspect",
                        "predicate": "TARGETS",
                        "object": "fan",
                        "certainty": "conditional",
                        "conditions": [{"quote": "only if stopped"}],
                        "evidence": [{"quote": "Inspect Fan only if stopped."}],
                    }
                ],
            }
        result = validate_extraction(json.dumps(raw), source)
        lease = await store.claim("alice", unit["unit_id"])
        await store.complete(lease, result, {})
        units.append(await store.detail("alice", unit["unit_id"]))
    async with runtime.metadata.uow() as session:
        version = await session.get(VersionRow, vid)
        manifest = await GraphSnapshots(runtime.metadata).seal(
            session, version, units, profile.model_dump()
        )
        library = await session.get(LibraryRow, kb)
        library.published_index = vid  # Explicit synthetic serving fixture.
    return kb, vid, manifest["graph"]["snapshot_id"], units


async def test_graph_recall_joins_cross_document_path_with_original_condition(
    runtime, graph_case
):
    kb, vid, _, _ = graph_case
    actor = knowledge_actor.set("alice")
    binding = index_scope.set((kb, vid))
    scope = current_scope.set(
        KnowledgeScope(knowledge_model="AX-1", knowledge_version="v1")
    )
    try:
        result = await GraphRecall(runtime.metadata).recall(
            session_owner(kb, "alice"), "E07?", maximum_chunks=5
        )
        assert result["paths"]
        assert any(
            len(path["assertions"]) == 2 and len(path["chunk_ids"]) == 2
            for path in result["paths"]
        )
        assert any(
            a["conditions"][0]["quote"] == "only if stopped"
            for p in result["paths"]
            for a in p["assertions"]
            if a["conditions"]
        )
        assert len(result["chunk_ids"]) == 2
    finally:
        current_scope.reset(scope)
        index_scope.reset(binding)
        knowledge_actor.reset(actor)


async def test_missing_graph_context_falls_back_with_actual_mode(runtime):
    await runtime.ingest("alice", "legacy.txt", b"E07 known data")
    result = await SearchService(runtime).search("alice", "E07", "graph_hybrid")
    assert result.effective_mode == "hybrid"
    assert "GRAPH_CONTEXT_REQUIRED" in result.fallback_reasons


async def test_normal_chat_carries_graph_paths_conditions_and_existing_chunk_citations(
    runtime, client, graph_case, monkeypatch
):
    from retrieval_graph.providers.base import Completion

    kb, _, _, _ = graph_case
    original = runtime.provider.complete
    sent = []

    async def complete(messages, **kwargs):
        if "阶段 verify" in messages[0]["content"]:
            return await original(messages, **kwargs)
        if "证据：" in messages[0]["content"]:
            docs = json.loads(messages[0]["content"].split("证据：", 1)[1])
            sent.append(json.loads(messages[-1]["content"]))
            return Completion(
                json.dumps(
                    {
                        "answer": " ".join(d["text"] for d in docs),
                        "chunk_ids": [d["chunk_id"] for d in docs],
                    }
                ),
                10,
                20,
            )
        return await original(messages, **kwargs)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    response = await client.post(
        f"/api/knowledge-bases/{kb}/chat",
        json={
            "message": "E07如何处理?",
            "retrieval_mode": "graph_hybrid",
            "knowledge_model": "AX-1",
            "knowledge_version": "v1",
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["retrieval"]["effective_modes"] == ["graph_hybrid"]
    assert result["retrieval"]["graph_context_paths"] > 0
    assert result["retrieval"]["graph_paths"]
    assert "only if stopped" in result["answer"]
    assert len(result["citations"]) == 2
    assert any(tool.get("graph_paths") for tool in sent[-1]["tool_results"])
    from sqlalchemy import select

    from retrieval_graph.storage.models import TurnEventRow

    async with runtime.metadata.uow() as session:
        events = list(
            await session.scalars(
                select(TurnEventRow).where(
                    TurnEventRow.turn_id == result["turn_id"],
                    TurnEventRow.event_type == "graph_retrieved",
                )
            )
        )
        assert events and events[0].payload["status"] == "used"
    cid = result["citations"][0]["chunk_id"]
    viewed = await client.get(
        f"/api/knowledge-bases/{kb}/conversations/{result['thread_id']}/turns/{result['turn_id']}/citations/{cid}"
    )
    assert viewed.status_code == 200
    history = await client.get(
        f"/api/knowledge-bases/{kb}/conversations/{result['thread_id']}/turns/{result['turn_id']}"
    )
    assert history.json()["summary"]["retrieval"]["graph_context_paths"] > 0


async def test_graph_failure_uses_baseline_but_revocation_is_not_swallowed(
    runtime, client, graph_case, monkeypatch
):
    from retrieval_graph.errors import AppError

    kb, _, _, _ = graph_case

    async def unavailable(*args, **kwargs):
        raise AppError("GRAPH_SNAPSHOT_INVALID", "Synthetic graph failure", 409)

    monkeypatch.setattr(GraphRecall, "recall", unavailable)
    body = {
        "message": "E07?",
        "retrieval_mode": "graph_hybrid",
        "knowledge_model": "AX-1",
        "knowledge_version": "v1",
    }
    response = await client.post(f"/api/knowledge-bases/{kb}/chat", json=body)
    assert response.status_code == 200
    assert response.json()["retrieval"]["effective_modes"] == ["hybrid"]
    assert "GRAPH_SNAPSHOT_INVALID" in response.json()["retrieval"]["fallback_reasons"]

    async def revoked(*args, **kwargs):
        raise AppError("UNAUTHENTICATED", "Synthetic revoked identity", 401)

    monkeypatch.setattr(GraphRecall, "recall", revoked)
    response = await client.post(f"/api/knowledge-bases/{kb}/chat", json=body)
    assert response.status_code == 401


async def test_generation_change_withholds_graph_answer(
    runtime, client, graph_case, monkeypatch
):
    from sqlalchemy import select

    from retrieval_graph.storage.models import ChunkRow

    kb, vid, _, _ = graph_case
    original = runtime.provider.complete

    async def changed(messages, **kwargs):
        response = await original(messages, **kwargs)
        if (
            "阶段 verify" not in messages[0]["content"]
            and "证据：" in messages[0]["content"]
        ):
            async with runtime.metadata.uow() as session:
                chunk = await session.scalar(
                    select(ChunkRow).where(ChunkRow.user_id == "kb:" + vid)
                )
                chunk.text += " changed"
        return response

    monkeypatch.setattr(runtime.provider, "complete", changed)
    response = await client.post(
        f"/api/knowledge-bases/{kb}/chat",
        json={
            "message": "E07?",
            "retrieval_mode": "graph_hybrid",
            "knowledge_model": "AX-1",
            "knowledge_version": "v1",
        },
    )
    assert response.status_code != 200 or not response.json()["citations"]


async def test_graph_paths_are_dropped_as_whole_items_when_a_source_is_missing(
    runtime, graph_case
):
    from langchain_core.documents import Document

    from retrieval_graph.context.builder import ContextBuilder

    kb, vid, _, _ = graph_case
    actor = knowledge_actor.set("alice")
    binding = index_scope.set((kb, vid))
    scope = current_scope.set(
        KnowledgeScope(knowledge_model="AX-1", knowledge_version="v1")
    )
    try:
        graph = await GraphRecall(runtime.metadata).recall(
            session_owner(kb, "alice"), "E07", maximum_chunks=5
        )
        path = next(p for p in graph["paths"] if len(p["chunk_ids"]) == 2)
        first = path["assertions"][0]["source"]
        doc = Document(
            page_content="E07 short excerpt",
            metadata={"chunk_id": first["chunk_id"], "generation": first["generation"]},
        )
        context = ContextBuilder(8192, 512).build(
            stage="answer",
            system="Source only.",
            question="E07",
            documents=[doc],
            tool_results=[{"name": "search_knowledge", "graph_paths": [path]}],
        )
        assert context.report["graph_paths_included"] == 0
        assert not any(
            t.get("graph_paths")
            for t in json.loads(context.messages[-1]["content"])["tool_results"]
        )
    finally:
        current_scope.reset(scope)
        index_scope.reset(binding)
        knowledge_actor.reset(actor)


async def test_graph_budget_keeps_one_complete_path_before_fill_documents(runtime, graph_case):
    from langchain_core.documents import Document

    from retrieval_graph.context.builder import ContextBuilder

    kb, vid, _, units = graph_case
    actor = knowledge_actor.set("alice")
    binding = index_scope.set((kb, vid))
    scope = current_scope.set(KnowledgeScope(knowledge_model="AX-1", knowledge_version="v1"))
    try:
        graph = await GraphRecall(runtime.metadata).recall(
            session_owner(kb, "alice"), "E07", maximum_chunks=5
        )
    finally:
        current_scope.reset(scope)
        index_scope.reset(binding)
        knowledge_actor.reset(actor)
    path = next(p for p in graph["paths"] if len(p["chunk_ids"]) == 2)
    docs = {unit["source"]["chunk_id"]: Document(
        page_content=unit["source"]["text"], metadata=unit["source"],
    ) for unit in units}
    first, second = [docs[chunk] for chunk in path["chunk_ids"]]
    filler = Document(page_content="x" * 950, metadata={"chunk_id": "filler"})
    result = ContextBuilder(1550, 256).build(
        stage="answer", system="Evidence only", question="E07 如何处理？",
        documents=[first, filler, second],
        tool_results=[{"name": "search_knowledge", "graph_paths": [path]}] * 2,
    )
    assert result.included_graph_paths == [path]
    assert result.included_chunk_ids == path["chunk_ids"]
    assert result.report["input_units"] + result.report["output_reserved"] <= 1550
    projected = [p for tool in json.loads(result.messages[-1]["content"])["tool_results"]
                 for p in tool.get("graph_paths", [])]
    hops = projected[0]["hops"]
    assert [hop["chunk_id"] for hop in hops] == path["chunk_ids"]
    assert [hop["traversal"] for hop in hops] == [hop["traversal"] for hop in path["hops"]]
    assert any(hop["conditions"] == ["only if stopped"] for hop in hops)
    assert all("evidence" not in hop for hop in hops)
    assert all(a["evidence"] for a in result.included_graph_paths[0]["assertions"])


async def test_revalidation_rejects_changed_direction(runtime, graph_case):
    from copy import deepcopy

    from retrieval_graph.errors import AppError

    kb, vid, _, _ = graph_case
    actor = knowledge_actor.set("alice")
    binding = index_scope.set((kb, vid))
    scope = current_scope.set(
        KnowledgeScope(knowledge_model="AX-1", knowledge_version="v1")
    )
    try:
        service = GraphRecall(runtime.metadata)
        graph = await service.recall(
            session_owner(kb, "alice"), "E07", maximum_chunks=5
        )
        altered = deepcopy(graph["paths"])
        altered[0]["hops"][0]["traversal"] = (
            "reverse" if altered[0]["hops"][0]["traversal"] == "forward" else "forward"
        )
        with pytest.raises(AppError):
            await service.revalidate(session_owner(kb, "alice"), altered)
    finally:
        current_scope.reset(scope)
        index_scope.reset(binding)
        knowledge_actor.reset(actor)


@pytest.mark.parametrize("conflict", [False, True])
async def test_adaptive_clarification_is_revalidated_at_final_delivery(
    runtime, client, graph_case, monkeypatch, conflict
):
    from sqlalchemy import select

    from retrieval_graph.providers.base import Completion
    from retrieval_graph.storage.models import ChunkRow

    kb, vid, _, _ = graph_case
    runtime.settings.agent_policy = "adaptive"

    async def adaptive(messages, **kwargs):
        system = messages[0]["content"]
        if "阶段 adaptive_plan" in system:
            return Completion(
                '{"objectives":[{"id":"a","question":"E07?","depends_on":[]}]}'
            )
        if "阶段 adaptive_verify" in system:
            docs = json.loads(system.split("证据：", 1)[1])
            async with runtime.metadata.uow() as session:
                chunk = await session.scalar(
                    select(ChunkRow).where(ChunkRow.user_id == "kb:" + vid)
                )
                chunk.text += " changed"
            return Completion(
                json.dumps(
                    {
                        "objective_id": "a",
                        "satisfied": False,
                        "evidence_refs": [
                            {
                                "chunk_id": d["chunk_id"],
                                "generation": d["generation"],
                                "quote": d["text"],
                            }
                            for d in docs
                        ]
                        if conflict
                        else [],
                        "missing_items": ["scope"],
                        "next_action": None,
                        "clarification": None if conflict else "Fan涉及E07，请确认。",
                        "conflict": conflict,
                    }
                )
            )
        raise AssertionError("Unexpected synthetic model call")

    monkeypatch.setattr(runtime.provider, "complete", adaptive)
    response = await client.post(
        f"/api/knowledge-bases/{kb}/chat",
        json={
            "message": "E07?",
            "retrieval_mode": "graph_hybrid",
            "knowledge_model": "AX-1",
            "knowledge_version": "v1",
        },
    )
    assert response.status_code != 200
