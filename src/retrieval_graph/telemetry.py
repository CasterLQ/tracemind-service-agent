"""JSON events containing identifiers, timings and usage, never source content."""

import json
import logging
from contextvars import ContextVar
from typing import Any

from retrieval_graph.observability import current_trace_id

trace_id_var: ContextVar[str | None] = ContextVar("tracemind_trace", default=None)
logger = logging.getLogger("tracemind")


def configure_logging() -> None:
    """Configure only the project logger, leaving third-party logging alone."""
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def event(name: str, **fields: Any) -> None:
    """Emit fields deliberately selected at the caller's safe boundary."""
    from retrieval_graph.metrics import record_event

    record_event(name, fields)
    logger.info(
        json.dumps(
            {"event": name, "trace_id": trace_id_var.get(), "otel_trace_id": current_trace_id(), **fields},
            ensure_ascii=True,
            separators=(",", ":"),
        )
    )
