"""Guard source-bound graph extraction against unsafe model output and stale work."""

import json

import pytest


def test_prompt_v3_preserves_v2_and_versions_new_source_guidance():
    import hashlib

    from retrieval_graph.contracts.knowledge_graph import GraphProfile, fingerprint
    from retrieval_graph.offline.graph_extraction import extraction_messages

    old = GraphProfile(
        model="fixture", endpoint_hash="a" * 64, prompt_version="manual-extract-v2"
    )
    current = GraphProfile(model="fixture", endpoint_hash="a" * 64)
    assert current.prompt_version == "manual-extract-v3"
    legacy_messages = extraction_messages(source_fixture(), old)
    assert hashlib.sha256(legacy_messages[0]["content"].encode()).hexdigest() == (
        "aa8ad9cda8807aaabda5eab5c72b1045201e414d8d58e7853be862ac8f11821b"
    )
    messages = extraction_messages(source_fixture(), current)
    assert "knowledge_model标签本身不能充当原文证据" in messages[0]["content"]
    assert "每个name必须逐字出现在对应mentions.quote中" in messages[0]["content"]
    assert "code、title或id" in messages[0]["content"]
    assert fingerprint(old.model_dump()) != fingerprint(current.model_dump())
    assert messages[1] == legacy_messages[1]


def source_fixture(model="AX-1"):
    from retrieval_graph.contracts.knowledge_graph import GraphSource

    return GraphSource(
        knowledge_base_id="a" * 32,
        version_id="b" * 32,
        manifest_hash="c" * 64,
        source_id="d" * 32,
        source_sha256="e" * 64,
        document_id="f" * 32,
        generation="1" * 32,
        chunk_id="2" * 32,
        chunk_hash="3" * 64,
        filename="manual.txt",
        page_number=None,
        knowledge_model=model,
        knowledge_version="v1",
        text=f"设备型号 {model}。核心组件滤网 F-01。故障 E07 表示风量不足。出现 E07 时，先停机，再检查滤网。",
    )


def span(text, quote):
    start = text.index(quote)
    return {"start": start, "end": start + len(quote), "quote": quote}


def extraction_fixture(source):
    return {
        "entities": [
            {
                "key": "model",
                "type": "EquipmentModel",
                "name": source.knowledge_model,
                "mentions": [span(source.text, source.knowledge_model)],
            },
            {
                "key": "part",
                "type": "Component",
                "name": "滤网",
                "mentions": [span(source.text, "滤网")],
            },
            {
                "key": "code",
                "type": "FaultCode",
                "name": "E07",
                "mentions": [span(source.text, "E07")],
            },
            {
                "key": "action",
                "type": "RepairAction",
                "name": "检查滤网",
                "mentions": [span(source.text, "检查滤网")],
            },
        ],
        "assertions": [
            {
                "subject": "code",
                "predicate": "RECOMMENDS_ACTION",
                "object": "action",
                "certainty": "conditional",
                "polarity": "positive",
                "conditions": [span(source.text, "先停机")],
                "evidence": [span(source.text, "出现 E07 时，先停机，再检查滤网。")],
            }
        ],
    }


def test_source_bound_extraction_preserves_conditions_and_program_identity():
    from retrieval_graph.contracts.knowledge_graph import validate_extraction

    source = source_fixture()
    result = validate_extraction(json.dumps(extraction_fixture(source)), source)
    assertion = result["assertions"][0]
    assert assertion["certainty"] == "conditional"
    assert assertion["conditions"][0]["quote"] == "先停机"
    assert assertion["source"]["chunk_hash"] == source.chunk_hash
    assert assertion["source"]["manifest_hash"] == source.manifest_hash
    assert result["human_review"] is None
    other = source_fixture("AX-2")
    second = validate_extraction(json.dumps(extraction_fixture(other)), other)
    assert result["entities"][2]["entity_id"] != second["entities"][2]["entity_id"]


@pytest.mark.parametrize(
    "mutation", ["quote", "offset", "endpoint", "direction", "duplicate", "identity"]
)
def test_rejects_unverifiable_or_invalid_model_candidates(mutation):
    from retrieval_graph.contracts.knowledge_graph import validate_extraction
    from retrieval_graph.errors import AppError

    source = source_fixture()
    value = extraction_fixture(source)
    if mutation == "quote":
        value["entities"][0]["mentions"][0]["quote"] = "invented"
    if mutation == "offset":
        value["assertions"][0]["conditions"][0]["start"] += 1
    if mutation == "endpoint":
        value["assertions"][0]["object"] = "missing"
    if mutation == "direction":
        value["assertions"][0]["subject"] = "part"
    if mutation == "duplicate":
        value["entities"][1]["key"] = "model"
    if mutation == "identity":
        value["knowledge_base_id"] = "attacker"
    with pytest.raises(AppError) as error:
        validate_extraction(json.dumps(value), source)
    assert error.value.code == "GRAPH_OUTPUT_INVALID"


def test_graph_schema_rejects_unverified_equipment_scope():
    from retrieval_graph.contracts.knowledge_graph import validate_extraction
    from retrieval_graph.errors import AppError

    source = source_fixture()
    value = extraction_fixture(source)
    value["entities"][0] = {
        "key": "model",
        "type": "EquipmentModel",
        "name": "滤网",
        "mentions": [span(source.text, "滤网")],
    }
    with pytest.raises(AppError):
        validate_extraction(json.dumps(value), source)


def test_unique_quotation_offsets_are_resolved_by_program():
    from retrieval_graph.contracts.knowledge_graph import validate_extraction

    source = source_fixture()
    value = {
        "entities": [
            {
                "key": "part",
                "type": "Component",
                "name": "滤网",
                "mentions": [{"quote": "核心组件滤网 F-01。"}],
            }
        ],
        "assertions": [],
    }
    result = validate_extraction(json.dumps(value), source)
    mention = result["entities"][0]["mentions"][0]
    assert source.text[mention["start"] : mention["end"]] == mention["quote"]


def test_ambiguous_quotation_requires_explicit_offsets():
    from retrieval_graph.contracts.knowledge_graph import validate_extraction
    from retrieval_graph.errors import AppError

    source = source_fixture()
    value = {
        "entities": [
            {
                "key": "part",
                "type": "Component",
                "name": "滤网",
                "mentions": [{"quote": "滤网"}],
            }
        ],
        "assertions": [],
    }
    with pytest.raises(AppError):
        validate_extraction(json.dumps(value), source)


def test_source_span_rejects_python_slice_clamping():
    from retrieval_graph.contracts.knowledge_graph import validate_extraction
    from retrieval_graph.errors import AppError

    source = source_fixture()
    value = {
        "entities": [
            {
                "key": "code",
                "type": "FaultCode",
                "name": "E07",
                "mentions": [{"quote": source.text, "start": 0, "end": 999999}],
            }
        ],
        "assertions": [],
    }
    with pytest.raises(AppError):
        validate_extraction(json.dumps(value), source)


def test_repeated_fact_merges_distinct_source_evidence():
    import copy
    from retrieval_graph.contracts.knowledge_graph import validate_extraction

    source = source_fixture()
    value = extraction_fixture(source)
    other = copy.deepcopy(value["assertions"][0])
    other["evidence"] = [span(source.text, "先停机，再检查滤网。")]
    value["assertions"].append(other)
    result = validate_extraction(json.dumps(value), source)
    assert len(result["assertions"]) == 1
    assert len(result["assertions"][0]["evidence"]) == 2


def test_manual_inventory_distinguishes_empty_and_unconfirmed_corpus(tmp_path):
    from scripts.knowledge_graph_corpus import inventory

    assert inventory(tmp_path)["status"] == "awaiting_manuals"
    (tmp_path / "manual.txt").write_text("AX-1 v1 原文", encoding="utf-8")
    result = inventory(tmp_path)
    assert result["files"][0]["status"] == "pending_metadata"
    metadata = {
        "knowledge_model": "AX-1",
        "knowledge_version": "v1",
        "source": "synthetic fixture",
        "permission_note": "synthetic test",
        "permission_confirmed": True,
        "scope_confirmed": False,
    }
    (tmp_path / "manual.txt.metadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    assert inventory(tmp_path)["operator_confirmed_files"] == 0
    metadata["scope_confirmed"] = True
    (tmp_path / "manual.txt.metadata.json").write_text(
        json.dumps(metadata), encoding="utf-8"
    )
    result = inventory(tmp_path)
    assert result["operator_confirmed_files"] == 1
    assert result["semantic_quality"] is None


@pytest.fixture
async def graph_candidate(client, runtime, tmp_path):
    import hashlib
    from eval.r5_baseline import build_candidate

    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    source = source_fixture("redis")
    content = source.text.encode()
    candidate = await build_candidate(
        client,
        runtime,
        "alice",
        [
            {
                "filename": "kg-fixture.txt",
                "version": "v1",
                "content": content,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
        [{"question": "E07?", "kind": "answer", "knowledge_version": "v1"}],
        tmp_path,
    )
    # The existing baseline helper fixes model tag to redis, so choose that declared scope.
    return candidate


@pytest.mark.anyio
async def test_durable_graph_unit_reuse_stale_fence_and_revocation(
    runtime, graph_candidate
):
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.knowledge_service import KnowledgeService
    from retrieval_graph.errors import AppError

    store = GraphExtractionStore(runtime.metadata)
    candidate = graph_candidate
    chunk = candidate["manifest"]["documents"][0]["chunks"][0]["chunk_id"]
    profile = GraphProfile(
        scope_confirmed=True, model="fixture", endpoint_hash="a" * 64
    )
    unit = await store.prepare(
        "alice", candidate["kb"], candidate["version_id"], chunk, profile
    )
    lease = await store.claim("alice", unit["unit_id"])
    assert await store.claim("alice", unit["unit_id"]) is None
    await store.reserve(lease, 3)
    result = {"entities": [], "assertions": [], "human_review": None}
    await store.complete(lease, result, {"tokens_in": 3, "tokens_out": 2})
    reused = await store.prepare(
        "alice", candidate["kb"], candidate["version_id"], chunk, profile
    )
    assert reused["unit_id"] == unit["unit_id"] and reused["status"] == "completed"
    assert reused["http_calls"] == 1
    with pytest.raises(AppError):
        await store.complete(lease, result, {})
    await KnowledgeService(runtime).member("alice", candidate["kb"], "bob", "reader")
    assert (await store.detail("bob", unit["unit_id"]))["result"] == result
    await KnowledgeService(runtime).member("alice", candidate["kb"], "bob", None)
    with pytest.raises(AppError) as error:
        await store.detail("bob", unit["unit_id"])
    assert error.value.status == 404


@pytest.mark.anyio
@pytest.mark.parametrize("prompt_version", ["manual-extract-v2", "manual-extract-v3", "manual-extract-v6", "manual-extract-v7", "manual-extract-v8", "manual-extract-v9"])
async def test_extraction_service_charges_http_and_keeps_actual_usage(
    runtime, graph_candidate, prompt_version
):
    import hashlib
    import httpx
    from retrieval_graph.contracts.knowledge_graph import GraphProfile, GraphSource
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.offline.graph_extraction import (
        GraphExtractor,
        ExtractionBudget,
    )
    from retrieval_graph.providers.compatible import CompatibleProvider

    profile = GraphProfile(
        scope_confirmed=True,
        prompt_version=prompt_version,
        model=runtime.settings.chat_model,
        endpoint_hash=hashlib.sha256(
            runtime.settings.chat_base_url.encode()
        ).hexdigest(),
    )
    store = GraphExtractionStore(runtime.metadata)
    c = graph_candidate
    chunk = c["manifest"]["documents"][0]["chunks"][0]["chunk_id"]
    unit = await store.prepare("alice", c["kb"], c["version_id"], chunk, profile)
    value = extraction_fixture(GraphSource.model_validate(unit["source"]))
    received = []

    def respond(request):
        received.append(True)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(value)}}
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                "model": "synthetic",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(runtime.settings, client=client)
        budget = ExtractionBudget(maximum_http=1, seconds=60)
        service = GraphExtractor(store, provider, runtime.settings, budget)
        result = await service.run("alice", unit["unit_id"])
        assert result["status"] == "completed" and result["http_calls"] == 1
        assert result["usage"][0]["tokens_in"] == 20
        assert result["result"]["human_review"] is None
        reused = await service.run("alice", unit["unit_id"])
        assert reused["result"]["content_hash"] == result["result"]["content_hash"]
        assert budget.calls == len(received) == 1


@pytest.mark.anyio
async def test_source_change_is_rejected_before_model_contact(runtime, graph_candidate):
    from sqlalchemy import select
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.storage.models import ChunkRow
    from retrieval_graph.errors import AppError

    c = graph_candidate
    chunk = c["manifest"]["documents"][0]["chunks"][0]["chunk_id"]
    store = GraphExtractionStore(runtime.metadata)
    unit = await store.prepare(
        "alice",
        c["kb"],
        c["version_id"],
        chunk,
        GraphProfile(scope_confirmed=True, model="fixture", endpoint_hash="a" * 64),
    )
    async with runtime.metadata.uow() as session:
        row = await session.scalar(select(ChunkRow).where(ChunkRow.chunk_id == chunk))
        row.text += " changed"
    with pytest.raises(AppError) as error:
        await store.claim("alice", unit["unit_id"])
    assert error.value.code == "GRAPH_SOURCE_CHANGED"


@pytest.mark.anyio
async def test_expired_lease_cannot_charge_or_overwrite_new_attempt(
    runtime, graph_candidate
):
    from datetime import timedelta
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.storage.graph_models import GraphExtractionRow
    from retrieval_graph.storage.models import utcnow
    from retrieval_graph.errors import AppError

    c = graph_candidate
    store = GraphExtractionStore(runtime.metadata)
    unit = await store.prepare(
        "alice",
        c["kb"],
        c["version_id"],
        c["manifest"]["documents"][0]["chunks"][0]["chunk_id"],
        GraphProfile(scope_confirmed=True, model="fixture", endpoint_hash="a" * 64),
    )
    old = await store.claim("alice", unit["unit_id"])
    async with runtime.metadata.uow() as session:
        row = await session.get(GraphExtractionRow, unit["unit_id"])
        row.lease_until = utcnow() - timedelta(seconds=1)
    current = await store.claim("alice", unit["unit_id"])
    assert current.fence != old.fence
    with pytest.raises(AppError):
        await store.reserve(old, 3)
    await store.fail(old, "old_failure", {})
    await store.complete(current, {"human_review": None}, {})
    row = await store.detail("alice", unit["unit_id"])
    assert (
        row["status"] == "completed"
        and row["attempts"] == 2
        and row["last_error"] is None
    )


@pytest.mark.anyio
async def test_http_limit_blocks_retry_before_transport(runtime, graph_candidate):
    import hashlib
    import httpx
    from retrieval_graph.contracts.knowledge_graph import GraphProfile
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.offline.graph_extraction import (
        GraphExtractor,
        ExtractionBudget,
    )
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.errors import AppError

    c = graph_candidate
    store = GraphExtractionStore(runtime.metadata)
    profile = GraphProfile(
        scope_confirmed=True,
        model=runtime.settings.chat_model,
        endpoint_hash=hashlib.sha256(
            runtime.settings.chat_base_url.encode()
        ).hexdigest(),
    )
    unit = await store.prepare(
        "alice",
        c["kb"],
        c["version_id"],
        c["manifest"]["documents"][0]["chunks"][0]["chunk_id"],
        profile,
    )
    received = []

    def reply(request):
        received.append(True)
        return httpx.Response(503, json={"error": "fixture"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        provider = CompatibleProvider(runtime.settings, client=client)
        service = GraphExtractor(
            store,
            provider,
            runtime.settings,
            ExtractionBudget(maximum_http=1, seconds=60),
        )
        with pytest.raises(AppError) as error:
            await service.run("alice", unit["unit_id"])
    assert error.value.code == "GRAPH_HTTP_LIMIT" and len(received) == 1
    row = await store.detail("alice", unit["unit_id"])
    assert (
        row["status"] == "failed" and row["http_calls"] == 1 and row["result"] is None
    )


@pytest.mark.anyio
async def test_revocation_during_model_call_prevents_candidate_commit(
    runtime, graph_candidate
):
    import hashlib
    import httpx
    from retrieval_graph.contracts.knowledge_graph import GraphProfile, GraphSource
    from retrieval_graph.knowledge_service import KnowledgeService
    from retrieval_graph.offline.graph_extraction import (
        GraphExtractor,
        ExtractionBudget,
    )
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.errors import AppError

    candidate = graph_candidate
    knowledge = KnowledgeService(runtime)
    await knowledge.member("alice", candidate["kb"], "bob", "editor")
    store = GraphExtractionStore(runtime.metadata)
    profile = GraphProfile(
        scope_confirmed=True,
        model=runtime.settings.chat_model,
        endpoint_hash=hashlib.sha256(
            runtime.settings.chat_base_url.encode()
        ).hexdigest(),
    )
    unit = await store.prepare(
        "bob",
        candidate["kb"],
        candidate["version_id"],
        candidate["manifest"]["documents"][0]["chunks"][0]["chunk_id"],
        profile,
    )
    value = extraction_fixture(GraphSource.model_validate(unit["source"]))

    async def reply(request):
        await knowledge.member("alice", candidate["kb"], "bob", None)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": json.dumps(value)}}
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        service = GraphExtractor(
            store,
            CompatibleProvider(runtime.settings, client=client),
            runtime.settings,
            ExtractionBudget(maximum_http=1, seconds=60),
        )
        with pytest.raises(AppError) as error:
            await service.run("bob", unit["unit_id"])
    assert error.value.code == "NOT_FOUND"
    row = await store.detail("alice", unit["unit_id"])
    assert (
        row["status"] == "failed" and row["result"] is None and row["http_calls"] == 1
    )
    with pytest.raises(AppError):
        await store.detail("bob", unit["unit_id"])
