"""Guard R5 comparison receipts against changing scopes and invented scores."""

import asyncio
import hashlib
import json

import pytest

from eval.r5_compare import comparison_settings, summarize


def test_comparison_reports_actual_retrieval_and_preserves_pending_review():
    rows = [
        {
            "kind": "answer",
            "status": "success",
            "latency_seconds": 2.0,
            "expected_source_hit": True,
            "required_directives_covered": True,
            "scope_correct": True,
            "answer": {
                "reason": "verification_failed",
                "retrieval": {
                    "effective_modes": ["hybrid"],
                    "fallback_reasons": ["RERANK_TIMEOUT"],
                },
            },
        }
    ]
    result = summarize(rows, [])
    assert result["effective_modes"] == {"hybrid": 1}
    assert result["fallback_reasons"] == {"RERANK_TIMEOUT": 1}
    assert result["semantic_correctness"] is None
    assert result["claim_support_rate"] is None
    assert result["answer_reasons"] == {"verification_failed": 1}


@pytest.mark.anyio
async def test_comparison_rejects_shared_storage_before_access(runtime):
    with pytest.raises(ValueError, match="DEDICATED_R5_NAMESPACE_REQUIRED"):
        comparison_settings(
            runtime.settings,
            {"database": "production", "collection": "shared"},
            {},
            "synthetic",
        )


@pytest.mark.anyio
async def test_cancelled_candidate_query_keeps_active_question(
    client, runtime, tmp_path, monkeypatch
):
    from eval.r5_baseline import build_candidate, evaluate

    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    content = b"port 6379\n"
    sources = [
        {
            "filename": "fixture.txt",
            "version": "6.2.16",
            "content": content,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    ]
    cases = [
        {
            "id": "S01",
            "kind": "answer",
            "question": "port配置值是什么？",
            "knowledge_version": "6.2.16",
            "required_directives": ["port"],
        }
    ]
    candidate = await build_candidate(
        client, runtime, "alice", sources, cases, tmp_path
    )
    started = asyncio.Event()

    async def stalled(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("eval.r5_baseline.ConversationService.chat", stalled)
    task = asyncio.create_task(evaluate(client, runtime, candidate, cases, tmp_path))
    await asyncio.wait_for(started.wait(), timeout=3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    results = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    assert len(results) == 1
    assert results[0]["id"] == "S01"
    assert results[0]["status"] == "failed"
    assert results[0]["error_code"] == "EVAL_CANCELLED"
    assert results[0]["human_review"]["correct_answer"] is None


@pytest.mark.anyio
async def test_effective_profile_captures_query_config_without_credentials(runtime):
    from eval.r5_compare import query_profile

    profile = query_profile(runtime.settings)
    assert profile["retrieval_top_k"] == runtime.settings.retrieval_top_k
    assert profile["bm25_max_chunks"] == runtime.settings.bm25_max_chunks
    assert profile["context_output_tokens"] == runtime.settings.context_output_tokens
    assert profile["chat_json_mode"] == runtime.settings.chat_json_mode
    assert profile["agent_max_steps"] == runtime.settings.agent_max_steps
    assert (
        profile["active_index_config"]["dimension"]
        == runtime.settings.embedding_dimension
    )
    assert "mysql_dsn" not in profile
    assert "dev_auth_tokens" not in profile
    assert "chat_api_key" not in profile
    changed = runtime.settings.model_copy(update={"retrieval_top_k": 1})
    assert query_profile(changed) != profile
