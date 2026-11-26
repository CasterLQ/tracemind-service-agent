"""Own SQL and authentication resources without model or vector startup."""

from types import SimpleNamespace

from retrieval_graph.observability import Observer
from retrieval_graph.rate_limit import RateLimiter
from retrieval_graph.storage.jobs import JobStore
from retrieval_graph.storage.sql import MetadataStore


class ManagementRuntime:
    """Provide the dependencies needed by metadata and task HTTP use cases."""

    def __init__(self, settings):
        self.settings = settings
        self.metadata = MetadataStore(settings)
        self.rate_limiter = RateLimiter(settings)
        self.observability = Observer(settings)
        self.ingest_jobs = SimpleNamespace(store=JobStore(self.metadata))

    async def open(self):
        """Keep dependency connections lazy until a relevant operation uses them."""

    async def close(self):
        try:
            await self.rate_limiter.close()
        finally:
            await self.observability.close()
            await self.metadata.close()

    def ingestion(self):
        """Keep the legacy deletion cleanup callable without model credentials."""
        return self

    async def delete_document(self, user, document_id):
        row = await self.metadata.begin_delete(user, document_id)
        return await self.cleanup_document(row)

    async def cleanup_document(self, row):
        # Explicit deletion alone needs vector access. Ordinary management does not.
        from retrieval_graph.offline.ingestion import IngestionService
        from retrieval_graph.storage.milvus import MilvusStore

        vectors = MilvusStore(self.settings)
        try:
            return await IngestionService(self.settings, self.metadata, vectors, None).cleanup_document(row)
        finally:
            await vectors.close()
