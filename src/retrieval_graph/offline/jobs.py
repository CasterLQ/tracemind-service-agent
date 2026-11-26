"""Separate job submission and dispatch from offline execution."""

import asyncio
from contextlib import suppress
from functools import cached_property
from typing import Any

from retrieval_graph.contracts.files import validate_file
from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.telemetry import event


class JobSubmission:
    """Register immutable jobs without constructing any processing runtime."""

    def __init__(self, settings, store):
        self.settings, self.store = settings, store

    async def submit(
        self,
        user: str,
        filename: str,
        content: bytes,
        *,
        knowledge_model: str | None = None,
        knowledge_version: str | None = None,
    ) -> dict[str, Any]:
        """Validate before retaining data; do not make model calls in the API."""
        if not self.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台导入尚未启用。", 409)
        name, kind = validate_file(filename, content, self.settings)
        profile = IngestProfile.capture(
            self.settings, knowledge_model, knowledge_version, kind
        )
        return await self.store.submit(user, name, content, profile.model_dump())

    async def retry(self, user: str, job: str) -> dict[str, Any]:
        """Requeue an owned failed task explicitly."""
        if not self.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台导入尚未启用。", 409)
        return await self.store.retry(user, job)


class JobDispatcher:
    """Scan and publish opaque IDs; never create embedding or query clients."""

    def __init__(self, settings, store):
        self.settings, self.store, self.dispatcher = settings, store, None

    @cached_property
    def broker(self) -> Any:
        """Construct a producer only when asynchronous ingestion is enabled."""
        from retrieval_graph.celery_app import make_celery

        return make_celery(self.settings)

    def publish(self, job: str) -> None:
        """Send only the opaque task ID using a bounded broker operation."""
        self.broker.send_task(
            "tracemind.ingest",
            args=[job],
            queue=self.settings.ingest_delivery_queue,
            expires=600,
        )

    async def dispatch_once(self) -> None:
        """Reserve in SQL before sending; a failed send remains eligible later."""
        for job in await self.store.dispatch_candidates():
            try:
                await asyncio.to_thread(self.publish, job)
            except Exception:
                await self.store.publish_failed(job)
                event("ingest_dispatch_failed", code="QUEUE_UNAVAILABLE")

    def start(self) -> None:
        """Run the durable outbox sweep in the API process only."""
        if self.dispatcher is None:
            self.dispatcher = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                if self.settings.async_ingest_enabled:
                    await self.dispatch_once()
                else:
                    await self.store.expire()
            except Exception:
                event("ingest_dispatch_failed", code="STORAGE_UNAVAILABLE")
            await asyncio.sleep(10)

    async def close(self) -> None:
        """Stop only this runtime's producer and dispatcher."""
        if self.dispatcher is not None:
            self.dispatcher.cancel()
            with suppress(asyncio.CancelledError):
                await self.dispatcher
        if "broker" in self.__dict__:
            self.broker.close()
