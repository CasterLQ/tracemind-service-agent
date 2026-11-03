"""Collect optional evaluation-only response metadata without prompts or credentials."""

from contextvars import ContextVar
from typing import Any

current_observations: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "tracemind_provider_observations", default=None
)
