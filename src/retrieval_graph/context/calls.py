"""Per-request chat accounting isolated from concurrent requests."""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class CallBudget:
    """Count logical calls, including failed calls and optional stages."""

    limit: int
    calls: int = 0
    tokens_in: int | None = 0
    tokens_out: int | None = 0
    reports: list[dict[str, Any]] = field(default_factory=list)


current_budget: ContextVar[CallBudget | None] = ContextVar(
    "tracemind_call_budget", default=None
)
action_deadline: ContextVar[float | None] = ContextVar(
    "tracemind_action_deadline", default=None
)
attempt_reserver: ContextVar[Callable[[str], Awaitable[None]] | None] = ContextVar(
    "tracemind_attempt_reserver", default=None
)
