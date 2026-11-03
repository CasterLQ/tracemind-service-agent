import pytest


def test_hand_computed_recall_mrr_and_duplicate_candidates():
    from eval.metrics import retrieval_scores

    assert retrieval_scores(["x", "a", "a", "b"], ["a", "b"], "success") == (1.0, 0.5)
    assert retrieval_scores(["x", "a"], ["a", "b"], "success") == (0.5, 0.5)
    assert retrieval_scores(["a"], ["a"], "failed") == (0.0, 0.0)
    assert retrieval_scores([], [], "success") == (None, None)
    assert retrieval_scores([], ["a"], "not_run") == (None, None)


def test_percentile_interpolates_without_dropping_failures():
    from eval.metrics import percentile

    assert percentile([1, 2, 3, 10], 0.5) == 2.5
    assert percentile([1, 2, 3, 10], 0.95) == pytest.approx(8.95)
    assert percentile([], 0.5) is None
    assert percentile([5], 0.95) == 5


def test_usage_unknown_remains_unknown_and_known_sum_is_separate():
    from eval.metrics import usage_summary

    value = usage_summary(
        [{"tokens_in": 3, "tokens_out": 2}, {"tokens_in": None, "tokens_out": 1}]
    )
    assert value["tokens_in"] is None and value["tokens_in_known_sum"] == 3
    assert value["tokens_in_missing"] == 1 and value["tokens_out"] == 3
    assert usage_summary([])["tokens_in"] == 0
    invalid = usage_summary([{"tokens_in": True}, {"tokens_in": -1}, {"tokens_in": "7"}])
    assert invalid["tokens_in"] is None and invalid["tokens_in_missing"] == 3


def test_partial_comparison_uses_common_attempted_including_failures():
    from eval.metrics import summarize

    rows = []
    for mode in ("dense", "hybrid", "hybrid_rerank"):
        for q in ("one", "two"):
            attempted = q == "one" or mode == "dense"
            rows.append(
                {
                    "id": q,
                    "mode": mode,
                    "category": "single_hop",
                    "status": "success" if attempted else "not_run",
                    "search_status": "success" if attempted else "not_run",
                    "retrieved_ids": ["a"] if attempted else [],
                    "gold_ids": ["a"],
                    "timings_ms": {"total": 10} if attempted else {},
                    "fallback_reasons": [],
                    "citations": [],
                    "usage": {"chat": [], "embedding": []},
                }
            )
    rows[2]["status"] = rows[2]["search_status"] = "failed"
    value = summarize(rows, ["dense", "hybrid", "hybrid_rerank"])
    assert value["common_attempted_ids"] == ["one"]
    assert value["comparison"]["hybrid"]["recall_at_5"] == 0
    assert value["modes"]["dense"]["attempted"] == 2
    assert value["modes"]["hybrid"]["not_run"] == 1
    assert value["modes"]["dense"]["citation_coverage"] is None
    assert value["modes"]["dense"]["correct_refusal_rate"] is None


def test_semantic_metrics_require_human_review_all_target_samples():
    from eval.metrics import semantic_scores

    rows = [
        {"sample_id": "a", "category": "no_answer", "status": "success"},
        {"sample_id": "b", "category": "ambiguous", "status": "success"},
    ]
    assert semantic_scores(rows, [])["correct_refusal_rate"] is None
    review = [
        {
            "sample_id": "a",
            "review_status": "human_approved",
            "correct_refusal": True,
            "claims": [],
        },
        {
            "sample_id": "b",
            "review_status": "draft",
            "correct_clarification": None,
            "claims": [],
        },
    ]
    assert semantic_scores(rows, review)["correct_refusal_rate"] == 1
    assert semantic_scores(rows, review)["correct_clarification_rate"] is None


def test_draft_dataset_balance_and_changed_source_fail_closed(tmp_path):
    import shutil
    from pathlib import Path

    from eval.prepare import prepare
    from eval.validate import load_dataset

    shutil.copytree(Path("eval/corpus"), tmp_path / "corpus")
    prepare(tmp_path)
    bundle = load_dataset(tmp_path / "dataset.jsonl")
    assert len(bundle.cases) == 50
    with pytest.raises(ValueError, match="HUMAN_REVIEW_REQUIRED"):
        load_dataset(tmp_path / "dataset.jsonl", require_human=True)
    source = tmp_path / "corpus" / "atlas.md"
    source.write_text(source.read_text(encoding="utf-8") + " changed", encoding="utf-8")
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        load_dataset(tmp_path / "dataset.jsonl")


def test_stale_approval_and_splitter_change_are_rejected(tmp_path):
    import json
    import shutil
    from pathlib import Path

    from eval.validate import load_dataset
    from retrieval_graph.settings import Settings

    shutil.copytree(Path("eval/corpus"), tmp_path / "corpus")
    for name in ("dataset.jsonl", "corpus_manifest.json"):
        shutil.copyfile(Path("eval") / name, tmp_path / name)
    options = {"_env_file": None, "chunk_size": 999, "embedding_max_input_bytes": 3000}
    with pytest.raises(ValueError, match="SPLITTER_CHANGED"):
        load_dataset(tmp_path / "dataset.jsonl", settings=Settings(**options))
    rows = [
        json.loads(line)
        for line in (tmp_path / "dataset.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    rows[0]["reviewed_content_sha256"] = "0" * 64
    (tmp_path / "dataset.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="HUMAN_REVIEW_INVALID"):
        load_dataset(tmp_path / "dataset.jsonl", require_human=True)


def test_failed_answer_keeps_successful_search_score_and_failure_latency():
    from eval.metrics import summarize

    rows = [
        {
            "sample_id": "S01:dense",
            "id": "S01",
            "mode": "dense",
            "category": "single_hop",
            "status": "failed",
            "search_status": "success",
            "retrieved_ids": ["gold"],
            "gold_ids": ["gold"],
            "timings_ms": {"retrieval": 4, "answer": 100, "total": 104},
            "citations": [],
            "usage": {"chat": [], "embedding": []},
        }
    ]
    value = summarize(rows, ["dense"])["modes"]["dense"]
    assert value["recall_at_5"] == 1 and value["failure_rate"] == 1
    assert value["latency_ms"]["total"]["all_attempts"]["p95"] == 104
    assert value["latency_ms"]["total"]["successful_samples"]["p95"] is None


def test_partial_rerank_is_counted_as_fallback_and_unreviewed_coverage_is_null():
    from eval.metrics import summarize

    rows = [
        {
            "id": "S01",
            "mode": "hybrid_rerank",
            "category": "single_hop",
            "status": "success",
            "search_status": "success",
            "retrieved_ids": ["a"],
            "gold_ids": ["a"],
            "timings_ms": {},
            "citations": [{"valid": True}],
            "effective_mode": "hybrid_rerank",
            "rerank_complete": False,
            "usage": {"chat": [], "embedding": []},
        }
    ]
    result = summarize(rows, ["hybrid_rerank"])["modes"]["hybrid_rerank"]
    assert result["fallback_rate"] == 1 and result["citation_validity"] == 1
    assert result["citation_coverage"] is None
