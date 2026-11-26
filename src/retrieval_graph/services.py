"""Compatibility facade; new callers select an online or offline application."""

from retrieval_graph.offline.ingestion import IngestionService
from retrieval_graph.online.query import INSUFFICIENT as INSUFFICIENT
from retrieval_graph.online.query import QueryService


class RagRuntime(QueryService):
    """Retain the original API while delegating all indexing to an offline service."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        from retrieval_graph.ingest_jobs import IngestJobs

        self.ingest_jobs = IngestJobs(self)

    def ingestion(self):
        """Borrow current dependencies so existing provider injection remains valid."""
        return IngestionService(
            self.settings, self.metadata, self.vectors, self.embedding_client
        )

    async def ingest(self, user, filename, content, **kwargs):
        return await self.ingestion().ingest(user, filename, content, **kwargs)

    async def index_documents(self, user, docs):
        return await self.ingestion().index_documents(user, docs)

    async def delete_document(self, user, document_id):
        return await self.ingestion().delete_document(user, document_id)

    async def close(self):
        try:
            await self.ingest_jobs.close()
        finally:
            await super().close()
