"""Fail closed on stale source hashes, splitter changes or missing human review."""

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.documents import Document

from eval.models import Case, SourceRef, digest_json
from eval.prepare import CHUNKING, PROTOCOL_VERSION, corpus_index
from retrieval_graph.settings import Settings


@dataclass
class Bundle:
    """Freeze validated questions and exact local chunks before any paid work."""

    path: Path
    cases: list[Case]
    manifest: dict[str, Any]
    chunks: dict[str, Document]


def human_metadata(by: str | None, at: datetime | None) -> bool:
    """Check declared human attribution; a schema cannot prove a person's identity."""
    return bool(
        by
        and by.strip()
        and not re.search(
            r"codex|assistant|chatgpt|gpt-|\bbot\b|\bai\b|模型|自动", by, re.I
        )
        and at
        and at.tzinfo is not None
        and at <= datetime.now(UTC)
    )


def load_dataset(
    path: Path, *, require_human: bool = False, settings: Settings | None = None
) -> Bundle:
    """Validate all annotations without fixing their labels or calling suppliers."""
    path = path.resolve()
    cases = [
        Case.model_validate_json(line)
        for line in path.read_text(encoding="utf-8-sig").splitlines()
        if line.strip()
    ]
    if (
        len(cases) != 50
        or len({c.id for c in cases}) != 50
        or Counter(c.category for c in cases)
        != {"single_hop": 20, "multi_hop": 10, "ambiguous": 10, "no_answer": 10}
    ):
        raise ValueError("DATASET_BALANCE: require unique 20/10/10/10 questions")
    manifest = json.loads(
        (path.parent / "corpus_manifest.json").read_text(encoding="utf-8")
    )
    if (
        manifest.get("protocol_version") != PROTOCOL_VERSION
        or manifest.get("chunking") != CHUNKING
    ):
        raise ValueError("SPLITTER_CHANGED: unsupported frozen manifest")
    options: dict[str, Any] = {"_env_file": None, **CHUNKING}
    active = settings or Settings(**options)
    if any(getattr(active, k) != v for k, v in CHUNKING.items()):
        raise ValueError(
            "SPLITTER_CHANGED: configuration must match human source labels"
        )
    refs, chunks = corpus_index(path.parent, active)
    expected = {SourceRef.model_validate(r).identity() for r in manifest["sources"]}
    if set(refs) != expected:
        raise ValueError(
            "SOURCE_CHANGED: file, page or exact chunk hash no longer matches"
        )
    if manifest.get("case_content_sha256") != digest_json(
        [c.content_hash() for c in cases]
    ):
        raise ValueError(
            "CASE_SET_CHANGED: refresh the review document and re-review amended annotations"
        )
    for case in cases:
        ids = [r.identity() for r in case.relevant_sources]
        if len(ids) != len(set(ids)) or any(i not in refs for i in ids):
            raise ValueError("GOLD_SOURCE_MISMATCH: do not silently repair gold")
        behavior = (
            "refuse"
            if case.category == "no_answer"
            else "clarify"
            if case.category == "ambiguous"
            else "answer"
        )
        if case.expected_behavior != behavior or (case.category == "no_answer") != (
            not ids
        ):
            raise ValueError("GOLD_BEHAVIOR_MISMATCH")
        if (
            case.category == "multi_hop"
            and len({r.path for r in case.relevant_sources}) < 2
        ):
            raise ValueError("MULTI_HOP_REQUIRES_MULTIPLE_SOURCES")
        if case.review_status == "human_approved" and (
            not human_metadata(case.reviewed_by, case.reviewed_at)
            or case.reviewed_content_sha256 != case.content_hash()
        ):
            raise ValueError(
                "HUMAN_REVIEW_INVALID: attribution or approval content hash is stale"
            )
    if require_human and any(c.review_status != "human_approved" for c in cases):
        raise ValueError(
            "HUMAN_REVIEW_REQUIRED: 50 draft questions are not reviewed gold"
        )
    return Bundle(path, cases, manifest, chunks)


def main() -> None:
    """Report safe validation status; never change labels as a side effect."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("eval/dataset.jsonl"))
    parser.add_argument("--require-human-review", action="store_true")
    args = parser.parse_args()
    try:
        bundle = load_dataset(args.dataset, require_human=args.require_human_review)
    except (ValueError, OSError, KeyError):
        parser.exit(
            1,
            "Dataset invalid or human review incomplete; run validation locally and inspect annotations.\n",
        )
    print(  # noqa: T201
        json.dumps(
            {
                "status": "valid",
                "questions": len(bundle.cases),
                "human_approved": sum(
                    c.review_status == "human_approved" for c in bundle.cases
                ),
                "synthetic_only": bundle.manifest["synthetic_only"],
            }
        )
    )  # noqa: T201


if __name__ == "__main__":
    main()
