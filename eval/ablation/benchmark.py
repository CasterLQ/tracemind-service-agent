"""Schema, loader, and strict corpus validator for tracemind-bench-v1."""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from eval.ablation.corpus import CorpusDocument

BENCHMARK_PATH = Path(__file__).resolve().parent / "tracemind_bench_v1.json"


class RubricItem(BaseModel):
    """One atomic binary verification criterion for a benchmark question."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    description: str = Field(min_length=2)


class BenchmarkQuestion(BaseModel):
    """One frozen question with scope, required sources, anchors, and rubric."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[SMGN]\d{2}$")
    category: Literal["S", "M", "G", "N"]
    knowledge_model: str = Field(min_length=1)
    knowledge_version: str = Field(min_length=1)
    question: str = Field(min_length=5)
    expected_outcome: Literal["answered", "refused"]
    required_sources: list[str]
    anchor_checks: dict[str, list[str]]
    forbidden_in_scope: list[str]
    atomic_rubric: list[RubricItem] = Field(min_length=1)
    is_stability_sample: bool = False


class BenchmarkSuite(BaseModel):
    """Frozen collection of benchmark questions with SHA256 integrity helper."""

    model_config = ConfigDict(extra="forbid")
    benchmark_id: str
    description: str
    categories: dict[str, str]
    questions: list[BenchmarkQuestion]

    def digest(self) -> str:
        """Compute deterministic SHA256 over the canonical benchmark JSON."""
        canonical = json.dumps(
            self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True
        )
        return sha256(canonical.encode("utf-8")).hexdigest()


def load_benchmark(path: Path = BENCHMARK_PATH) -> BenchmarkSuite:
    """Load and schema-validate the frozen benchmark JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    return BenchmarkSuite.model_validate(raw)


def validate_benchmark_against_corpus(
    suite: BenchmarkSuite, docs: list[CorpusDocument]
) -> dict[str, object]:
    """Verify every anchor exists in scope and every forbidden string is absent in scope."""
    by_name = {d.filename: d for d in docs}
    by_scope: dict[tuple[str, str], list[CorpusDocument]] = {}
    for doc in docs:
        by_scope.setdefault((doc.knowledge_model, doc.knowledge_version), []).append(doc)

    seen_ids: set[str] = set()
    counts: Counter[str] = Counter()
    stability_count = 0

    for q in suite.questions:
        if q.id in seen_ids:
            raise ValueError(f"Duplicate question id: {q.id}")
        seen_ids.add(q.id)
        if q.id[0] != q.category:
            raise ValueError(f"Question id {q.id} does not match category {q.category}")
        counts[q.category] += 1
        if q.is_stability_sample:
            stability_count += 1

        scope = (q.knowledge_model, q.knowledge_version)
        if scope not in by_scope:
            raise ValueError(f"{q.id}: unknown corpus scope {scope}")
        scope_text = "\n".join(d.content for d in by_scope[scope])

        if q.expected_outcome == "answered" and not q.required_sources:
            raise ValueError(f"{q.id}: answered question must specify required_sources")
        if q.expected_outcome == "refused" and q.required_sources:
            raise ValueError(f"{q.id}: refused question must have empty required_sources")

        for filename in q.required_sources:
            if filename not in by_name:
                raise ValueError(f"{q.id}: missing required source {filename}")
            doc = by_name[filename]
            if (doc.knowledge_model, doc.knowledge_version) != scope:
                raise ValueError(
                    f"{q.id}: required source {filename} belongs to "
                    f"{(doc.knowledge_model, doc.knowledge_version)}, not {scope}"
                )

        for filename, anchors in q.anchor_checks.items():
            if filename not in by_name:
                raise ValueError(f"{q.id}: anchor file {filename} missing")
            doc = by_name[filename]
            if (doc.knowledge_model, doc.knowledge_version) != scope:
                raise ValueError(f"{q.id}: anchor file {filename} out of scope {scope}")
            for anchor in anchors:
                if anchor not in doc.content:
                    raise ValueError(
                        f"{q.id}: anchor {anchor!r} not found verbatim in {filename}"
                    )

        for forbidden in q.forbidden_in_scope:
            if forbidden.lower() in scope_text.lower():
                raise ValueError(
                    f"{q.id}: forbidden string {forbidden!r} unexpectedly present in scope {scope}"
                )

    return {
        "benchmark_id": suite.benchmark_id,
        "dataset_sha256": suite.digest(),
        "total_questions": len(suite.questions),
        "by_category": dict(counts),
        "stability_samples": stability_count,
    }
