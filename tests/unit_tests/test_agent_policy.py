"""Pin the small set of durable planning invariants."""

from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import ValidationError

from retrieval_graph.agent_policy import AdaptivePlan, ready_objectives, validate_plan
from retrieval_graph.storage.models import TurnRow, utcnow


def test_plan_dependencies_are_bounded_and_acyclic():
    plan = AdaptivePlan.model_validate(
        {
            "objectives": [
                {"id": "a", "question": "service backup"},
                {"id": "b", "question": "recovery time", "depends_on": ["a"]},
            ]
        }
    )
    assert [o.id for o in ready_objectives(validate_plan(plan))] == ["a"]
    for dependencies in (["b"], ["missing"]):
        plan.objectives[0].depends_on = dependencies
        with pytest.raises(ValueError):
            validate_plan(plan)
    with pytest.raises(ValidationError):
        AdaptivePlan.model_validate(
            {"objectives": [{"id": str(i), "question": "x"} for i in range(4)]}
        )


@pytest.mark.anyio
async def test_resume_keeps_original_policy(runtime):
    runtime.settings.agent_policy = "adaptive"
    key = uuid4().hex
    claim = await runtime.conversations.claim_turn(
        "alice", None, key, "hash", "question"
    )
    assert claim.execution_policy == "adaptive-v1"
    runtime.settings.agent_policy = "legacy"
    async with runtime.metadata.session() as session:
        row = await session.get(TurnRow, claim.turn_id)
        row.lease_until = utcnow() - timedelta(seconds=1)
    resumed = await runtime.conversations.claim_turn(
        "alice", None, key, "hash", "question"
    )
    assert resumed.resumed and resumed.execution_policy == "adaptive-v1"
