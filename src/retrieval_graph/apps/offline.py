"""Compose document indexing without chat graphs, checkpoints or API imports."""

import asyncio
from contextlib import asynccontextmanager

from retrieval_graph.offline.ingestion import IngestionService
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore


@asynccontextmanager
async def index_application(
    settings, *, vectors=None, embedding=None, fork_adapters=False
):
    """Close owned adapters exactly once; never close borrowed test dependencies."""
    metadata = MetadataStore(settings)
    owned = [metadata]
    try:
        if vectors is None or (fork_adapters and isinstance(vectors, MilvusStore)):
            vectors = MilvusStore(settings)
            owned.append(vectors)
        if embedding is None or (
            fork_adapters and isinstance(embedding, CompatibleProvider)
        ):
            embedding = CompatibleProvider(settings)
            owned.append(embedding)
        yield IngestionService(settings, metadata, vectors, embedding)
    finally:
        await asyncio.gather(*(item.close() for item in owned), return_exceptions=True)
