"""Retain a no-network upstream graph baseline and verify the real migration."""

from contextlib import contextmanager
from importlib import import_module

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.messages import AIMessage
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph import graph, index_graph
from retrieval_graph.ingestion.loaders import make_chunks
from retrieval_graph.settings import Settings

pytestmark = pytest.mark.anyio


async def test_legacy_graph_baseline_without_external_calls(monkeypatch):
    data = []

    class Retriever:
        async def aadd_documents(self, docs):
            data.extend(docs)

        async def ainvoke(self, query, config):
            return [
                d
                for d in data
                if d.metadata["user_id"] == config["configurable"]["user_id"]
            ]

    class Model:
        def __init__(self, schema=None):
            self.schema = schema

        def with_structured_output(self, schema):
            return Model(schema)

        async def ainvoke(self, value, config):
            return (
                self.schema(query="independent query")
                if self.schema
                else AIMessage(content="Synthetic response")
            )

    @contextmanager
    def retriever(config):
        yield Retriever()

    monkeypatch.setattr("retrieval_graph.retrieval.make_retriever", retriever)
    monkeypatch.setattr(
        import_module("retrieval_graph.graph"), "load_chat_model", lambda model: Model()
    )
    config = {"configurable": {"user_id": "alice"}}
    result = await index_graph.ainvoke({"docs": "Synthetic source"}, config)
    assert result["docs"] == []
    result = await graph.ainvoke({"messages": [("user", "question")]}, config)
    assert len(result["retrieved_docs"]) == 1 and len(result["messages"]) == 2
    followup = await graph.ainvoke(
        {"messages": [*result["messages"], ("user", "followup")]}, config
    )
    assert followup["queries"][-1] == "independent query"
    other = await graph.ainvoke(
        {"messages": [("user", "question")]}, {"configurable": {"user_id": "bob"}}
    )
    assert other["retrieved_docs"] == []


async def test_initial_migration_matches_models(tmp_path, monkeypatch):
    import asyncio

    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from retrieval_graph.storage.models import Base

    dsn = f"sqlite+aiosqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setenv("MYSQL_DSN", dsn)
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    engine = create_async_engine(dsn)
    try:
        async with engine.connect() as connection:

            def check(sync_connection):
                tables = set(inspect(sync_connection).get_table_names())
                assert tables == {
                    "alembic_version",
                    "tm_documents",
                    "tm_chunks",
                    "tm_conversations",
                    "tm_messages",
                    "tm_turns",
                    "tm_memories",
                    "tm_memory_settings",
                    "tm_turn_events",
                    "tm_ingest_jobs",
                    "tm_support_devices",
                    "tm_support_tickets",
                    "tm_support_runs",
                    "tm_support_actions",
                    "tm_support_events",
                    "tm_knowledge_bases",
                    "tm_knowledge_members",
                    "tm_knowledge_sources",
                    "tm_handoffs",
                    "tm_handoff_events",
                    "tm_knowledge_versions",
                    "tm_knowledge_releases",
                    "tm_knowledge_feedback",
                    "tm_accounts",
                    "tm_auth_sessions",
                    "tm_security_audit",
                    "tm_processing_jobs",
                    "tm_processing_artifacts",
    "tm_graph_extraction_units",
    "tm_graph_snapshots",
    "tm_graph_entities",
    "tm_graph_assertions",
    "tm_graph_quality_reports",
                }
                assert (
                    compare_metadata(
                        MigrationContext.configure(sync_connection), Base.metadata
                    )
                    == []
                )

            await connection.run_sync(check)
    finally:
        await engine.dispose()


async def test_utf8_chunks_respect_embedding_byte_guard():
    config = Settings(_env_file=None, embedding_max_input_bytes=3000)
    chunks = make_chunks(
        [(None, "😀" * 2000)], "a" * 32, "alice", "a.txt", "b" * 32, config
    )
    assert len(chunks) > 1
    assert all(len(doc.page_content.encode()) <= 3000 for doc in chunks)
