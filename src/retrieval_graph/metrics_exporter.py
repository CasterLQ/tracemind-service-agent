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

from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import IngestJobRow, utcnow
from retrieval_graph.storage.sql import MetadataStore

STATUSES = ("queued", "running", "completed", "failed", "expired")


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
    if raw is None or len(raw) > 262144:
        return [], 0
    try:
        body = json.loads(raw)
        stamp = body["published_at"]
        maximum = 45 if component == "api" else 604800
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
                sample.labels.get("component") != component for sample in family.samples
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
            counts = {status: count for status, count in rows}
            for status in STATUSES:
                self.jobs.labels(status).set(counts.get(status, 0))
            self.wait.set(
                max(0, (utcnow() - oldest).total_seconds())
                if isinstance(oldest, datetime)
                else 0
            )
            self.sql_seen.set(time())
            self.dependencies.labels("mysql").set(1)
        except Exception:
            self.dependencies.labels("mysql").set(0)

    async def _redis(self) -> None:
        try:
            async with asyncio.timeout(5):
                await self.redis.ping()
                prefix = self.settings.metrics_redis_prefix
                api, worker, heartbeat = await asyncio.gather(
                    *(
                        self.redis.get(prefix + name)
                        for name in ["api", "worker", "worker_heartbeat"]
                    )
                )
                queue_key = (
                    self.settings.ingest_redis_prefix + self.settings.ingest_delivery_queue
                )
                counts = await asyncio.gather(
                    *(
                        self.redis.llen(queue_key + suffix)
                        for suffix in ["", "\x06\x163", "\x06\x166", "\x06\x169"]
                    )
                )
            grouped: dict[str, Metric] = {}
            for component, raw in [("api", api), ("worker", worker)]:
                families, stamp = parse_snapshot(raw, component)
                self.components.labels(component).set(
                    bool(stamp) if component == "api" else bool(heartbeat)
                )
                self.published.labels(component).set(stamp)
                for family in families:
                    if family.name in grouped:
                        grouped[family.name].samples.extend(family.samples)
                    else:
                        grouped[family.name] = family
            self.snapshots.families = tuple(grouped.values())
            self.queue.set(sum(counts))
            self.dependencies.labels("redis").set(1)
        except Exception:
            self.dependencies.labels("redis").set(0)
            self.components.labels("api").set(0)
            self.components.labels("worker").set(0)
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
