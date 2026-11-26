"""Pin source-grounded bounded graph traversal and its read-only API."""

import json
from uuid import uuid4

import pytest

from retrieval_graph.contracts.graph_query import GraphEvidenceInput, GraphQueryInput
from retrieval_graph.storage.graph_reader import GraphReader

pytestmark = pytest.mark.anyio


def test_query_contract_rejects_unbounded_and_ambiguous_inputs():
    common = dict(
        snapshot_id="a" * 32,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="E07",
    )
    assert GraphQueryInput(**common).max_hops == 2
    for extra in (
        {"max_hops": 3},
        {"max_nodes": 101},
        {"max_assertions": 201},
        {"max_paths": 201},
        {"predicates": ["DELETE"]},
        {"predicates": []},
        {"max_hops": True},
        {"entity_id": "b" * 32},
        {"sql": "SELECT *"},
    ):
        with pytest.raises(ValueError):
            GraphQueryInput(**(common | extra))
    with pytest.raises(ValueError):
        GraphQueryInput(
            snapshot_id="a" * 32,
            knowledge_model=" ",
            knowledge_version="v1",
            entity_name="E07",
        )


@pytest.fixture
async def graph_fixture(runtime):
    """Seed structurally valid fixture facts under normal version/source construction."""
    from hashlib import sha256

    from retrieval_graph.contracts.knowledge_graph import (
        GraphProfile,
        validate_extraction,
    )
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.storage.graph_snapshots import GraphSnapshots
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.storage.versions import VersionRow
    from retrieval_graph.version_service import VersionInput, VersionService

    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="KG04 synthetic")))[
        "knowledge_base_id"
    ]
    text = "AX-1 E07 involves Fan. Inspect Fan if stopped. E07 recommends Inspect Fan if stopped. E07 does not recommend Inspect Fan if stopped."
    source = await knowledge.upload(
        "alice", kb, "graph.txt", text.encode(), "AX-1", "v1"
    )
    versions = VersionService(knowledge)
    vid = (
        await versions.create(
            "alice",
            kb,
            VersionInput(
                name="graph",
                source_ids=[source["source_id"]],
                samples=[{"question": "E07", "source_id": source["source_id"]}],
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
    profile = GraphProfile(
        model=runtime.settings.chat_model,
        endpoint_hash=sha256(runtime.settings.chat_base_url.encode()).hexdigest(),
        scope_confirmed=True,
    )
    store = GraphExtractionStore(runtime.metadata)
    chunk = (await store.chunks("alice", kb, vid))[0]
    unit = await store.prepare("alice", kb, vid, chunk, profile)
    async with runtime.metadata.uow() as session:
        authoritative, _ = await store.source(session, "alice", kb, vid, chunk)

    def span(quote):
        start = text.index(quote)
        return {"start": start, "end": start + len(quote), "quote": quote}

    raw = {
        "entities": [
            {
                "key": "fault",
                "type": "FaultCode",
                "name": "E07",
                "mentions": [span("AX-1 E07 involves Fan.")],
            },
            {
                "key": "fan",
                "type": "Component",
                "name": "Fan",
                "mentions": [span("AX-1 E07 involves Fan.")],
            },
            {
                "key": "inspect",
                "type": "RepairAction",
                "name": "Inspect Fan",
                "mentions": [span("Inspect Fan if stopped.")],
            },
            {
                "key": "inspect_part",
                "type": "Component",
                "name": "Inspect Fan",
                "mentions": [span("Inspect Fan if stopped.")],
            },
        ],
        "assertions": [
            {
                "subject": "fault",
                "predicate": "INVOLVES_COMPONENT",
                "object": "fan",
                "evidence": [span("AX-1 E07 involves Fan.")],
            },
            {
                "subject": "inspect",
                "predicate": "TARGETS",
                "object": "fan",
                "certainty": "conditional",
                "conditions": [span("if stopped")],
                "evidence": [span("Inspect Fan if stopped.")],
            },
            {
                "subject": "fault",
                "predicate": "RECOMMENDS_ACTION",
                "object": "inspect",
                "certainty": "conditional",
                "conditions": [span("if stopped")],
                "evidence": [span("E07 recommends Inspect Fan if stopped.")],
            },
            {
                "subject": "fault",
                "predicate": "RECOMMENDS_ACTION",
                "object": "inspect",
                "polarity": "negative",
                "certainty": "conditional",
                "conditions": [span("if stopped")],
                "evidence": [span("E07 does not recommend Inspect Fan if stopped.")],
            },
        ],
    }
    result = validate_extraction(json.dumps(raw), authoritative)
    unit |= {"status": "completed", "result": result}
    async with runtime.metadata.uow() as session:
        row = await session.get(VersionRow, vid)
        manifest = await GraphSnapshots(runtime.metadata).seal(
            session, row, [unit], profile.model_dump()
        )
    return kb, vid, manifest["graph"]["snapshot_id"], result


async def test_two_hop_paths_preserve_actual_direction_conditions_and_conflicts(
    runtime, graph_fixture
):
    kb, vid, sid, _ = graph_fixture
    reader = GraphReader(runtime.metadata)
    result = await reader.query(
        "alice",
        kb,
        vid,
        GraphQueryInput(
            snapshot_id=sid,
            knowledge_model="AX-1",
            knowledge_version="v1",
            entity_name="E07",
        ),
    )
    assert len(result["nodes"]) == 3
    assert len(result["assertions"]) == 4
    assert any(len(path["hops"]) == 2 for path in result["paths"])
    assert any(
        hop["traversal"] == "reverse"
        for path in result["paths"]
        for hop in path["hops"]
    )
    assert len(result["conflicts"]) == 1
    assert result["conflicts"][0]["resolution"] == "unresolved"
    assert result["truncated"] is False
    assert {a["polarity"] for a in result["assertions"]} == {"positive", "negative"}
    assertion = next(a for a in result["assertions"] if a["predicate"] == "TARGETS")
    assert assertion["conditions"][0]["quote"] == "if stopped"


async def test_scope_and_snapshot_are_fixed_before_traversal(runtime, graph_fixture):
    from retrieval_graph.errors import AppError

    kb, vid, sid, result = graph_fixture
    common = dict(
        snapshot_id=sid,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="E07",
    )
    reader = GraphReader(runtime.metadata)
    for actor, body in (
        ("bob", common),
        ("alice", common | {"knowledge_model": "BX-1"}),
        ("alice", common | {"knowledge_version": "v2"}),
        ("alice", common | {"snapshot_id": "f" * 32}),
    ):
        with pytest.raises(AppError):
            await reader.query(actor, kb, vid, GraphQueryInput(**body))


async def test_evidence_returns_verified_original_and_entity_mentions(
    runtime, graph_fixture
):
    from retrieval_graph.errors import AppError

    kb, vid, sid, result = graph_fixture
    reader = GraphReader(runtime.metadata)
    common = dict(snapshot_id=sid, knowledge_model="AX-1", knowledge_version="v1")
    assertion = result["assertions"][0]
    evidence = await reader.evidence(
        "alice",
        kb,
        vid,
        GraphEvidenceInput(**common, assertion_id=assertion["assertion_id"]),
    )
    assert evidence["source"]["version_id"] == vid
    for span in evidence["spans"]:
        assert evidence["source"]["text"][span["start"] : span["end"]] == span["quote"]
    entity = result["entities"][0]
    viewed = await reader.evidence(
        "alice", kb, vid, GraphEvidenceInput(**common, entity_id=entity["entity_id"])
    )
    assert viewed["spans"] == entity["mentions"]
    with pytest.raises(AppError):
        await reader.evidence(
            "bob",
            kb,
            vid,
            GraphEvidenceInput(**common, assertion_id=assertion["assertion_id"]),
        )
    with pytest.raises(AppError):
        await reader.evidence(
            "alice",
            kb,
            vid,
            GraphEvidenceInput(
                **common, assertion_id=assertion["assertion_id"], chunk_id="f" * 32
            ),
        )


async def test_depth_direction_predicate_and_truncation_limits(runtime, graph_fixture):
    kb, vid, sid, _ = graph_fixture
    common = dict(
        snapshot_id=sid,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="E07",
    )
    reader = GraphReader(runtime.metadata)
    one = await reader.query(
        "alice",
        kb,
        vid,
        GraphQueryInput(
            **common, max_hops=1, direction="out", predicates=["INVOLVES_COMPONENT"]
        ),
    )
    assert len(one["nodes"]) == 2 and len(one["assertions"]) == 1
    assert all(len(path["hops"]) == 1 for path in one["paths"])
    incoming = await reader.query(
        "alice", kb, vid, GraphQueryInput(**common, direction="in")
    )
    assert incoming["assertions"] == []
    for extra, expected in (
        ({"max_nodes": 1}, "node_limit"),
        ({"max_assertions": 1}, "assertion_limit"),
        ({"max_paths": 1}, "path_limit"),
    ):
        result = await reader.query(
            "alice", kb, vid, GraphQueryInput(**common, **extra)
        )
        assert result["truncated"]
        assert expected in result["truncation_reasons"]
        assert len(result["nodes"]) <= extra.get("max_nodes", 100)
        assert len(result["assertions"]) <= extra.get("max_assertions", 200)
        assert len(result["paths"]) <= extra.get("max_paths", 200)


async def test_query_api_belongs_to_query_role_and_rejects_arbitrary_source(
    runtime, client, graph_fixture
):
    from retrieval_graph.api.app import create_app

    kb, vid, sid, _ = graph_fixture
    template = "/api/knowledge-bases/{kb}/versions/{version}/graph/query"
    assert template in create_app(runtime=runtime, role="query").openapi()["paths"]
    assert (
        template not in create_app(runtime=runtime, role="knowledge").openapi()["paths"]
    )
    prefix = f"/api/knowledge-bases/{kb}/versions/{vid}/graph"
    body = dict(
        snapshot_id=sid,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="E07",
    )
    response = await client.post(prefix + "/query", json=body)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert (
        await client.post(prefix + "/query", json=body | {"max_hops": 3})
    ).status_code == 422
    assertion = response.json()["assertions"][0]
    source_body = {
        k: body[k] for k in ("snapshot_id", "knowledge_model", "knowledge_version")
    } | {"assertion_id": assertion["assertion_id"]}
    viewed = await client.post(prefix + "/evidence", json=source_body)
    assert viewed.status_code == 200
    assert (
        await client.post(
            prefix + "/evidence", json=source_body | {"document_id": "a" * 32}
        )
    ).status_code == 422


def test_capacity_and_cycles_have_deterministic_bounded_paths():
    from retrieval_graph.storage.graph_reader import traverse

    nodes = {
        f"{i:032x}": {"entity_id": f"{i:032x}", "name": str(i)} for i in range(1000)
    }
    seed = nodes[f"{0:032x}"]
    facts = [
        {
            "assertion_id": f"{i:032x}",
            "subject": seed["entity_id"],
            "object": f"{i:032x}",
            "predicate": "INVOLVES_COMPONENT",
            "conditions": [],
            "polarity": "positive",
        }
        for i in range(1, 1000)
    ]
    request = GraphQueryInput(
        snapshot_id="a" * 32,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_id=seed["entity_id"],
    )
    result = traverse(nodes, facts, seed, request)
    assert len(result["nodes"]) == 100 and result["truncated"]
    assert len(result["assertions"]) <= 200 and len(result["paths"]) <= 200
    assert result == traverse(nodes, list(reversed(facts)), seed, request)
    cycle = facts[:1] + [
        facts[0]
        | {
            "assertion_id": "e" * 32,
            "subject": facts[0]["object"],
            "object": seed["entity_id"],
        }
    ]
    cyclic = traverse(nodes, cycle, seed, request)
    assert all(
        len(path["nodes"]) == len(set(path["nodes"])) for path in cyclic["paths"]
    )


async def test_reader_rechecks_revocation_and_changed_original(runtime, graph_fixture):
    from sqlalchemy import select

    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.knowledge import MemberRow
    from retrieval_graph.storage.models import ChunkRow

    kb, vid, sid, _ = graph_fixture
    body = GraphQueryInput(
        snapshot_id=sid,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="E07",
    )
    reader = GraphReader(runtime.metadata)
    await reader.query("alice", kb, vid, body)
    async with runtime.metadata.uow() as session:
        chunk = await session.scalar(
            select(ChunkRow).where(ChunkRow.user_id == "kb:" + vid)
        )
        chunk.text += " changed"
    with pytest.raises(AppError):
        await reader.query("alice", kb, vid, body)
    async with runtime.metadata.uow() as session:
        member = await session.scalar(
            select(MemberRow).where(
                MemberRow.knowledge_base_id == kb, MemberRow.user_id == "alice"
            )
        )
        await session.delete(member)
    with pytest.raises(AppError) as revoked:
        await reader.query("alice", kb, vid, body)
    assert revoked.value.code == "NOT_FOUND"


async def test_pinned_old_snapshot_survives_new_version_publication(
    runtime, graph_fixture
):
    from retrieval_graph.storage.knowledge import LibraryRow
    from retrieval_graph.storage.versions import VersionRow

    kb, vid, sid, _ = graph_fixture
    async with runtime.metadata.uow() as session:
        later = VersionRow(
            version_id=uuid4().hex,
            knowledge_base_id=kb,
            name="later fixture",
            sources=[],
            samples=[],
            check={},
            review_note="",
        )
        session.add(later)
        await session.flush()
        library = await session.get(LibraryRow, kb)
        library.published_index = later.version_id
    reader = GraphReader(runtime.metadata)
    result = await reader.query(
        "alice",
        kb,
        vid,
        GraphQueryInput(
            snapshot_id=sid,
            knowledge_model="AX-1",
            knowledge_version="v1",
            entity_name="E07",
        ),
    )
    assert result["version_id"] == vid and result["snapshot_id"] == sid


async def test_readers_can_view_scoped_evidence_and_names_require_disambiguation(
    runtime, graph_fixture
):
    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.knowledge import MemberRow

    kb, vid, sid, facts = graph_fixture
    async with runtime.metadata.uow() as session:
        session.add(MemberRow(knowledge_base_id=kb, user_id="bob", role="reader"))
    reader = GraphReader(runtime.metadata)
    body = dict(
        snapshot_id=sid,
        knowledge_model="AX-1",
        knowledge_version="v1",
        entity_name="Inspect Fan",
    )
    with pytest.raises(AppError) as ambiguous:
        await reader.query("bob", kb, vid, GraphQueryInput(**body))
    assert ambiguous.value.code == "GRAPH_ENTITY_AMBIGUOUS"
    result = await reader.query(
        "bob", kb, vid, GraphQueryInput(**body, entity_type="RepairAction")
    )
    assert result["seed_id"] == next(
        e["entity_id"] for e in facts["entities"] if e["type"] == "RepairAction"
    )
    evidence = await reader.evidence(
        "bob",
        kb,
        vid,
        GraphEvidenceInput(
            snapshot_id=sid,
            knowledge_model="AX-1",
            knowledge_version="v1",
            assertion_id=facts["assertions"][0]["assertion_id"],
        ),
    )
    assert evidence["source"]["version_id"] == vid


async def test_oversized_snapshot_rejected_before_loading_all_facts(
    runtime, graph_fixture
):
    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.manifests import digest
    from retrieval_graph.storage.versions import VersionRow

    kb, vid, sid, _ = graph_fixture
    async with runtime.metadata.uow() as session:
        version = await session.get(VersionRow, vid)
        version.manifest = version.manifest | {
            "graph": version.manifest["graph"] | {"entity_count": 8193}
        }
        version.manifest_hash = digest(version.manifest)
    with pytest.raises(AppError) as capacity:
        await GraphReader(runtime.metadata).query(
            "alice",
            kb,
            vid,
            GraphQueryInput(
                snapshot_id=sid,
                knowledge_model="AX-1",
                knowledge_version="v1",
                entity_name="E07",
            ),
        )
    assert capacity.value.code == "GRAPH_CAPACITY_LIMIT"
