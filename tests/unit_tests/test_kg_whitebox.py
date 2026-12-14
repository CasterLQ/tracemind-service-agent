"""Verify weighted fan-out pruning, alias entity linking, topology cache, and graph+rerank fusion."""

import pytest
from langchain_core.documents import Document

from retrieval_graph.contracts.graph_query import GraphQueryInput
from retrieval_graph.search.entity_linking import entity_aliases, link_entities
from retrieval_graph.search.rerank import RerankResult
from retrieval_graph.storage.graph_reader import (
    GraphReader,
    clear_topology_cache,
    traverse,
)

pytestmark = pytest.mark.anyio


def test_weighted_fanout_pruning_prioritizes_troubleshooting_edges():
    seed_id = "0" * 32
    nodes = {seed_id: {"entity_id": seed_id, "name": "E07", "type": "FaultCode"}}
    facts = []
    # 10 low-priority structural edges with lexicographically tiny assertion IDs
    for i in range(1, 11):
        nid = f"{i:032x}"
        nodes[nid] = {"entity_id": nid, "name": f"Part-{i}", "type": "Component"}
        facts.append(
            {
                "assertion_id": f"000000000000000000000000000000{i:02x}",
                "subject": seed_id,
                "object": nid,
                "predicate": "HAS_COMPONENT",
                "certainty": "possible",
                "conditions": [],
                "polarity": "positive",
            }
        )
    # 2 high-priority troubleshooting edges with lexicographically HUGE assertion IDs
    act_a = "a" * 32
    act_b = "b" * 32
    nodes[act_a] = {"entity_id": act_a, "name": "Cool board", "type": "RepairAction"}
    nodes[act_b] = {"entity_id": act_b, "name": "Reset MMU", "type": "RepairAction"}
    facts.append(
        {
            "assertion_id": "f" * 31 + "1",
            "subject": seed_id,
            "object": act_a,
            "predicate": "RECOMMENDS_ACTION",
            "certainty": "stated",
            "conditions": [],
            "polarity": "positive",
        }
    )
    facts.append(
        {
            "assertion_id": "f" * 31 + "2",
            "subject": seed_id,
            "object": act_b,
            "predicate": "REQUIRES_ACTION",
            "certainty": "stated",
            "conditions": [],
            "polarity": "positive",
        }
    )
    request = GraphQueryInput(
        snapshot_id="1" * 32,
        knowledge_model="MMU",
        knowledge_version="v1",
        entity_id=seed_id,
        max_hops=1,
    )
    result = traverse(nodes, facts, nodes[seed_id], request, max_fanout_per_node=3)
    assert result["truncated"] is True
    assert "fanout_limit" in result["truncation_reasons"]
    assert len(result["assertions"]) == 3
    predicates = [a["predicate"] for a in result["assertions"]]
    assert predicates[0] == "REQUIRES_ACTION"
    assert predicates[1] == "RECOMMENDS_ACTION"


def test_two_stage_entity_linking_bilingual_aliases_and_disambiguation():
    nodes = {
        "1" * 32: {"entity_id": "1" * 32, "name": "loadcell", "type": "Component", "occurrences": []},
        "2" * 32: {"entity_id": "2" * 32, "name": "Hotend fan", "type": "Component", "occurrences": []},
        "3" * 32: {"entity_id": "3" * 32, "name": "04211", "type": "FaultCode", "occurrences": []},
        "4" * 32: {"entity_id": "4" * 32, "name": "Inspect Fan", "type": "RepairAction", "occurrences": []},
        "5" * 32: {"entity_id": "5" * 32, "name": "Inspect Fan", "type": "Component", "occurrences": []},
    }
    assert "称重传感器" in entity_aliases(nodes["1" * 32])

    # Bilingual Chinese query links to English Component via alias stage
    zh_seeds, _ = link_entities("MK4 称重传感器去皮失败如何排查？", nodes)
    assert len(zh_seeds) == 1
    assert zh_seeds[0].node["name"] == "loadcell"
    assert zh_seeds[0].match_kind == "alias"
    assert zh_seeds[0].matched_term == "称重传感器"

    # Boundary safety: 04211 must NOT match 042110
    boundary_seeds, _ = link_entities("故障码 042110 是什么", nodes)
    assert boundary_seeds == []

    # Deterministic type-priority disambiguation (Component > RepairAction)
    dis_seeds, dis_audit = link_entities("Please Inspect Fan now", nodes)
    assert len(dis_seeds) == 1
    assert dis_seeds[0].node["type"] == "Component"
    assert len(dis_audit) == 1
    assert dis_audit[0]["chosen_type"] == "Component"
    assert dis_audit[0]["discarded"][0]["type"] == "RepairAction"


async def test_topology_cache_avoids_redundant_verify_and_detects_chunk_tamper(
    runtime, monkeypatch
):
    from hashlib import sha256
    import json
    from uuid import uuid4
    from sqlalchemy import select

    from retrieval_graph.contracts.knowledge_graph import (
        GraphProfile,
        validate_extraction,
    )
    from retrieval_graph.errors import AppError
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage import graph_reader as gr_module
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.storage.graph_snapshots import GraphSnapshots
    from retrieval_graph.storage.models import ChunkRow
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.storage.versions import VersionRow
    from retrieval_graph.version_service import VersionInput, VersionService

    clear_topology_cache()
    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="cache-test")))[
        "knowledge_base_id"
    ]
    text = "AX-1 E07 involves Fan."
    source = await knowledge.upload("alice", kb, "g.txt", text.encode(), "AX-1", "v1")
    versions = VersionService(knowledge)
    vid = (
        await versions.create(
            "alice",
            kb,
            VersionInput(
                name="v1",
                source_ids=[source["source_id"]],
                samples=[{"question": "E07", "source_id": source["source_id"]}],
            ),
        )
    )["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    pipeline = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    pjob = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
    await pipeline.execute(pjob["job_id"])
    bjob = await jobs.submit(
        "alice", kb, "build", uuid4().hex, version_id=vid, preview_job_id=pjob["job_id"]
    )
    await pipeline.execute(bjob["job_id"])
    store = GraphExtractionStore(runtime.metadata)
    chunk_id = (await store.chunks("alice", kb, vid))[0]
    profile = GraphProfile(
        model=runtime.settings.chat_model,
        endpoint_hash=sha256(runtime.settings.chat_base_url.encode()).hexdigest(),
        scope_confirmed=True,
    )
    unit = await store.prepare("alice", kb, vid, chunk_id, profile)
    async with runtime.metadata.uow() as session:
        auth_src, _ = await store.source(session, "alice", kb, vid, chunk_id)
    extracted = validate_extraction(
        json.dumps(
            {
                "entities": [
                    {"key": "e", "type": "FaultCode", "name": "E07", "mentions": [{"quote": "E07"}]},
                    {"key": "f", "type": "Component", "name": "Fan", "mentions": [{"quote": "Fan"}]},
                ],
                "assertions": [
                    {
                        "subject": "e",
                        "predicate": "INVOLVES_COMPONENT",
                        "object": "f",
                        "evidence": [{"quote": "E07 involves Fan."}],
                    }
                ],
            }
        ),
        auth_src,
    )
    unit |= {"status": "completed", "result": extracted}
    async with runtime.metadata.uow() as session:
        vrow = await session.get(VersionRow, vid)
        manifest = await GraphSnapshots(runtime.metadata).seal(
            session, vrow, [unit], profile.model_dump()
        )
    sid = manifest["graph"]["snapshot_id"]

    calls = 0
    orig_verify = gr_module.verify_graph

    async def counting_verify(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await orig_verify(*args, **kwargs)

    monkeypatch.setattr(gr_module, "verify_graph", counting_verify)
    reader = GraphReader(runtime.metadata)
    req = GraphQueryInput(
        snapshot_id=sid, knowledge_model="AX-1", knowledge_version="v1", entity_name="E07"
    )
    await reader.query("alice", kb, vid, req)
    assert calls == 1
    await reader.query("alice", kb, vid, req)
    assert calls == 1  # Served from verified topology cache!

    # Tampering with chunk text in SQL must immediately raise AppError and never serve stale cache
    async with runtime.metadata.uow() as session:
        chunk = await session.scalar(select(ChunkRow).where(ChunkRow.user_id == "kb:" + vid))
        chunk.text += " tampered"
    with pytest.raises(AppError) as tampered:
        await reader.query("alice", kb, vid, req)
    assert tampered.value.code in {"CHECK_CHANGED", "MANIFEST_INVALID", "GRAPH_SNAPSHOT_INVALID", "GRAPH_SOURCE_CHANGED"}


async def test_graph_hybrid_uses_cross_encoder_and_degrades_to_hybrid_rerank(runtime):
    from retrieval_graph.search.hybrid import SearchService

    await runtime.ingest("alice", "a.txt", b"E07 thermal sensor warning")
    await runtime.ingest("alice", "b.txt", b"E07 filter inspection procedure")

    rerank_calls = 0

    class StubCrossEncoder:
        async def rerank(self, query: str, docs: list[Document]) -> RerankResult:
            nonlocal rerank_calls
            rerank_calls += 1
            ordered = sorted(docs, key=lambda d: (0 if "filter" in d.page_content else 1))
            return RerankResult(
                ordered,
                None,
                scores={d.metadata["chunk_id"]: 0.9 for d in ordered},
                provider="cross_encoder",
            )

    runtime.settings.rerank_provider = "cross_encoder"
    runtime.settings.rerank_enabled = True
    runtime.settings.graph_rerank_enabled = True
    runtime._reranker = StubCrossEncoder()

    # Without KB session context, graph_hybrid falls back gracefully to hybrid_rerank!
    res = await SearchService(runtime).search("alice", "E07 filter", "graph_hybrid")
    assert rerank_calls == 1
    assert res.effective_mode == "hybrid_rerank"
    assert res.rerank_provider == "cross_encoder"
    assert "GRAPH_CONTEXT_REQUIRED" in res.fallback_reasons
    assert "filter" in res.documents[0].page_content
