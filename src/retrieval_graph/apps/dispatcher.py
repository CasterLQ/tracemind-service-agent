"""Compose dispatch using SQL and a lazy broker only."""

from contextlib import asynccontextmanager

from retrieval_graph.offline.jobs import JobDispatcher
from retrieval_graph.storage.jobs import JobStore
from retrieval_graph.storage.sql import MetadataStore


@asynccontextmanager
async def dispatcher_application(settings):
    """Expose a role-specific lifecycle; process cutover remains in R3."""
    metadata = MetadataStore(settings)
    dispatcher = JobDispatcher(settings, JobStore(metadata))
    try:
        yield dispatcher
    finally:
        try:
            await dispatcher.close()
        finally:
            await metadata.close()
