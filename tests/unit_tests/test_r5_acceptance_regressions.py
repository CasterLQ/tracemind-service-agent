"""Cover failures observed during real R5 development acceptance."""

import json
import hashlib

import pytest
from langchain_core.documents import Document

from retrieval_graph.agent_nodes import act
from retrieval_graph.providers.base import Completion
from retrieval_graph.state import State

pytestmark = pytest.mark.anyio


async def test_followup_retrieval_prioritizes_new_evidence(runtime, monkeypatch):
    from types import SimpleNamespace

    old = Document(
        page_content="old evidence",
        metadata={"chunk_id": "a" * 32, "generation": "b" * 32},
    )
    new = Document(
        page_content="current objective evidence",
        metadata={"chunk_id": "c" * 32, "generation": "d" * 32},
    )

    async def execute(*args, **kwargs):
        return SimpleNamespace(documents=[new, old], search=None)

    monkeypatch.setattr("retrieval_graph.agent_nodes.ToolRegistry.execute", execute)
    state = State(
        messages=[],
        question="two goals",
        retrieved_docs=[old],
        plan=[{"name": "search_knowledge", "arguments": {"query": "current goal"}}],
    )
    result = await act(
        state, config=runtime.config("alice"), runtime=SimpleNamespace(context=None)
    )
    assert [d.metadata["chunk_id"] for d in result["retrieved_docs"]] == [
        "c" * 32,
        "a" * 32,
    ]


async def test_verifier_context_reserves_configured_structured_output(runtime):
    context = runtime.build_context(
        stage="adaptive_verify", system="fixture", question="fixture"
    )
    assert context.report["output_reserved"] == runtime.settings.context_output_tokens


async def test_verifier_prompt_specifies_followup_action_schema(runtime, monkeypatch):
    from retrieval_graph.adaptive_agent import evaluate

    doc = Document(
        page_content="known fact",
        metadata={"chunk_id": "a" * 32, "generation": "b" * 32},
    )
    prompts = []

    async def complete(messages, **kwargs):
        prompts.append(messages[0]["content"])
        return Completion(json.dumps({"objective_id": "a", "satisfied": False}), 1, 1)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    state = State(
        messages=[],
        question="question",
        objectives=[{"id": "a", "question": "goal"}],
        active_objective="a",
    )
    await evaluate(runtime, state, [doc])
    assert '"name":"search_knowledge","arguments":{"query"' in prompts[0]
    assert '"name":"read_chunk","arguments":{"chunk_id"' in prompts[0]


@pytest.mark.parametrize("scenario", ["exact", "disjoint", "stale", "too_many"])
async def test_verifier_bounds_long_quotations(runtime, monkeypatch, scenario):
    from retrieval_graph.adaptive_agent import evaluate

    quote = "A" * 512 + "B" * 99
    content = quote
    if scenario == "disjoint":
        content = quote[:512] + "\nUnquoted passage.\n" + quote[512:]
    doc = Document(
        page_content=content,
        metadata={"chunk_id": "a" * 32, "generation": "b" * 32},
    )
    ref = {**doc.metadata, "quote": quote}
    if scenario == "stale":
        ref["generation"] = "c" * 32
    refs = [ref]
    if scenario == "too_many":
        refs.extend({**doc.metadata, "quote": "A"} for _ in range(4))
    calls = 0

    async def complete(messages, **kwargs):
        nonlocal calls
        calls += 1
        payload = {"objective_id": "a", "satisfied": True, "evidence_refs": refs}
        return Completion(json.dumps(payload), 1, 1)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    state = State(
        messages=[],
        question="question",
        objectives=[{"id": "a", "question": "goal"}],
        active_objective="a",
    )
    result = await evaluate(runtime, state, [doc])
    assert calls == 1
    if scenario == "exact":
        objective = result["objectives"][0]
        assert objective["status"] == "satisfied"
        assert objective["evidence_refs"] == [
            {**doc.metadata, "quote": quote[:512]},
            {**doc.metadata, "quote": quote[512:]},
        ]
    else:
        assert result["reason"] == "verification_failed"


async def test_acceptance_harness_preserves_unscoped_clarification(
    client, runtime, tmp_path
):
    from eval.r5_baseline import build_candidate, evaluate

    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    content = b"port 6379\n"
    cases = [
        {
            "id": "scope-fixture",
            "kind": "clarification",
            "question": "Which version is configured?",
            "knowledge_version": None,
        }
    ]
    candidate = await build_candidate(
        client,
        runtime,
        "alice",
        [
            {
                "filename": "fixture.txt",
                "version": "6.2.16",
                "content": content,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
        [
            {
                "knowledge_version": "6.2.16",
                "question": "What port?",
                "kind": "answer",
                "required_directives": ["port"],
            }
        ],
        tmp_path,
    )
    rows = await evaluate(client, runtime, candidate, cases, tmp_path)
    assert rows[0]["status"] == "success"
    assert rows[0]["answer"]["outcome"] == "needs_clarification"
    assert rows[0]["expected_source_hit"] is None


async def test_final_acceptance_counts_time_from_all_retained_runs(
    tmp_path, monkeypatch
):
    import importlib
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path.cwd() / "tests/manual"))
    module = importlib.import_module("r5_final")
    final = tmp_path / "final"
    baseline = tmp_path / "baseline"
    comparison = tmp_path / "comparison"
    for folder, seconds in ((baseline, 20), (comparison, 40), (final / "new-run", 60)):
        folder.mkdir(parents=True)
        (folder / "receipt.json").write_text(
            json.dumps({"elapsed_seconds": seconds}), encoding="utf-8"
        )
        (folder / "budget.json").write_text(
            json.dumps({"attempts": {"chat": 1, "embedding": 1}}), encoding="utf-8"
        )
    monkeypatch.setattr(module, "BASELINE", baseline)
    monkeypatch.setattr(module, "COMPARISON", comparison, raising=False)
    monkeypatch.setattr(module, "FINAL", final)
    zero_call = final / "storage-failed-before-model"
    zero_call.mkdir()
    (zero_call / "receipt.json").write_text(
        json.dumps({"elapsed_seconds": 10}), encoding="utf-8"
    )
    assert module.previous_seconds() == 130


async def test_release_review_rejects_changed_manifest_before_recording(
    client, runtime, tmp_path, monkeypatch
):
    import importlib
    from pathlib import Path
    from sqlalchemy import select
    from eval.r5_baseline import build_candidate
    from retrieval_graph.errors import AppError
    from retrieval_graph.storage.versions import VersionRow

    monkeypatch.syspath_prepend(str(Path.cwd() / "tests/manual"))
    module = importlib.import_module("r5_release")
    review_calls = []
    original_review = module.VersionService.review

    async def observed_review(*args, **kwargs):
        review_calls.append(True)
        return await original_review(*args, **kwargs)

    monkeypatch.setattr(module.VersionService, "review", observed_review)
    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    content = b"port 6379\n"
    source = {
        "filename": "fixture.txt",
        "version": "6.2.16",
        "content": content,
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    candidate = await build_candidate(
        client,
        runtime,
        "alice",
        [source],
        [{"question": "port?", "kind": "answer", "knowledge_version": "6.2.16"}],
        tmp_path,
    )
    candidate["manifest_hash"] = "0" * 64
    with pytest.raises(AppError) as error:
        await module.register_review(runtime, candidate, "Synthetic review fixture")
    assert error.value.code == "CHECK_CHANGED"
    assert review_calls == []
    async with runtime.metadata.uow() as session:
        row = await session.scalar(
            select(VersionRow).where(VersionRow.version_id == candidate["version_id"])
        )
        assert row.reviewer_id is None and row.review_note == ""


async def test_release_smoke_keeps_unexpected_actual_response(tmp_path, monkeypatch):
    import importlib
    from pathlib import Path
    import httpx

    monkeypatch.syspath_prepend(str(Path.cwd() / "tests/manual"))
    module = importlib.import_module("r5_release")
    actual = {
        "answer": "fixture refusal",
        "outcome": "insufficient_evidence",
        "citations": [],
    }
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=actual))
    cases = []
    async with httpx.AsyncClient(
        transport=transport, base_url="http://fixture"
    ) as client:
        with pytest.raises(AssertionError):
            await module.smoke_case(
                client,
                "a" * 32,
                {
                    "id": "S01",
                    "kind": "answer",
                    "question": "port?",
                    "knowledge_version": "6.2.16",
                },
                "synthetic-token",
                "reader",
                tmp_path,
                cases,
            )
    stored = json.loads(
        (tmp_path / "normal-entry-results.json").read_text(encoding="utf-8")
    )
    assert stored[0]["status"] == "failed"
    assert stored[0]["error_code"] == "AssertionError"
    assert stored[0]["answer"] == actual


async def test_release_profile_guard_rejects_another_profile(runtime, monkeypatch):
    import importlib
    from pathlib import Path
    from eval.r5_compare import digest, query_profile
    from eval.runner import source_fingerprint

    monkeypatch.syspath_prepend(str(Path.cwd() / "tests/manual"))
    module = importlib.import_module("r5_release")
    candidate = {"version_id": "a" * 32, "manifest_hash": "b" * 64}
    receipt = dict(
        candidate,
        profile_sha256=digest(query_profile(runtime.settings)),
        source_fingerprint=source_fingerprint(),
    )
    module.bind_reviewed_run(receipt, candidate, runtime.settings)
    receipt["profile_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="REVIEWED_PROFILE_CHANGED"):
        module.bind_reviewed_run(receipt, candidate, runtime.settings)
