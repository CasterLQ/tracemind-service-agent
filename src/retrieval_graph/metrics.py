"""Collect bounded, content-free metrics and publish single-process snapshots."""

import asyncio
import json
import logging
import math
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from time import time
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from redis.asyncio import Redis

if TYPE_CHECKING:
    from retrieval_graph.settings import Settings

active_metrics: ContextVar["Metrics | None"] = ContextVar(
    "tracemind_metrics", default=None
)
logger = logging.getLogger("tracemind")
ROUTES = frozenset(
    {
        "/",
        "/legacy",
        "/health",
        "/docs",
        "/openapi.json",
        "/assets/{asset}",
        "/api/chat",
        "/api/support/runs",
        "/api/support/runs/{run_id}",
        "/api/support/runs/{run_id}/reply",
        "/api/support/actions/{action_id}/confirm",
        "/api/support/actions/{action_id}/cancel",
        "/api/support/tickets/{ticket_id}",
        "/api/chat/stream",
        "/api/documents",
        "/api/documents/{document_id}",
        "/api/document-jobs",
        "/api/document-jobs/{job_id}",
        "/api/document-jobs/{job_id}/retry",
        "/api/conversations",
        "/api/conversations/{thread_id}",
        "/api/conversations/{thread_id}/messages",
        "/api/conversations/{thread_id}/turns/{turn_id}",
        "/api/conversations/{thread_id}/turns/{turn_id}/citations/{chunk_id}",
        "/api/conversations/{thread}/turns/{turn}/events",
        "/api/memories",
        "/api/memories/settings",
        "/api/memories/{memory_id}",
    }
)


class Metrics:
    """Own one registry; never register collectors globally or label source text."""

    def __init__(self, enabled: bool, component: str) -> None:
        """Limit component identity to API or the current single worker child."""
        if component not in {"api", "worker", "query-api", "knowledge-api", "dispatcher"}:
            raise ValueError("Unknown metric component")
        self.enabled, self.component = enabled, component
        self.instance = uuid4().hex
        self.registry = CollectorRegistry()
        self.support_runs = Counter("tracemind_support_runs", "Completed support reasoning runs", ["component", "outcome"], registry=self.registry)
        self.support_seconds = Histogram("tracemind_support_run_seconds", "Support active execution duration", ["component"], registry=self.registry)
        self.publisher: asyncio.Task[None] | None = None
        self.requests = Counter(
            "tracemind_http_requests",
            "Completed HTTP requests",
            ["component", "method", "route", "status"],
            registry=self.registry,
        )
        self.http_time = Histogram(
            "tracemind_http_request_seconds",
            "HTTP request duration including SSE stream lifetime",
            ["component", "method", "route"],
            buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 180),
            registry=self.registry,
        )
        self.attempts = Counter(
            "tracemind_model_attempts",
            "Actual provider HTTP attempts",
            ["component", "kind"],
            registry=self.registry,
        )
        self.calls = Counter(
            "tracemind_model_calls",
            "Provider adapter calls by HTTP result",
            ["component", "kind", "result"],
            registry=self.registry,
        )
        self.call_time = Histogram(
            "tracemind_model_calls_seconds",
            "Provider adapter duration including retries",
            ["component", "kind"],
            buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60, 120),
            registry=self.registry,
        )
        self.tokens = Counter(
            "tracemind_tokens",
            "Known provider-reported tokens only",
            ["component", "kind", "direction"],
            registry=self.registry,
        )
        self.missing = Counter(
            "tracemind_usage_missing",
            "Calls with unknown token usage",
            ["component", "kind", "direction"],
            registry=self.registry,
        )
        self.ingests = Counter(
            "tracemind_ingest_executions",
            "Ingestion job execution outcomes",
            ["component", "result"],
            registry=self.registry,
        )
        self.ingest_time = Histogram(
            "tracemind_ingest_execution_seconds",
            "Ingestion job execution duration",
            ["component", "result"],
            buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 180, 300),
            registry=self.registry,
        )

    @contextmanager
    def activate(self) -> Iterator[None]:
        """Attach only to this execution context, including async child tasks."""
        token = active_metrics.set(self if self.enabled else None)
        try:
            yield
        finally:
            active_metrics.reset(token)

    def http(self, method: str, route: str, status: int, seconds: float) -> None:
        """Use whitelisted route templates rather than client URL paths."""
        if not self.enabled:
            return
        method = (
            method
            if method in {"GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"}
            else "OTHER"
        )
        route = route if route in ROUTES else "unmatched"
        code = str(status) if 100 <= status <= 599 else "500"
        self.requests.labels(self.component, method, route, code).inc()
        self.http_time.labels(self.component, method, route).observe(max(0, seconds))

    def _usage(self, kind: str, direction: str, value: Any) -> None:
        if type(value) is int and value >= 0:
            self.tokens.labels(self.component, kind, direction).inc(value)
        else:
            self.missing.labels(self.component, kind, direction).inc()

    def observe(self, name: str, fields: dict[str, Any]) -> None:
        """Translate only known event names and fixed enums to metrics."""
        if not self.enabled:
            return
        kind = fields.get("kind")
        if name == "model_attempt" and kind in {"chat", "embedding"}:
            self.attempts.labels(self.component, kind).inc()
        elif name == "model_call" and kind in {"chat", "embedding"}:
            self.calls.labels(
                self.component,
                kind,
                "success" if fields.get("http_success") is True else "failure",
            ).inc()
            value = fields.get("latency_ms")
            if (
                isinstance(value, (float, int))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value >= 0
            ):
                self.call_time.labels(self.component, kind).observe(value / 1000)
        elif name == "chat_stage_finished":
            self._usage("chat", "input", fields.get("tokens_in"))
            self._usage("chat", "output", fields.get("tokens_out"))
        elif name == "embedding_usage":
            self._usage("embedding", "input", fields.get("tokens_in"))
        elif name in {"ingest_job_finished", "processing_finished"} and fields.get("status") in {
            "completed",
            "failed",
        }:
            result = fields["status"]
            self.ingests.labels(self.component, result).inc()
            value = fields.get("latency_ms")
            if (
                isinstance(value, (float, int))
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value >= 0
            ):
                self.ingest_time.labels(self.component, result).observe(value / 1000)

    def render(self) -> bytes:
        """Export this private registry only."""
        return generate_latest(self.registry)

    def snapshot(self) -> bytes:
        """Include publication time and ownership outside Prometheus labels."""
        return json.dumps(
            {
                "version": 1,
                "component": self.component,
                "instance": self.instance,
                "published_at": time(),
                "text": self.render().decode(),
            }
        ).encode()

    async def publish_once(self, settings: "Settings", *, ttl: int = 45) -> None:
        """Never propagate optional metrics transport failures into business work."""
        client = Redis.from_url(
            settings.require_redis(), socket_connect_timeout=1, socket_timeout=1
        )
        try:
            async with asyncio.timeout(2):
                await client.set(
                    settings.metrics_redis_prefix + self.component,
                    self.snapshot(),
                    ex=ttl,
                )
        except Exception:
            logger.warning("metrics_snapshot_unavailable")
        finally:
            await client.aclose()

    def start(self, settings: "Settings") -> None:
        """Publish API snapshots even when no requests arrive."""
        if self.enabled and self.publisher is None:
            self.publisher = asyncio.create_task(self._loop(settings))

    async def _loop(self, settings: "Settings") -> None:
        while True:
            await self.publish_once(settings)
            await asyncio.sleep(10)

    async def close(self) -> None:
        """Let the bounded TTL expire the last snapshot after shutdown."""
        if self.publisher is not None:
            self.publisher.cancel()
            with suppress(asyncio.CancelledError):
                await self.publisher


def record_event(name: str, fields: dict[str, Any]) -> None:
    """Keep instrumentation best-effort at the existing event boundary."""
    active = active_metrics.get()
    if active is not None:
        try:
            active.observe(name, fields)
        except Exception:
            logger.warning("metrics_observation_unavailable")
