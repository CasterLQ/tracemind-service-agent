"""Load source-bound synthetic cases and report honest execution accounting."""

import hashlib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from eval.models import digest_json


class Source(BaseModel):
    """Bind one synthetic text asset to its bytes."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z0-9_-]+\.txt$")
    text: str = Field(min_length=1, max_length=2000)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class AgenticCase(BaseModel):
    """Keep draft expectations explicitly distinct from human-reviewed gold."""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[A-Z][0-9]{2}$")
    category: Literal[
        "single", "two_hop", "rewrite", "ambiguous", "conflict", "no_answer"
    ]
    question: str = Field(min_length=1, max_length=1000)
    sources: list[Source] = Field(max_length=3)
    expected_outcome: str
    expected_terms: list[str] = Field(max_length=5)
    expected_sources: list[str] = Field(max_length=3)
    review_status: Literal["draft"] = "draft"
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


def load_cases(path: Path) -> list[AgenticCase]:
    """Reject mutated sources, expectations, duplicate IDs or conflicting assets."""
    return parse_cases(path.read_bytes())


def parse_cases(raw: bytes) -> list[AgenticCase]:
    """Validate the exact frozen byte snapshot that the report will fingerprint."""
    cases = [
        AgenticCase.model_validate_json(line)
        for line in raw.decode("utf-8").splitlines()
        if line.strip()
    ]
    if not cases or len({c.id for c in cases}) != len(cases):
        raise ValueError("Empty or duplicate cases")
    sources: dict[str, str] = {}
    for case in cases:
        if (
            digest_json(case.model_dump(exclude={"content_sha256"}))
            != case.content_sha256
        ):
            raise ValueError("Case hash changed")
        for source in case.sources:
            if hashlib.sha256(source.text.encode()).hexdigest() != source.sha256:
                raise ValueError("Source hash changed")
            if source.name in sources and sources[source.name] != source.sha256:
                raise ValueError("Conflicting source name")
            sources[source.name] = source.sha256
        if not set(case.expected_sources) <= {s.name for s in case.sources}:
            raise ValueError("Unknown expected source")
    return cases


def summarize_records(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep failed/skipped samples and unknown usage in the reported totals."""
    total = len(records)
    result: dict[str, Any] = {
        "total": total,
        "completed": sum(r["status"] == "completed" for r in records),
        "failed": sum(r["status"] == "failed" for r in records),
        "skipped": sum(r["status"] == "skipped" for r in records),
        "contract_match_rate": sum(
            r["status"] == "completed" and r.get("contract_match") is True
            for r in records
        )
        / total
        if total
        else None,
        "semantic_citation_support": None,
        "correct_refusal_rate": None,
        "correct_clarification_rate": None,
        "expectations": "draft synthetic labels; contract matches are mechanical, not human semantic accuracy",
    }
    for key in ("tokens_in", "tokens_out"):
        result[key] = (
            sum(r[key] for r in records)
            if records and all(type(r.get(key)) is int for r in records)
            else None
        )
    times = sorted(
        float(r["latency_ms"]) for r in records if r.get("latency_ms") is not None
    )
    result["latency_ms"] = {
        "p50": times[(len(times) - 1) // 2] if times else None,
        "p95": times[max(0, (len(times) * 95 + 99) // 100 - 1)] if times else None,
    }
    return result
