"""Smoke-verify TraceMind's concurrency stress invariants (DB-level CAS, preemption, topology cache)."""

from pathlib import Path

import pytest

from eval.stress_drill import run_stress

pytestmark = pytest.mark.anyio


async def test_backend_concurrency_cas_preemption_and_topology_cache(tmp_path: Path):
    """Verify strict 1-winner CAS under concurrent claim/publish, 0-leak preemption, and cache speedup."""
    report = await run_stress(
        tmp_path / "stress-smoke",
        levels=[10],
        requests_per_level=30,
        claim_agents=20,
        publish_racers=10,
        preempt_threads=6,
    )

    b1 = report["bench1_graph_topology_cache"]
    assert b1["entities"] > 0 and b1["assertions"] > 0
    level = b1["levels"][0]
    assert level["cold_no_cache"]["errors"] == 0
    assert level["warm_lru_cache"]["errors"] == 0
    assert level["warm_lru_cache"]["qps"] > level["cold_no_cache"]["qps"]

    b2 = report["bench2_hitl_claim_race"]
    assert b2["winners"] == 1
    assert b2["clean_409_conflicts"] == 19
    assert b2["unexpected_errors"] == 0
    assert b2["claim_events_persisted"] == 1

    b3 = report["bench3_version_publish_cas_race"]
    assert b3["winners"] == 1
    assert b3["release_changed_409"] == 9
    assert b3["unexpected_errors"] == 0
    assert b3["release_rows_total"] == 2

    b4 = report["bench4_inflight_preemption_and_ratelimit"]
    assert b4["preempted_human_control"] == 6
    assert b4["ai_messages_leaked"] == 0
    assert b4["sse_preempted_events"] == 6
    assert b4["rate_limit_burst_50"] == {"allowed": 20, "429_API_RATE_LIMIT": 30}
