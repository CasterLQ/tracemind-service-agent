"""Keep protocol accounting separate from unreviewed semantic scores."""

from eval.agentic_data import summarize_records


def test_failures_and_skips_stay_in_denominator():
    records = [
        {
            "status": "completed",
            "contract_match": True,
            "tokens_in": 3,
            "tokens_out": 2,
        },
        {
            "status": "failed",
            "contract_match": False,
            "tokens_in": None,
            "tokens_out": None,
        },
        {
            "status": "skipped",
            "contract_match": False,
            "tokens_in": None,
            "tokens_out": None,
        },
    ]
    report = summarize_records(records)
    assert report["total"] == 3 and report["completed"] == 1
    assert report["contract_match_rate"] == 1 / 3
    assert report["semantic_citation_support"] is None


def test_unknown_usage_stays_null():
    report = summarize_records(
        [
            {
                "status": "completed",
                "contract_match": False,
                "tokens_in": None,
                "tokens_out": 2,
            }
        ]
    )
    assert report["tokens_in"] is None and report["tokens_out"] == 2
    assert (
        report["correct_refusal_rate"] is None
        and report["correct_clarification_rate"] is None
    )
