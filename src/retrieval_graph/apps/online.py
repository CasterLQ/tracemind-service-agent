"""Compose a query-only lifecycle without an ingestion dispatcher."""

from contextlib import asynccontextmanager

from retrieval_graph.online.query import QueryService
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore


@asynccontextmanager
async def query_application(settings, *, checkpointer=None):
    """Own query resources; the compatibility HTTP app remains the R2 router."""
    query = QueryService(
        settings,
        MetadataStore(settings),
        MilvusStore(settings),
        CompatibleProvider(settings),
        checkpointer=checkpointer,
    )
    try:
        await query.open()
        yield query
    finally:
        await query.close()
