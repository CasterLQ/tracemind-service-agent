"""Coordinate durable upload jobs without a second indexing implementation."""

import asyncio
from contextlib import suppress
from functools import cached_property
from time import perf_counter
from typing import TYPE_CHECKING, Any

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import validate_file
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.storage.jobs import JobStore
from retrieval_graph.telemetry import event

if TYPE_CHECKING:
    from retrieval_graph.services import RagRuntime


class IngestJobs:
    """Publish durable jobs and run one fenced import through the existing runtime."""

    def __init__(self, runtime: "RagRuntime") -> None:
        """Own one optional dispatcher and lazy Celery connection pool."""
        self.runtime = runtime
        self.store = JobStore(runtime.metadata)
        self.dispatcher: asyncio.Task[None] | None = None

    @cached_property
    def broker(self) -> Any:
        """Construct a producer only when asynchronous ingestion is enabled."""
        from retrieval_graph.celery_app import make_celery

        return make_celery(self.runtime.settings)

    async def submit(self, user: str, filename: str, content: bytes, *, knowledge_model: str | None = None, knowledge_version: str | None = None) -> dict[str, Any]:
        """Validate before retaining data; do not make model calls in the API."""
        if not self.runtime.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台导入尚未启用。", 409)
        name, kind = validate_file(filename, content, self.runtime.settings)
        profile = IngestProfile.capture(self.runtime.settings, knowledge_model, knowledge_version, kind)
        return await self.store.submit(user, name, content, profile.model_dump())

    async def retry(self, user: str, job: str) -> dict[str, Any]:
        """Requeue an owned failed task explicitly."""
        if not self.runtime.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台导入尚未启用。", 409)
        return await self.store.retry(user, job)

    def publish(self, job: str) -> None:
        """Send only the opaque task ID using a bounded broker operation."""
        self.broker.send_task("tracemind.ingest", args=[job], queue=self.runtime.settings.ingest_delivery_queue, expires=600)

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
                if self.runtime.settings.async_ingest_enabled:
                    await self.dispatch_once()
                else:
                    await self.store.expire()
            except Exception:
                event("ingest_dispatch_failed", code="STORAGE_UNAVAILABLE")
            await asyncio.sleep(10)

    async def execute(self, job: str) -> None:
        """Never renew expired work or let duplicate messages reserve a second lease."""
        claim = await self.store.claim(job)
        if claim is None:
            return
        started = perf_counter()
        child = None
        try:
            from retrieval_graph.providers.compatible import CompatibleProvider
            from retrieval_graph.services import RagRuntime
            from retrieval_graph.storage.milvus import MilvusStore
            from retrieval_graph.storage.sql import MetadataStore

            if claim.profile is None:
                raise AppError("INGEST_PROFILE_MISSING", "旧任务缺少处理快照，请显式重新上传。", 409)
            try:
                profile = IngestProfile.model_validate(claim.profile)
                options = profile.settings_for(self.runtime.settings)
                _, kind = validate_file(claim.filename, claim.content, options)
                if profile.source_type != kind:
                    raise AppError("INGEST_PROFILE_MISMATCH", "任务快照文件格式不同。", 409)
            except ValueError:
                raise AppError("INGEST_PROFILE_INVALID", "任务配置快照格式无效。", 409) from None
            child = RagRuntime(options, MetadataStore(options), MilvusStore(options) if isinstance(self.runtime.vectors, MilvusStore) else self.runtime.vectors, CompatibleProvider(options) if isinstance(self.runtime.provider, CompatibleProvider) else self.runtime.provider)
            limit = self.runtime.settings.request_timeout_seconds + self.runtime.settings.call_timeout_seconds + 10
            async with asyncio.timeout(limit):
                document, _ = await child.ingest(claim.user, claim.filename, claim.content, job=(job, claim.fence), knowledge_model=profile.knowledge_model, knowledge_version=profile.knowledge_version)
            await self.store.finish(job, claim.fence, "completed", document=document["document_id"])
            event("ingest_job_finished", status="completed", latency_ms=round((perf_counter()-started)*1000,2))
        except Exception as exc:
            # Exception strings and provider bodies are deliberately never persisted.
            code = exc.code if isinstance(exc, AppError) else "INGEST_FAILED"
            await self.store.finish(job, claim.fence, "failed", error=code)
            event("ingest_job_finished", status="failed", code=code, latency_ms=round((perf_counter()-started)*1000,2))
        finally:
            if child is not None:
                await child.close()

    async def close(self) -> None:
        """Stop only this runtime's producer and dispatcher."""
        if self.dispatcher is not None:
            self.dispatcher.cancel()
            with suppress(asyncio.CancelledError):
                await self.dispatcher
        if "broker" in self.__dict__:
            self.broker.close()
