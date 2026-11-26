"""Keep live dependencies out of persisted graph configuration and state."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from retrieval_graph.context.calls import CallBudget
from retrieval_graph.search.models import SearchMode
from retrieval_graph.storage.conversations import TurnClaim

if TYPE_CHECKING:
    from retrieval_graph.online.query import QueryService


@dataclass
class GraphContext:
    """Rebuild trusted execution dependencies for each attempt or resumed turn."""

    runtime: "QueryService"
    user_id: str
    mode: SearchMode
    budget: CallBudget
    deadline: float
    turn: TurnClaim | None = None
    memories: list[dict[str, Any]] = field(default_factory=list)
    memory_active: bool = False


current_execution: ContextVar[GraphContext | None] = ContextVar(
    "tracemind_execution", default=None
)
