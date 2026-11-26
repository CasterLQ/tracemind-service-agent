"""Exercise graph snapshot lifecycle through the existing version workflow."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest

from retrieval_graph.contracts.graph_management import GraphBuildInput
from retrieval_graph.storage.graph_jobs import GraphJobs
from retrieval_graph.storage.graph_snapshots import GraphSnapshots

pytestmark = pytest.mark.anyio


async def built(runtime, manuals=None):
    from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.storage.processing import ProcessingJobs
    from retrieval_graph.version_service import VersionInput, VersionService

    knowledge = KnowledgeService(runtime)
    kb = (await knowledge.create("alice", LibraryInput(name="KG03 synthetic")))[
        "knowledge_base_id"
    ]
    sources = [await knowledge.upload("alice", kb, name, text, "AX-1", "v1")
               for name, text in (manuals or [("manual.txt", b"AX-1 E07 involves Fan.")])]
    versions = VersionService(knowledge)
    vid = (
        await versions.create(
            "alice",
            kb,
            VersionInput(
                name="candidate",
                source_ids=[source["source_id"] for source in sources],
                samples=[{"question": "E07", "source_id": sources[0]["source_id"]}],
            ),
        )
    )["version_id"]
    jobs = ProcessingJobs(runtime.metadata)
    executor = PipelineExecutor(
        runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
    )
    preview = await jobs.submit("alice", kb, "preview", uuid4().hex, version_id=vid)
    await executor.execute(preview["job_id"])
    task = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=vid,
        preview_job_id=preview["job_id"],
    )
    await executor.execute(task["job_id"])
    assert (await jobs.detail("alice", kb, task["job_id"]))["status"] == "completed"
    return versions, jobs, executor, kb, vid


async def graph_built(runtime, monkeypatch):
    from retrieval_graph.context.calls import attempt_reserver
    from retrieval_graph.offline.graph_build import GraphBuildExecutor
    from retrieval_graph.providers.base import Completion

    versions, jobs, pipeline, kb, vid = await built(runtime)

    async def complete(messages, **kwargs):
        await attempt_reserver.get()("chat")
        return Completion(
            json.dumps(
                {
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
                            "certainty": "stated",
                            "polarity": "positive",
                            "conditions": [],
                            "evidence": [{"quote": "E07 involves Fan."}],
                        }
                    ],
                }
            ),
            10,
            20,
        )

    monkeypatch.setattr(runtime.provider, "complete", complete)
    graph = GraphJobs(runtime.metadata)
    task = await graph.submit_graph(
        "alice", kb, vid, uuid4().hex, GraphBuildInput(scope_confirmed=True)
    )
    await GraphBuildExecutor(
        runtime.settings, runtime.metadata, runtime.provider
    ).execute(task["job_id"])
    state = await graph.detail("alice", kb, task["job_id"])
    assert state["status"] == "completed", state
    return versions, jobs, pipeline, graph, kb, vid, task


def test_explicit_accepted_profile():
    body = GraphBuildInput(scope_confirmed=True)
    assert body.profile == "generic-v14"
    with pytest.raises(ValueError):
        GraphBuildInput(scope_confirmed=False)


async def test_graph_job_requires_ready_source(runtime):
    _, jobs, _, kb, vid = await built(runtime)
    graph = GraphJobs(runtime.metadata)
    key = uuid4().hex
    task = await graph.submit_graph(
        "alice", kb, vid, key, GraphBuildInput(scope_confirmed=True)
    )
    assert task["schema_version"] == 3
    assert task == await graph.submit_graph(
        "alice", kb, vid, key, GraphBuildInput(scope_confirmed=True)
    )
    assert (await jobs.detail("alice", kb, task["job_id"]))["kind"] == "graph_build"
    async with runtime.metadata.uow() as session:
        from retrieval_graph.storage.processing_models import ProcessingJobRow

        row = await session.get(ProcessingJobRow, task["job_id"])
        assert (
            row.input_data["profile"]["endpoint_hash"]
            == sha256(runtime.settings.chat_base_url.encode()).hexdigest()
        )
    assert (await GraphSnapshots(runtime.metadata).summary("alice", kb, vid))[
        "enabled"
    ] is False


async def test_graph_snapshot_check_review_publish_and_reuse(runtime, monkeypatch):
    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.graph_extractions import GraphExtractionStore
    from retrieval_graph.version_service import PublishInput, ReviewInput

    versions, jobs, pipeline, graph, kb, vid, task = await graph_built(
        runtime, monkeypatch
    )
    view = (await versions.listing("alice", kb))["versions"][0]
    assert view["manifest"]["schema_version"] == 3
    assert view["manifest_revision"] == 2
    assert view["check"]["passed"] is False
    snapshot = GraphSnapshots(runtime.metadata)
    assert (await snapshot.summary("alice", kb, vid))["enabled"]
    entities = await snapshot.listing("alice", kb, vid, "entities", limit=1)
    assert len(entities["items"]) == 1 and entities["next_offset"] == 1
    assert entities["items"][0]["occurrences"][0]["source"]["version_id"] == vid
    assert len((await snapshot.listing("alice", kb, vid, "assertions"))["items"]) == 1
    assert (await snapshot.quality("alice", kb, vid))["report"][
        "entity_precision"
    ] is None
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
    await pipeline.execute(check["job_id"])
    assert (await jobs.detail("alice", kb, check["job_id"]))["status"] == "completed"
    with pytest.raises(AppError) as missing_review:
        await versions.review(
            "alice", kb, vid, ReviewInput(note="Synthetic workflow review")
        )
    assert missing_review.value.code == "GRAPH_REVIEW_REQUIRED"
    await versions.review(
        "alice",
        kb,
        vid,
        ReviewInput(
            note="Synthetic workflow review",
            graph_content_hash=view["manifest"]["graph"]["content_hash"],
        ),
    )
    await versions.publish("alice", kb, vid, PublishInput(expected_current=None))
    assert (await snapshot.quality("alice", kb, vid))["human_review"][
        "reviewer_id"
    ] == "alice"
    async with runtime.metadata.uow() as session:
        from sqlalchemy import select

        from retrieval_graph.storage.graph_models import GraphExtractionRow

        unit = await session.scalar(
            select(GraphExtractionRow).where(GraphExtractionRow.version_id == vid)
        )
        unit_id = unit.unit_id
    assert (await GraphExtractionStore(runtime.metadata).detail("alice", unit_id))[
        "status"
    ] == "completed"
    with pytest.raises(AppError) as sealed:
        await graph.submit_graph(
            "alice", kb, vid, uuid4().hex, GraphBuildInput(scope_confirmed=True)
        )
    assert sealed.value.code == "VERSION_SEALED"


async def test_graph_tamper_and_unauthorized_read(runtime, monkeypatch):
    from sqlalchemy import select

    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.graph_models import GraphEntityRow

    _, _, _, _, kb, vid, _ = await graph_built(runtime, monkeypatch)
    snapshots = GraphSnapshots(runtime.metadata)
    with pytest.raises(AppError):
        await snapshots.summary("bob", kb, vid)
    async with runtime.metadata.uow() as session:
        entity = await session.scalar(select(GraphEntityRow))
        entity.payload = entity.payload | {"name": "corrupted"}
    with pytest.raises(AppError) as damaged:
        await snapshots.summary("alice", kb, vid)
    assert damaged.value.code == "GRAPH_SNAPSHOT_INVALID"


async def test_graph_budget_survives_task_retry(runtime, monkeypatch):
    from retrieval_graph.context.calls import attempt_reserver
    from retrieval_graph.errors import AppError
    from retrieval_graph.offline.graph_build import GraphBuildExecutor

    _, _, _, kb, vid = await built(runtime)
    calls = []

    async def unavailable(*args, **kwargs):
        await attempt_reserver.get()("chat")
        calls.append(True)
        raise AppError("MODEL_UNAVAILABLE", "Synthetic transport failure", 503)

    monkeypatch.setattr(runtime.provider, "complete", unavailable)
    jobs = GraphJobs(runtime.metadata)
    task = await jobs.submit_graph(
        "alice",
        kb,
        vid,
        uuid4().hex,
        GraphBuildInput(scope_confirmed=True, maximum_http=1),
    )
    executor = GraphBuildExecutor(runtime.settings, runtime.metadata, runtime.provider)
    await executor.execute(task["job_id"])
    assert (await jobs.detail("alice", kb, task["job_id"]))["status"] == "failed"
    await jobs.retry("alice", kb, task["job_id"])
    await executor.execute(task["job_id"])
    state = await jobs.detail("alice", kb, task["job_id"])
    assert state["last_error"] == "GRAPH_HTTP_LIMIT"
    assert len(calls) == 1
    assert not (await GraphSnapshots(runtime.metadata).summary("alice", kb, vid))[
        "enabled"
    ]


@pytest.mark.parametrize("recovers_immediately", [True, False])
async def test_graph_repairs_ambiguous_quote_and_reuses_completed_units(runtime, monkeypatch, recovers_immediately):
    from retrieval_graph.context.calls import attempt_reserver
    from retrieval_graph.offline.graph_build import GraphBuildExecutor
    from retrieval_graph.providers.base import Completion
    from retrieval_graph.storage.graph_models import GraphExtractionRow
    from sqlalchemy import select

    _, _, _, kb, vid = await built(runtime, [
        ("alpha.txt", b"AX-1\n\nE07: Inspect Fan.\nE08: Inspect Fan."),
        ("beta.txt", b"AX-1\n\nE08: Inspect Fan.\nE07: Inspect Fan."),
    ])
    calls = []
    retrying = False

    async def complete(messages, **kwargs):
        await attempt_reserver.get()("chat")
        data = json.loads(messages[-1]["content"])
        filename = data["filename"]
        bad = calls[0] if calls else filename
        calls.append(filename)
        quote = {"quote": "Inspect Fan."}
        if filename != bad or retrying:
            quote["quote"] = "E07: Inspect Fan."
        elif "source_lines" in data:
            quote["line"] = next(
                int(n) for n, text in data["source_lines"].items() if text.startswith("E07:")
            ) if recovers_immediately else 999
        return Completion(json.dumps({"entities": [{"key": "inspect", "type": "RepairAction",
            "name": "Inspect Fan", "mentions": [quote]}], "assertions": []}), 10, 20)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    jobs = GraphJobs(runtime.metadata)
    task = await jobs.submit_graph("alice", kb, vid, uuid4().hex, GraphBuildInput(scope_confirmed=True))
    executor = GraphBuildExecutor(runtime.settings, runtime.metadata, runtime.provider)
    await executor.execute(task["job_id"])
    bad = calls[0]
    assert len(calls) == 3 and calls.count(bad) == 2
    if not recovers_immediately:
        state = await jobs.detail("alice", kb, task["job_id"])
        assert state["status"] == "failed" and state["last_error"] == "GRAPH_OUTPUT_INVALID"
        assert not (await GraphSnapshots(runtime.metadata).summary("alice", kb, vid))["enabled"]
        retrying = True
        await jobs.retry("alice", kb, task["job_id"])
        await executor.execute(task["job_id"])
        assert calls[3:] == [bad]
    assert (await jobs.detail("alice", kb, task["job_id"]))["status"] == "completed"
    async with runtime.metadata.session() as session:
        rows = list(await session.scalars(select(GraphExtractionRow)))
    repaired = next(row for row in rows if row.source["filename"] == bad)
    assert repaired.usage[0]["validation_failures"][0] == "ambiguous_quote"
    assert repaired.usage[0]["tokens_in"] == 20
    mention = repaired.result["entities"][0]["mentions"][0]
    expected_start = repaired.source["text"].index("E07: Inspect Fan.")
    if recovers_immediately:
        expected_start += len("E07: ")
    assert mention["start"] == expected_start
    assert set(mention) == {"start", "end", "quote"}


async def test_graph_revoke_before_commit_keeps_source_manifest(runtime, monkeypatch):
    from sqlalchemy import select

    from retrieval_graph.context.calls import attempt_reserver
    from retrieval_graph.offline.graph_build import GraphBuildExecutor
    from retrieval_graph.providers.base import Completion
    from retrieval_graph.storage.knowledge import MemberRow

    versions, _, _, kb, vid = await built(runtime)
    previous = (await versions.listing("alice", kb))["versions"][0]["manifest_hash"]

    async def revoked(*args, **kwargs):
        await attempt_reserver.get()("chat")
        async with runtime.metadata.uow() as session:
            member = await session.scalar(
                select(MemberRow).where(
                    MemberRow.knowledge_base_id == kb, MemberRow.user_id == "alice"
                )
            )
            member.role = "reader"
        return Completion('{"entities":[],"assertions":[]}')

    monkeypatch.setattr(runtime.provider, "complete", revoked)
    jobs = GraphJobs(runtime.metadata)
    task = await jobs.submit_graph(
        "alice", kb, vid, uuid4().hex, GraphBuildInput(scope_confirmed=True)
    )
    await GraphBuildExecutor(
        runtime.settings, runtime.metadata, runtime.provider
    ).execute(task["job_id"])
    assert (await jobs.detail("alice", kb, task["job_id"]))["status"] == "failed"
    current = (await versions.listing("alice", kb))["versions"][0]
    assert current["manifest_hash"] == previous
    assert current["manifest"]["schema_version"] == 2


async def test_graph_api_management_contract_and_permissions(
    runtime, client, monkeypatch
):
    _, _, _, _, kb, vid, _ = await graph_built(runtime, monkeypatch)
    prefix = f"/api/v2/knowledge-bases/{kb}/versions/{vid}/graph"
    result = await client.get(
        prefix + "/entities", params={"entity_type": "Component", "model": "AX-1"}
    )
    assert result.status_code == 200
    assert result.headers["Cache-Control"] == "no-store"
    assert [e["name"] for e in result.json()["items"]] == ["Fan"]
    assert (
        await client.get(prefix + "/entities", params={"limit": 101})
    ).status_code == 422
    assert (await client.get(prefix + "/quality-report")).json()["human_review"] is None
    runtime.settings.async_ingest_enabled = True
    response = await client.post(
        prefix + "-build-jobs",
        json={"scope_confirmed": True},
        headers={"Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 202
    assert response.json()["schema_version"] == 3
    runtime.settings.processing_submissions_enabled = False
    assert (
        await client.post(
            prefix + "-build-jobs",
            json={"scope_confirmed": True},
            headers={"Idempotency-Key": uuid4().hex},
        )
    ).status_code == 503


async def test_graph_source_scope_change_rejects_snapshot(runtime, monkeypatch):
    from sqlalchemy import select

    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.models import DocumentRow

    _, _, _, _, kb, vid, _ = await graph_built(runtime, monkeypatch)
    async with runtime.metadata.uow() as session:
        doc = await session.scalar(
            select(DocumentRow).where(DocumentRow.user_id == "kb:" + vid)
        )
        doc.knowledge_model = "other-model"
    with pytest.raises(AppError):
        await GraphSnapshots(runtime.metadata).summary("alice", kb, vid)


async def test_corrupted_graph_cannot_pass_async_check(runtime, monkeypatch):
    from sqlalchemy import select

    from retrieval_graph.storage.graph_models import GraphEntityRow

    versions, jobs, pipeline, _, kb, vid, _ = await graph_built(runtime, monkeypatch)
    async with runtime.metadata.uow() as session:
        entity = await session.scalar(select(GraphEntityRow))
        entity.payload = entity.payload | {"name": "corrupted"}
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
    await pipeline.execute(check["job_id"])
    assert (await jobs.detail("alice", kb, check["job_id"]))["status"] == "failed"
    version = (await versions.listing("alice", kb))["versions"][0]
    assert not version["check"]["passed"]


async def test_superseded_parent_cannot_complete_extraction(runtime, monkeypatch):
    from sqlalchemy import select

    from retrieval_graph.context.calls import attempt_reserver
    from retrieval_graph.offline.graph_build import GraphBuildExecutor
    from retrieval_graph.providers.base import Completion
    from retrieval_graph.storage.graph_models import GraphExtractionRow
    from retrieval_graph.storage.processing_models import ProcessingJobRow

    _, _, _, kb, vid = await built(runtime)
    jobs = GraphJobs(runtime.metadata)
    task = await jobs.submit_graph(
        "alice", kb, vid, uuid4().hex, GraphBuildInput(scope_confirmed=True)
    )

    async def superseded(*args, **kwargs):
        await attempt_reserver.get()("chat")
        async with runtime.metadata.uow() as session:
            row = await session.get(ProcessingJobRow, task["job_id"])
            row.fence = uuid4().hex
        return Completion('{"entities":[],"assertions":[]}')

    monkeypatch.setattr(runtime.provider, "complete", superseded)
    await GraphBuildExecutor(
        runtime.settings, runtime.metadata, runtime.provider
    ).execute(task["job_id"])
    async with runtime.metadata.uow() as session:
        unit = await session.scalar(
            select(GraphExtractionRow).where(GraphExtractionRow.version_id == vid)
        )
        assert unit.status != "completed"
        assert unit.result is None


async def test_check_selects_current_manifest_when_job_timestamps_tie(
    runtime, monkeypatch
):
    from sqlalchemy import update

    from retrieval_graph.storage.models import utcnow
    from retrieval_graph.storage.processing_models import ProcessingJobRow

    _, jobs, pipeline, _, kb, vid, _ = await graph_built(runtime, monkeypatch)
    async with runtime.metadata.uow() as session:
        await session.execute(
            update(ProcessingJobRow).values(created_at=utcnow().replace(microsecond=0))
        )
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
    await pipeline.execute(check["job_id"])
    assert (await jobs.detail("alice", kb, check["job_id"]))["status"] == "completed"


async def test_graph_release_rollback_preserves_both_manifests(runtime, monkeypatch):
    from retrieval_graph.version_service import PublishInput, ReviewInput

    versions, jobs, pipeline, graph, kb, vid, task = await graph_built(
        runtime, monkeypatch
    )
    graph_view = (await versions.listing("alice", kb))["versions"][0]
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=vid)
    await pipeline.execute(check["job_id"])
    await versions.review(
        "alice",
        kb,
        vid,
        ReviewInput(
            note="Synthetic rollback review",
            graph_content_hash=graph_view["manifest"]["graph"]["content_hash"],
        ),
    )
    await versions.publish("alice", kb, vid, PublishInput(expected_current=None))
    from retrieval_graph.version_service import VersionInput

    next_vid = (
        await versions.create(
            "alice",
            kb,
            VersionInput(
                name="later ordinary candidate",
                source_ids=[s["source_id"] for s in graph_view["sources"]],
                samples=graph_view["samples"],
            ),
        )
    )["version_id"]
    preview = await jobs.submit(
        "alice", kb, "preview", uuid4().hex, version_id=next_vid
    )
    await pipeline.execute(preview["job_id"])
    build = await jobs.submit(
        "alice",
        kb,
        "build",
        uuid4().hex,
        version_id=next_vid,
        preview_job_id=preview["job_id"],
    )
    await pipeline.execute(build["job_id"])
    check = await jobs.submit("alice", kb, "check", uuid4().hex, version_id=next_vid)
    await pipeline.execute(check["job_id"])
    await versions.review(
        "alice", kb, next_vid, ReviewInput(note="Synthetic v2 review")
    )
    await versions.publish("alice", kb, next_vid, PublishInput(expected_current=vid))
    await versions.publish("alice", kb, vid, PublishInput(expected_current=next_vid))
    listing = await versions.listing("alice", kb)
    assert listing["current"] == vid
    assert (
        next(v for v in listing["versions"] if v["version_id"] == vid)["manifest_hash"]
        == graph_view["manifest_hash"]
    )
    assert (
        next(v for v in listing["versions"] if v["version_id"] == next_vid)["manifest"][
            "schema_version"
        ]
        == 2
    )
