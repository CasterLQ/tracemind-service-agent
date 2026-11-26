"""Exercise the R5 candidate workflow without supplier or storage network calls."""

import hashlib
import json

import httpx
import pytest
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.storage.knowledge import LibraryRow
from retrieval_graph.storage.models import ConversationRow
from retrieval_graph.storage.versions import ReleaseRow, VersionRow


def test_originals_reject_changed_bytes_before_model_or_database(tmp_path):
    from eval.r5_baseline import originals

    (tmp_path / "redis-6.2.16-redis-conf.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="SOURCE_HASH_MISMATCH"):
        originals(tmp_path)


def test_batch_budget_rejects_before_charging_either_limit(tmp_path):
    from eval.r5_baseline import AttemptBudget

    parent_folder = tmp_path / "total"
    parent_folder.mkdir()
    parent = AttemptBudget(parent_folder, chat=2, embedding=1)
    batch = AttemptBudget(tmp_path, chat=1, embedding=2, parent=parent)
    batch.reserve("chat")
    with pytest.raises(AppError, match="评估请求上限"):
        batch.reserve("chat")
    assert batch.attempts["chat"] == parent.attempts["chat"] == 1
    parent.reserve("embedding")
    with pytest.raises(AppError, match="评估请求上限"):
        batch.reserve("embedding")
    assert batch.attempts["embedding"] == 0
    assert parent.attempts["embedding"] == 1


@pytest.mark.anyio
async def test_http_budget_counts_attempts_before_contact(tmp_path, runtime):
    from eval.r5_baseline import AttemptBudget, BudgetedProvider

    received = []

    def respond(request):
        received.append(request)
        return httpx.Response(503, json={"error": "fixture unavailable"})

    budget = AttemptBudget(tmp_path, chat=1, embedding=1, seconds=60)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as transport:
        provider = BudgetedProvider(runtime.settings, budget, client=transport)
        await provider._send("chat", "https://fixture.invalid/chat", "synthetic", {})
        with pytest.raises(AppError) as exhausted:
            await provider._send(
                "chat", "https://fixture.invalid/chat", "synthetic", {}
            )
    assert exhausted.value.code == "EVAL_CHAT_LIMIT"
    assert len(received) == 1
    assert json.loads((tmp_path / "budget.json").read_text())["attempts"]["chat"] == 1


@pytest.mark.anyio
async def test_candidate_baseline_keeps_review_pending_and_pins_scope(
    client, runtime, tmp_path
):
    from eval.r5_baseline import build_candidate, evaluate

    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    sources = []
    questions = []
    for index, version in enumerate(("6.2.16", "7.2.7"), 1):
        content = f"# Synthetic Redis {version}\nport {6378 + index}\n".encode()
        filename = f"redis-{version}-redis-conf.txt"
        sources.append(
            {
                "filename": filename,
                "version": version,
                "content": content,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
        questions.append(
            {
                "id": f"S{index:02}",
                "kind": "answer",
                "question": "port配置值是什么？",
                "knowledge_model": "redis",
                "knowledge_version": version,
                "required_directives": ["port"],
                "expected_source": filename,
            }
        )
    candidate = await build_candidate(
        client, runtime, "alice", sources, questions, tmp_path
    )
    rows = await evaluate(client, runtime, candidate, questions, tmp_path)
    assert len(rows) == 2 and all(row["status"] == "success" for row in rows)
    assert all(row["scope_correct"] and row["citations_readable"] for row in rows)
    assert all(row["human_review"]["correct_answer"] is None for row in rows)
    assert all(row["manifest_hash"] == candidate["manifest_hash"] for row in rows)
    async with runtime.metadata.uow() as session:
        version = await session.get(VersionRow, candidate["version_id"])
        assert version.review_note == "" and version.reviewer_id is None
        assert (await session.get(LibraryRow, candidate["kb"])).published_index is None
        assert await session.scalar(select(ReleaseRow.release_id)) is None
        bindings = list(await session.scalars(select(ConversationRow.index_namespace)))
        assert bindings == [candidate["version_id"]] * 2
    assert (
        await client.get(
            f"/api/knowledge-bases/{candidate['kb']}",
            headers={"Authorization": "Bearer " + "b" * 32},
        )
    ).status_code == 404


@pytest.mark.anyio
async def test_candidate_change_cannot_be_silently_evaluated(client, runtime, tmp_path):
    from eval.r5_baseline import build_candidate, evaluate

    runtime.settings.async_ingest_enabled = True
    content = b"port 6379\n"
    sources = [
        {
            "filename": "redis-6.2.16-redis-conf.txt",
            "version": "6.2.16",
            "content": content,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    ]
    questions = [
        {
            "id": "S01",
            "kind": "answer",
            "question": "port?",
            "knowledge_model": "redis",
            "knowledge_version": "6.2.16",
            "required_directives": ["port"],
        }
    ]
    candidate = await build_candidate(
        client, runtime, "alice", sources, questions, tmp_path
    )
    async with runtime.metadata.uow() as session:
        version = await session.get(VersionRow, candidate["version_id"])
        version.manifest_hash = "0" * 64
    rows = await evaluate(client, runtime, candidate, questions, tmp_path)
    assert rows[0]["status"] == "failed"
    assert rows[0]["error_code"] == "MANIFEST_INVALID"


@pytest.mark.anyio
async def test_returned_budget_exhaustion_stops_following_questions(
    client, runtime, tmp_path
):
    from eval.r5_baseline import build_candidate, evaluate

    runtime.settings.async_ingest_enabled = True
    runtime.settings.agent_policy = "adaptive"
    content = b"port 6379\n"
    sources = [
        {
            "filename": "redis-6.2.16-redis-conf.txt",
            "version": "6.2.16",
            "content": content,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    ]
    question = {
        "id": "S01",
        "kind": "answer",
        "question": "port?",
        "knowledge_model": "redis",
        "knowledge_version": "6.2.16",
        "required_directives": ["port"],
    }
    candidate = await build_candidate(
        client, runtime, "alice", sources, [question], tmp_path
    )

    async def exhausted():
        raise AppError("EVAL_EMBEDDING_LIMIT", "Synthetic evaluation cap", 429)

    runtime.provider.before_embed = exhausted
    original_complete = runtime.provider.complete

    async def plan(messages, **kwargs):
        from retrieval_graph.providers.base import Completion

        if "阶段 adaptive_plan" in messages[0]["content"]:
            return Completion(
                json.dumps(
                    {"objectives": [{"id": "a", "question": "port?", "depends_on": []}]}
                ),
                1,
                1,
            )
        return await original_complete(messages, **kwargs)

    runtime.provider.complete = plan
    rows = await evaluate(
        client, runtime, candidate, [question, dict(question, id="S02")], tmp_path
    )
    assert len(rows) == 1
    assert rows[0]["status"] == "failed"
    assert rows[0]["error_code"] == "EVAL_EMBEDDING_LIMIT"
