"""Run SQL outbox scanning independently of both HTTP roles."""

import asyncio

from redis.asyncio import Redis

from retrieval_graph.metrics import Metrics
from retrieval_graph.offline.jobs import JobDispatcher
from retrieval_graph.processing_health import publish_heartbeat
from retrieval_graph.settings import Settings
from retrieval_graph.storage.processing import ProcessingJobs
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.telemetry import configure_logging, event


class ProcessingDispatcher(JobDispatcher):
    """Reuse bounded SQL reservations with a protocol-specific publication."""

    def publish(self, job: str) -> None:
        """Publish only the opaque ID to the isolated v2 queue."""
        self.broker.send_task("tracemind.processing.v2", args=[job], queue=self.settings.processing_queue, expires=600)


    async def dispatch_once(self) -> None:
        """Report failed publication so a failed sweep cannot renew liveness."""
        failed = False
        for job in await self.store.dispatch_candidates():
            try:
                if await self.store.protocol(job) == 3:
                    await asyncio.to_thread(self.broker.send_task, "tracemind.graph.v1", args=[job], queue=self.settings.processing_queue + ".graph-v1", expires=600)
                else:
                    await asyncio.to_thread(self.publish, job)
            except Exception:
                failed = True
                await self.store.publish_failed(job)
                event("processing_dispatch_failed", role="dispatcher", code="QUEUE_UNAVAILABLE")
        if failed:
            raise RuntimeError("QUEUE_UNAVAILABLE")

    async def dispatch_cleanup(self, metadata) -> None:
        """Replay SQL-hidden tombstones without coupling cleanup to HTTP uptime."""
        for document_id in await metadata.cleanup_candidates():
            await asyncio.to_thread(self.broker.send_task, "tracemind.cleanup.v2", args=[document_id], queue=self.settings.processing_queue, expires=600)
            await metadata.cleanup_dispatched(document_id)


async def sweep(dispatcher, redis, settings) -> None:
    """Renew liveness only after SQL sweep and Redis connectivity succeed."""
    async with asyncio.timeout(15):
        await dispatcher.dispatch_once()
        await publish_heartbeat(redis, settings, "dispatcher")


async def run(settings=None):
    """Run isolated sweeps with liveness independent of optional metrics."""
    settings = settings or Settings()
    configure_logging()
    metadata = MetadataStore(settings)
    dispatcher = ProcessingDispatcher(settings, ProcessingJobs(metadata))
    metrics = Metrics(settings.metrics_enabled, "dispatcher")
    metrics.start(settings)
    redis = Redis.from_url(settings.require_redis(), socket_connect_timeout=1, socket_timeout=1)
    try:
        with metrics.activate():
            while True:
                try:
                    await dispatcher.dispatch_cleanup(metadata)
                    await sweep(dispatcher, redis, settings)
                except Exception:
                    event("processing_dispatch_failed", role="dispatcher", code="STORAGE_UNAVAILABLE")
                await asyncio.sleep(10)
    finally:
        await metrics.close()
        await redis.aclose()
        await dispatcher.close()
        await metadata.close()


if __name__ == "__main__":
    asyncio.run(run())
