"""Keep v2 processing on a queue that legacy workers never consume."""

import asyncio
import re

from retrieval_graph.celery_app import make_celery
from retrieval_graph.settings import Settings

app = make_celery(Settings())
app.conf.task_default_queue = Settings().processing_queue


@app.task(name="tracemind.processing.v2", ignore_result=True)
def processing_job(job_id: str) -> None:
    """Treat the broker message as an opaque lookup key, never as authority."""
    if re.fullmatch(r"[a-f0-9]{32}", job_id):
        asyncio.run(execute_processing(job_id))


@app.task(name="tracemind.graph.v1", ignore_result=True)
def graph_job(job_id: str) -> None:
    """Resolve graph authority and provider configuration only from protected SQL."""
    if re.fullmatch(r"[a-f0-9]{32}", job_id):
        asyncio.run(execute_graph(job_id))


async def execute_graph(job_id):
    """Own graph adapters and report their real model usage through Worker metrics."""
    from retrieval_graph.metrics_worker import child_metrics
    from retrieval_graph.observability import Observer
    from retrieval_graph.offline.graph_build import GraphBuildExecutor
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.storage.sql import MetadataStore

    settings = Settings()
    metadata, provider = MetadataStore(settings), CompatibleProvider(settings)
    metrics = child_metrics(settings)
    observer = Observer(settings, component="ingestion-worker")
    try:
        with metrics.activate(), observer.activate():
            await GraphBuildExecutor(settings, metadata, provider).execute(job_id)
    finally:
        await observer.close()
        if settings.metrics_enabled:
            await metrics.publish_once(settings, ttl=604800)
        await provider.close()
        await metadata.close()


@app.task(name="tracemind.cleanup.v2", ignore_result=True)
def cleanup_document(document_id: str) -> None:
    """Resolve retained SQL deletion authority from an opaque document ID."""
    if re.fullmatch(r"[a-f0-9]{32}", document_id):
        asyncio.run(execute_cleanup(document_id))


async def execute_cleanup(document_id: str) -> None:
    """Run generation-specific cleanup with SQL/Redis/vector dependencies only."""
    from retrieval_graph.offline.ingestion import IngestionService
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.sql import MetadataStore

    settings = Settings()
    metadata, vectors = MetadataStore(settings), MilvusStore(settings)
    try:
        row = await metadata.claim_cleanup(document_id)
        if row is not None:
            await IngestionService(settings, metadata, vectors, None).cleanup_document(row)
    finally:
        await vectors.close()
        await metadata.close()


async def execute_processing(job_id: str) -> None:
    """Create event-loop-local adapters only for the task's processing needs."""
    from retrieval_graph.metrics_worker import child_metrics
    from retrieval_graph.observability import Observer
    from retrieval_graph.offline.pipeline import PipelineExecutor
    from retrieval_graph.providers.compatible import CompatibleProvider
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.processing_models import ProcessingJobRow
    from retrieval_graph.storage.sql import MetadataStore
    from retrieval_graph.telemetry import configure_logging

    settings = Settings()
    configure_logging()
    metadata = MetadataStore(settings)
    vectors = embedding = None
    metrics = child_metrics(settings)
    observer = None
    try:
        observer = Observer(settings, component="ingestion-worker")
        async with metadata.uow() as session:
            row = await session.get(ProcessingJobRow, job_id)
        if row and row.schema_version == 2 and row.kind in {"build", "check"}:
            vectors = MilvusStore(settings)
            embedding = CompatibleProvider(settings)
        with metrics.activate(), observer.activate():
            await PipelineExecutor(settings, metadata, vectors, embedding).execute(job_id)
    finally:
        if observer is not None:
            await observer.close()
        if settings.metrics_enabled:
            await metrics.publish_once(settings, ttl=604800)
        if embedding is not None:
            await embedding.close()
        if vectors is not None:
            await vectors.close()
        await metadata.close()
