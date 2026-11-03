"""Configure an isolated JSON-only broker; SQL remains the task result store."""

import asyncio
import re
from typing import Any

from celery import Celery  # type: ignore[import-untyped]

from retrieval_graph.settings import Settings


def make_celery(settings: Settings) -> Any:
    """Do not contact Redis or print credentials while constructing the client."""
    app = Celery("tracemind_ingest", broker=settings.require_redis())
    app.conf.update(
        task_default_queue=settings.ingest_queue,
        task_serializer="json", accept_content=["json"],
        task_ignore_result=True, task_store_errors_even_if_ignored=False,
        result_backend=None, worker_prefetch_multiplier=1,
        task_acks_late=True, task_reject_on_worker_lost=True,
        worker_enable_remote_control=False, worker_send_task_events=False,
        task_send_sent_event=False, broker_connection_timeout=3,
        broker_connection_retry_on_startup=True,
        task_publish_retry=False, broker_pool_limit=1,
        broker_transport_options={"global_keyprefix": settings.ingest_redis_prefix,
                                  "socket_connect_timeout": 3, "socket_timeout": 3,
                                  "visibility_timeout": 600},
    )
    return app


app = make_celery(Settings())


@app.task(name="tracemind.ingest", ignore_result=True)  # type: ignore[untyped-decorator]
def ingest_document(job_id: str) -> None:
    """Resolve SQL ownership from the opaque ID, never broker-supplied user data."""
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        return
    asyncio.run(execute_job(job_id))


async def execute_job(job_id: str) -> None:
    """Create an event-loop-local runtime for this worker execution only."""
    from retrieval_graph.metrics_worker import child_metrics
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.services import RagRuntime
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.sql import MetadataStore
    from retrieval_graph.telemetry import configure_logging

    settings = Settings()
    configure_logging()
    runtime = RagRuntime(settings, MetadataStore(settings), MilvusStore(settings), CompatibleProvider(settings))
    metrics = child_metrics(settings)
    try:
        with metrics.activate():
            await runtime.ingest_jobs.execute(job_id)
    finally:
        if settings.metrics_enabled:
            await metrics.publish_once(settings, ttl=604800)
        await runtime.close()
