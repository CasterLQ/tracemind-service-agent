import json

import pytest

pytestmark = pytest.mark.anyio


async def test_three_question_fixture_outputs_and_partial_budget(tmp_path):
    from eval.run import dry_run

    folder = await dry_run(tmp_path, max_chat_calls=2)
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(rows) == 9 and manifest["status"] == "partial"
    assert manifest["evidence_kind"] == "fixture_validation"
    assert any(r["status"] == "not_run" for r in rows)
    assert all(r.get("recall_at_5") is None for r in rows if r["status"] == "not_run")
    assert manifest["logical_chat_calls"] <= 2
    assert (folder / "results.csv").exists()
    assert (
        len((folder / "answers_review.jsonl").read_text(encoding="utf-8").splitlines())
        == 9
    )


async def test_default_cli_has_no_implicit_live_or_mock_execution(monkeypatch):
    from eval.run import main

    monkeypatch.setattr("sys.argv", ["eval.run"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code != 0


async def test_completed_fixture_keeps_semantics_unknown_and_records_usage(tmp_path):
    from eval.run import dry_run

    folder = await dry_run(tmp_path)
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    metrics = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "completed" and not manifest["formal"]
    assert len(manifest["source_to_chunk_id"]) == 10
    assert all(r["status"] == "success" for r in rows)
    assert len({r["thread_id"] for r in rows}) == 9
    assert all(
        metrics["modes"][m]["citation_coverage"] is None for m in manifest["modes"]
    )
    assert metrics["modes"]["dense"]["usage"]["chat"]["tokens_in"] is None
    assert manifest["returned_models"]["chat"] == ["fixture-chat"]


async def test_actual_http_observations_include_empty_retry_and_missing_usage():
    import httpx
    from pydantic import SecretStr

    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.providers.observations import current_observations
    from retrieval_graph.settings import Settings

    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "model": "actual-chat-v1",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "" if calls == 1 else "ok"},
                    }
                ],
                **(
                    {"usage": {"prompt_tokens": 7, "completion_tokens": 2}}
                    if calls == 1
                    else {}
                ),
            },
        )

    options = {
        "_env_file": None,
        "chat_base_url": "https://fake.invalid/v1",
        "chat_model": "alias",
        "chat_api_key": SecretStr("synthetic"),
        "max_retries": 1,
    }
    provider = CompatibleProvider(
        Settings(**options), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    observations = []
    token = current_observations.set(observations)
    try:
        await provider.complete([{"role": "user", "content": "hello"}])
    finally:
        current_observations.reset(token)
        await provider.close()
    assert len(observations) == 2
    assert observations[0]["tokens_in"] == 7 and observations[1]["tokens_in"] is None
    assert all(o["returned_model"] == "actual-chat-v1" for o in observations)
    assert "synthetic" not in json.dumps(observations)


async def test_agent_regression_is_separate_from_retrieval_comparison(tmp_path):
    from eval.run import dry_run

    folder = await dry_run(tmp_path, protocol="agent_regression")
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    assert manifest["protocol"] == "agent_regression" and not manifest["formal"]
    assert all(r["recall_at_5"] is None for r in rows)
    assert all(r["thread_id"] for r in rows)


async def test_answer_review_binds_content_and_requires_cited_support(tmp_path):
    from datetime import UTC, datetime

    from eval.report import prepare_review, report
    from eval.run import dry_run

    folder = await dry_run(tmp_path)
    markdown = prepare_review(folder)
    assert markdown.exists()
    path = folder / "answers_review.jsonl"
    reviews = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    for review in reviews:
        review.update(
            review_status="human_approved",
            reviewed_by="fixture-reviewer",
            reviewed_at=datetime.now(UTC).isoformat(),
        )
        if review["category"] == "no_answer":
            review["correct_refusal"] = False
        for claim in review["claims"]:
            claim["supported_by_citation"] = True
            claim["supporting_chunk_ids"] = [review["citations"][0]["chunk_id"]]
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reviews),
        encoding="utf-8",
    )
    result = report(folder)
    assert result["modes"]["dense"]["citation_coverage"] == 1
    assert result["modes"]["dense"]["correct_refusal_rate"] == 0
    reviews[0]["claims"][0]["supporting_chunk_ids"] = ["not-cited"]
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reviews),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="CLAIM_SUPPORT_NOT_CITED"):
        report(folder)
    reviews[0]["sample_sha256"] = "0" * 64
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reviews),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="REVIEW_ANSWER_CHANGED"):
        report(folder)


async def test_result_changes_and_budget_expiry_are_explicit(tmp_path):
    from time import monotonic

    from eval.report import read_run
    from eval.run import dry_run
    from eval.runner import RunBudget
    from retrieval_graph.errors import AppError

    budget = RunBudget(1, monotonic() - 1)
    with pytest.raises(AppError) as exc:
        budget.check(chat=True)
    assert exc.value.code == "EVAL_TIME_LIMIT" and budget.calls == 0
    folder = await dry_run(tmp_path)
    path = folder / "results.json"
    path.write_text(path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(ValueError, match="RESULTS_CHANGED"):
        read_run(folder)


async def test_partial_formal_run_is_never_published_as_formal(runtime, tmp_path):
    from pathlib import Path
    from time import monotonic

    from eval.runner import MODES, BoundedProvider, RunBudget, execute
    from eval.validate import load_dataset

    bundle = load_dataset(Path("eval/dataset.jsonl"), require_human=True)
    budget = RunBudget(0, monotonic() + 60)
    runtime.provider = BoundedProvider(runtime.provider, budget)
    folder = await execute(
        runtime,
        "alice",
        bundle,
        tmp_path / "partial",
        cases=bundle.cases,
        modes=MODES,
        budget=budget,
        evidence_kind="live",
    )
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    metrics = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "partial" and manifest["formal_eligible"]
    assert not manifest["formal"] and not metrics["formal"]
