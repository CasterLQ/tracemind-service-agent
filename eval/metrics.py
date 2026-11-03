"""Compute evidence-bounded retrieval, latency, usage and human semantic metrics."""

from math import floor
from typing import Any


def retrieval_scores(
    retrieved: list[str], relevant: list[str], status: str
) -> tuple[float | None, float | None]:
    """Deduplicate before top five; exclude empty gold and unattempted samples."""
    gold = set(relevant)
    if status == "not_run" or not gold:
        return None, None
    if status != "success":
        return 0.0, 0.0
    selected = list(dict.fromkeys(retrieved))[:5]
    return len(gold.intersection(selected)) / len(gold), next(
        (1 / rank for rank, item in enumerate(selected, 1) if item in gold), 0.0
    )


def percentile(values: list[float], p: float) -> float | None:
    """Use linear interpolation at p*(n-1), preserving failed-attempt durations."""
    if not 0 <= p <= 1:
        raise ValueError("percentile out of range")
    if not values:
        return None
    ordered = sorted(values)
    position = p * (len(ordered) - 1)
    low = floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def usage_summary(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep incomplete totals null and report the known partial sums separately."""
    result: dict[str, Any] = {"http_attempts": len(observations)}
    for name in ("tokens_in", "tokens_out"):
        values = [o.get(name) for o in observations]
        missing = sum(type(v) is not int or v < 0 for v in values)
        known = sum(
            v
            for v in values
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0
        )
        result[name] = None if missing else known
        result[name + "_known_sum"] = known
        result[name + "_missing"] = missing
    return result


def semantic_scores(
    rows: list[dict[str, Any]], reviews: list[dict[str, Any]]
) -> dict[str, Any]:
    """Publish semantic rates only when every applicable attempted sample is reviewed."""
    by_id = {
        r["sample_id"]: r for r in reviews if r["review_status"] == "human_approved"
    }
    attempted = [r for r in rows if r["status"] != "not_run"]
    result: dict[str, Any] = {
        "reviewed_samples": sum(r["sample_id"] in by_id for r in attempted),
        "citation_coverage": None,
        "correct_refusal_rate": None,
        "correct_clarification_rate": None,
    }
    for category, field, metric in (
        ("no_answer", "correct_refusal", "correct_refusal_rate"),
        ("ambiguous", "correct_clarification", "correct_clarification_rate"),
    ):
        targets = [r for r in attempted if r["category"] == category]
        if targets and all(
            r["sample_id"] in by_id and type(by_id[r["sample_id"]].get(field)) is bool
            for r in targets
        ):
            result[metric] = sum(
                by_id[r["sample_id"]][field] and r["status"] == "success"
                for r in targets
            ) / len(targets)
    targets = [r for r in attempted if r["category"] in {"single_hop", "multi_hop"}]
    if targets and all(r["sample_id"] in by_id for r in targets):
        claims = [c for r in targets for c in by_id[r["sample_id"]].get("claims", [])]
        if claims:
            result["citation_coverage"] = sum(
                c["supported_by_citation"] for c in claims
            ) / len(claims)
    return result


def _mean(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def _mode(rows: list[dict[str, Any]], reviews: list[dict[str, Any]]) -> dict[str, Any]:
    attempted = [r for r in rows if r["status"] != "not_run"]
    scores = [
        retrieval_scores(r["retrieved_ids"], r["gold_ids"], r["search_status"])
        for r in attempted
    ]
    total = len(attempted)
    references = [c for r in attempted for c in r.get("citations", [])]
    fallback = [
        r
        for r in attempted
        if r.get("fallback_reasons")
        or r["mode"] == "hybrid_rerank"
        and not r.get("rerank_complete", r.get("effective_mode") == "hybrid_rerank")
    ]
    refusal = [r for r in attempted if r["category"] == "no_answer"]
    reasons = {
        "no_evidence",
        "insufficient_evidence",
        "context_no_evidence",
        "invalid_or_stale_citation",
    }
    result = {
        "planned": len(rows),
        "attempted": total,
        "success": sum(r["status"] == "success" for r in attempted),
        "failed": sum(r["status"] == "failed" for r in attempted),
        "not_run": len(rows) - total,
        "failure_rate": sum(r["status"] == "failed" for r in attempted) / total
        if total
        else None,
        "search_failure_rate": sum(r["search_status"] == "failed" for r in attempted)
        / sum(r["search_status"] != "not_run" for r in attempted)
        if any(r["search_status"] != "not_run" for r in attempted)
        else None,
        "recall_at_5": _mean([s[0] for s in scores]),
        "mrr_at_5": _mean([s[1] for s in scores]),
        "retrieval_gold_samples": sum(bool(r["gold_ids"]) for r in attempted),
        "fallback_rate": len(fallback) / total if total else None,
        "citation_validity": sum(c.get("valid", False) for c in references)
        / len(references)
        if references
        else None,
        "citation_count": len(references),
        "samples_with_citations": sum(bool(r.get("citations")) for r in attempted),
        "no_answer_refusal_reason_proxy": sum(
            r.get("reason") in reasons and r["status"] == "success" for r in refusal
        )
        / len(refusal)
        if refusal
        else None,
    }
    result["latency_ms"] = {}
    for stage in ("retrieval", "rerank", "answer", "total"):
        all_times = [
            r["timings_ms"][stage]
            for r in attempted
            if r.get("timings_ms", {}).get(stage) is not None
        ]
        success_times = [
            r["timings_ms"][stage]
            for r in attempted
            if r["status"] == "success"
            and r.get("timings_ms", {}).get(stage) is not None
        ]
        result["latency_ms"][stage] = {
            "all_attempts": {
                "n": len(all_times),
                "p50": percentile(all_times, 0.5),
                "p95": percentile(all_times, 0.95),
            },
            "successful_samples": {
                "n": len(success_times),
                "p50": percentile(success_times, 0.5),
                "p95": percentile(success_times, 0.95),
            },
        }
    result["usage"] = {
        kind: usage_summary(
            [o for r in attempted for o in r.get("usage", {}).get(kind, [])]
        )
        for kind in ("chat", "embedding")
    }
    for metric, value in semantic_scores(attempted, reviews).items():
        result[metric] = value
    return result


def summarize(
    rows: list[dict[str, Any]],
    modes: list[str],
    reviews: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Separate all attempted mode samples from a fair shared attempted subset."""
    # Older/minimal callers need no generated sample ID for automatic metrics.
    rows = [
        {**r, "sample_id": r.get("sample_id", r["id"] + ":" + r["mode"])} for r in rows
    ]
    attempts = [
        {r["id"] for r in rows if r["mode"] == mode and r["status"] != "not_run"}
        for mode in modes
    ]
    common = set.intersection(*attempts) if attempts else set()
    return {
        "scope": "complete"
        if all(r["status"] != "not_run" for r in rows)
        else "partial_temporary",
        "common_attempted_ids": sorted(common),
        "modes": {
            mode: _mode([r for r in rows if r["mode"] == mode], reviews or [])
            for mode in modes
        },
        "comparison": {
            mode: _mode(
                [r for r in rows if r["mode"] == mode and r["id"] in common],
                reviews or [],
            )
            for mode in modes
        },
        "by_category": {
            mode: {
                category: _mode(
                    [
                        r
                        for r in rows
                        if r["mode"] == mode and r["category"] == category
                    ],
                    reviews or [],
                )
                for category in ("single_hop", "multi_hop", "ambiguous", "no_answer")
            }
            for mode in modes
        },
    }
