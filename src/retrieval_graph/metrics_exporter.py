"""Expose SQL task gauges and merged Redis metric snapshots on an internal port."""

import asyncio
import json
from datetime import datetime
from time import time
from typing import Any, Iterable

from prometheus_client import CollectorRegistry, Gauge, start_http_server
from prometheus_client.metrics_core import Metric
from prometheus_client.parser import text_string_to_metric_families
from redis.asyncio import Redis
from sqlalchemy import func, select

from retrieval_graph.metrics import ROUTES
from retrieval_graph.processing_health import heartbeat_fresh
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import IngestJobRow, utcnow
from retrieval_graph.storage.processing_models import ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore

STATUSES = ("queued", "running", "completed", "failed", "expired")
KINDS = ("preview", "build", "check", "graph_build")
COMPONENTS = ("api", "worker", "query-api", "knowledge-api", "dispatcher")
LABEL_VALUES = {
    "component": frozenset(COMPONENTS),
    "kind": frozenset({"chat", "embedding", *KINDS}),
    "result": frozenset({"success", "failure", "completed", "failed"}),
    "direction": frozenset({"input", "output"}),
    "method": frozenset({"GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "OTHER"}),
    "route": ROUTES | {"unmatched"},
    "status": frozenset(str(status) for status in range(100, 600)),
    "outcome": frozenset({"failed", "answered", "needs_input", "awaiting_confirmation", "other"}),
    "le": frozenset({"0.005", "0.01", "0.025", "0.05", "0.075", "0.1", "0.25", "0.5", "0.75", "1.0", "2.0", "2.5", "5.0", "7.5", "10.0", "15.0", "30.0", "60.0", "120.0", "180.0", "300.0", "+Inf"}),
}


class Snapshots:
    """Combine matching families instead of emitting duplicate HELP/TYPE lines."""

    def __init__(self) -> None:
        """Publish immutable tuples between the async poller and scrape thread."""
        self.families: tuple[Metric, ...] = ()

    def collect(self) -> Iterable[Metric]:
        """Return the latest complete merged snapshot."""
        return self.families


def parse_snapshot(
    raw: bytes | str | None, component: str
) -> tuple[list[Metric], float]:
    """Reject malformed, oversized or stale payloads without inventing live data."""
    if component not in COMPONENTS or raw is None or len(raw) > 262144:
        return [], 0
    try:
        body = json.loads(raw)
        stamp = body["published_at"]
        maximum = 604800 if component == "worker" else 45
        if (
            body.get("version") != 1
            or body.get("component") != component
            or type(stamp) not in {int, float}
            or not 0 <= time() - stamp <= maximum
        ):
            return [], 0
        families = list(text_string_to_metric_families(body["text"]))
        if len(families) > 80 or any(
            not family.name.startswith("tracemind_")
            or any(
                sample.labels.get("component") != component
                or any(key not in LABEL_VALUES or value not in LABEL_VALUES[key] for key, value in sample.labels.items())
                for sample in family.samples
            )
            for family in families
        ):
            return [], 0
        return families, float(stamp)
    except (ValueError, KeyError, TypeError):
        return [], 0


class Exporter:
    """Read project resources only; do not mutate queues or invoke suppliers."""

    def __init__(
        self,
        settings: Settings,
        *,
        metadata: MetadataStore | None = None,
        vectors: Any = None,
        redis: Any = None,
    ) -> None:
        """Allow explicit test dependencies without an implicit production fake."""
        self.settings = settings
        self.metadata = metadata or MetadataStore(settings)
        self.vectors = vectors or MilvusStore(settings)
        self.redis = redis or Redis.from_url(
            settings.require_redis(), socket_connect_timeout=2, socket_timeout=2
        )
        self.registry = CollectorRegistry()
        self.snapshots = Snapshots()
        self.registry.register(self.snapshots)
        self.dependencies = Gauge(
            "tracemind_dependency_up",
            "Last exporter dependency check",
            ["dependency"],
            registry=self.registry,
        )
        self.components = Gauge(
            "tracemind_component_up",
            "API snapshot / worker heartbeat currently present",
            ["component"],
            registry=self.registry,
        )
        self.processing_worker_up = Gauge(
            "tracemind_processing_worker_up",
            "V2 processing worker heartbeat currently fresh; independent of legacy worker",
            registry=self.registry,
        )
        self.published = Gauge(
            "tracemind_metrics_published_timestamp_seconds",
            "Last component metric publication time",
            ["component"],
            registry=self.registry,
        )
        self.jobs = Gauge(
            "tracemind_ingest_jobs",
            "Current SQL job records, not cumulative executions",
            ["status"],
            registry=self.registry,
        )
        self.wait = Gauge(
            "tracemind_ingest_oldest_queued_seconds",
            "Oldest queued job age at last SQL snapshot",
            registry=self.registry,
        )
        self.processing_jobs = Gauge(
            "tracemind_processing_jobs", "Current v2 SQL task records",
            ["kind", "status"], registry=self.registry,
        )
        self.processing_wait = Gauge(
            "tracemind_processing_oldest_queued_seconds", "Oldest queued v2 task age",
            ["kind"], registry=self.registry,
        )
        self.sql_seen = Gauge(
            "tracemind_jobs_snapshot_timestamp_seconds",
            "Last successful SQL task collection",
            registry=self.registry,
        )
        self.queue = Gauge(
            "tracemind_broker_queue_messages",
            "Messages in project queue including priority lanes",
            registry=self.registry,
        )
        self.processing_queue = Gauge(
            "tracemind_processing_broker_queue_messages",
            "Messages in the v2 processing queue including priority lanes",
            registry=self.registry,
        )
        self.scrape = Gauge(
            "tracemind_exporter_refresh_timestamp_seconds",
            "Last completed exporter refresh",
            registry=self.registry,
        )

    async def refresh(self) -> None:
        """Keep data source failures separate and never label exception strings."""
        await asyncio.gather(self._sql(), self._redis(), self._milvus())
        self.scrape.set(time())

    async def _sql(self) -> None:
        try:
            async with self.metadata.session() as session:
                rows = (
                    await session.execute(
                        select(IngestJobRow.status, func.count()).group_by(
                            IngestJobRow.status
                        )
                    )
                ).all()
                oldest = await session.scalar(
                    select(func.min(IngestJobRow.created_at)).where(
                        IngestJobRow.status == "queued"
                    )
                )
                processing_rows = (await session.execute(
                    select(ProcessingJobRow.kind, ProcessingJobRow.status, func.count())
                    .group_by(ProcessingJobRow.kind, ProcessingJobRow.status)
                )).all()
                processing_oldest = dict((await session.execute(
                    select(ProcessingJobRow.kind, func.min(ProcessingJobRow.created_at))
                    .where(ProcessingJobRow.status == "queued")
                    .group_by(ProcessingJobRow.kind)
                )).all())
            counts = {status: count for status, count in rows}
            for status in STATUSES:
                self.jobs.labels(status).set(counts.get(status, 0))
            self.wait.set(
                max(0, (utcnow() - oldest).total_seconds())
                if isinstance(oldest, datetime)
                else 0
            )
            processing_counts = {(kind, status): count for kind, status, count in processing_rows}
            for kind in KINDS:
                for status in STATUSES:
                    self.processing_jobs.labels(kind, status).set(processing_counts.get((kind, status), 0))
                created = processing_oldest.get(kind)
                self.processing_wait.labels(kind).set(
                    max(0, (utcnow() - created).total_seconds()) if isinstance(created, datetime) else 0
                )
            self.sql_seen.set(time())
            self.dependencies.labels("mysql").set(1)
        except Exception:
            self.dependencies.labels("mysql").set(0)
            for status in STATUSES:
                self.jobs.labels(status).set(float("nan"))
            self.wait.set(float("nan"))
            for kind in KINDS:
                for status in STATUSES:
                    self.processing_jobs.labels(kind, status).set(float("nan"))
                self.processing_wait.labels(kind).set(float("nan"))

    async def _redis(self) -> None:
        try:
            async with asyncio.timeout(5):
                await self.redis.ping()
                prefix = self.settings.metrics_redis_prefix
                values = await asyncio.gather(
                    *(
                        self.redis.get(prefix + name)
                        for name in (*COMPONENTS, "worker_heartbeat", "dispatcher_heartbeat", "processing_worker_heartbeat")
                    )
                )
                counts = await asyncio.gather(
                    *(
                        self.redis.llen(self.settings.ingest_redis_prefix + queue + suffix)
                        for queue in (self.settings.ingest_delivery_queue, self.settings.processing_queue, self.settings.processing_queue + ".graph-v1")
                        for suffix in ["", "\x06\x163", "\x06\x166", "\x06\x169"]
                    )
                )
            grouped: dict[str, Metric] = {}
            heartbeats = dict(zip(("worker", "dispatcher"), values[len(COMPONENTS):]))
            self.processing_worker_up.set(heartbeat_fresh(values[-1]))
            for component, raw in zip(COMPONENTS, values):
                families, stamp = parse_snapshot(raw, component)
                self.components.labels(component).set(
                    heartbeat_fresh(heartbeats[component]) if component in heartbeats else bool(stamp)
                )
                self.published.labels(component).set(stamp)
                for family in families:
                    if family.name in grouped:
                        grouped[family.name].samples.extend(family.samples)
                    else:
                        grouped[family.name] = family
            self.snapshots.families = tuple(grouped.values())
            self.queue.set(sum(counts[:4]))
            self.processing_queue.set(sum(counts[4:]))
            self.dependencies.labels("redis").set(1)
        except Exception:
            self.dependencies.labels("redis").set(0)
            self.processing_worker_up.set(0)
            for component in COMPONENTS:
                self.components.labels(component).set(0)
                self.published.labels(component).set(0)
            self.queue.set(float("nan"))
            self.processing_queue.set(float("nan"))
            self.snapshots.families = ()

    async def _milvus(self) -> None:
        try:
            await self.vectors.health()
            self.dependencies.labels("milvus").set(1)
        except Exception:
            self.dependencies.labels("milvus").set(0)

    async def close(self) -> None:
        """Close only owned exporter dependencies."""
        await self.redis.aclose()
        await self.metadata.close()
        await self.vectors.close()


async def serve() -> None:
    """Run inside the isolated metrics Compose network with bounded collection."""
    settings = Settings().model_copy(update={"call_timeout_seconds": 3})
    exporter = Exporter(settings)
    server, thread = start_http_server(9820, addr="0.0.0.0", registry=exporter.registry)
    try:
        while True:
            await exporter.refresh()
            await asyncio.sleep(10)
    finally:
        server.shutdown()
        thread.join(timeout=2)
        await exporter.close()


if __name__ == "__main__":
    asyncio.run(serve())
