"""Verify corpus determinism, benchmark grounding, offline ablation, resume, and checklist import."""

import json

import pytest

from eval.ablation.benchmark import load_benchmark, validate_benchmark_against_corpus
from eval.ablation.corpus import build_corpus, summarize_corpus
from eval.ablation.metrics import parse_review_checklist, save_outputs
from eval.ablation.runner import run_ablation

pytestmark = pytest.mark.anyio


def test_corpus_and_benchmark_grounding_are_deterministic():
    docs = build_corpus()
    summary = summarize_corpus(docs)
    assert summary["total_files"] == 34
    assert 150 <= summary["total_chunks"] <= 256
    assert len(summary["by_scope"]) == 7

    suite = load_benchmark()
    audit = validate_benchmark_against_corpus(suite, docs)
    assert audit["total_questions"] == 48
    assert audit["by_category"] == {"S": 12, "M": 16, "G": 10, "N": 10}
    assert audit["stability_samples"] == 10
    assert suite.digest() == audit["dataset_sha256"]


async def test_offline_ablation_pipeline_resume_and_review_import(tmp_path):
    out_dir = tmp_path / "ablation-smoke"
    # Keep unit test fast (~5s) by passing the MMU-new subset matching S01/S02 while exercising all 6 groups.
    mmu_docs = [
        d
        for d in build_corpus()
        if d.knowledge_model == "MMU" and d.knowledge_version == "docs-731cf8f46ab4"
    ]
    first = await run_ablation(
        out_dir=out_dir,
        groups=["G1", "G2", "G3", "G4", "G4_chat", "G5"],
        offline=True,
        storage="sqlite",
        max_questions=2,
        stability_repeats=1,
        docs_override=mmu_docs,
    )
    assert first["status"] == "completed"
    assert (out_dir / "resources.json").exists()
    assert (out_dir / "corpus_manifest.json").exists()
    assert (out_dir / "metrics.json").exists()
    assert (out_dir / "REPORT.md").exists()
    assert (out_dir / "review_checklist.md").exists()

    rows = [
        json.loads(line)
        for line in (out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows) == 12  # 6 groups * 2 questions
    g4_rows = [r for r in rows if r["group"] == "G4"]
    assert all(r["usage"]["rerank_calls"] >= 1 for r in g4_rows)
    assert all(r["http_status"] == 200 for r in rows)

    metrics = first["metrics"]
    for gid in ("G1", "G2", "G3", "G4", "G4_chat", "G5"):
        assert metrics["groups"][gid]["overall"]["governance"]["cross_scope_contamination_rate"] == 0.0
        assert metrics["groups"][gid]["overall"]["quality"]["human_atomic_rubric_rate"] is None

    # Resume run must skip already-completed (group, question_id, run_index) entries
    second = await run_ablation(
        out_dir=out_dir,
        groups=["G1", "G2", "G3", "G4", "G4_chat", "G5"],
        offline=True,
        storage="sqlite",
        max_questions=2,
        stability_repeats=1,
        docs_override=mmu_docs,
    )
    assert second["status"] == "completed"
    rows_after = [
        json.loads(line)
        for line in (out_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(rows_after) == 12

    # Simulate checking every atomic rubric checkbox and importing review
    checklist_text = (out_dir / "review_checklist.md").read_text(encoding="utf-8")
    checked_text = checklist_text.replace("- [ ] ", "- [x] ")
    parsed = parse_review_checklist(checked_text)
    assert len(parsed) == 12
    suite = load_benchmark()
    meta = json.loads((out_dir / "run_meta.json").read_text(encoding="utf-8"))
    refreshed = save_outputs(out_dir, rows_after, suite, meta, human_reviews=parsed)
    for gid in ("G1", "G2", "G3", "G4", "G4_chat", "G5"):
        assert refreshed["groups"][gid]["overall"]["quality"]["human_atomic_rubric_rate"] == 1.0
        assert refreshed["groups"][gid]["overall"]["quality"]["human_citation_faithfulness"] == 1.0
