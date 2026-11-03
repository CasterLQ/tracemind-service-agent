"""Explicit opt-in integration using a dedicated test DB and private collection."""

import asyncio
import json
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from langchain_core.documents import Document
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.engine import make_url

from retrieval_graph.providers.base import Completion
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import ChunkRow, ConversationRow, DocumentRow
from retrieval_graph.storage.sql import MetadataStore

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("TRACEMIND_RUN_INTEGRATION") != "1",
        reason="Set TRACEMIND_RUN_INTEGRATION=1 and TRACEMIND_TEST_MYSQL_DSN for isolated real storage tests",
    ),
]


class SyntheticProvider:
    async def embed(self, texts):
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def complete(self, messages, *, json_output=False, max_output_tokens=None):
        data = json.loads(messages[0]["content"].split("证据：", 1)[1])
        return Completion(
            json.dumps(
                {"answer": "Synthetic answer", "chunk_ids": [data[0]["chunk_id"]]}
            )
        )

    async def close(self):
        pass


async def test_mysql_milvus_lifecycle(monkeypatch):
    raw_dsn = os.getenv("TRACEMIND_TEST_MYSQL_DSN", "")
    if not raw_dsn:
        pytest.fail(
            "Configure a dedicated TRACEMIND_TEST_MYSQL_DSN; credentials are not printed"
        )
    try:
        url = make_url(raw_dsn)
        valid = (
            url.drivername == "mysql+asyncmy"
            and (url.database or "").startswith("tracemind_")
            and (url.database or "").endswith("_test")
        )
    except Exception:
        valid = False
    if not valid:
        pytest.fail(
            "Integration DSN must use mysql+asyncmy and a tracemind_*_test database"
        )
    monkeypatch.setenv("MYSQL_DSN", raw_dsn)
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    base = Settings()
    collection = "tracemind_test_it_" + uuid4().hex[:12]
    settings = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(raw_dsn),
        milvus_uri=base.milvus_uri,
        milvus_token=base.milvus_token,
        milvus_collection=collection,
        embedding_model="synthetic-integration",
        embedding_base_url="https://synthetic.invalid",
        embedding_dimension=4,
        embedding_send_dimensions=False,
    )
    metadata, vectors = MetadataStore(settings), MilvusStore(settings)
    runtime = RagRuntime(settings, metadata, vectors, SyntheticProvider())
    user = "it_" + uuid4().hex
    try:
        await metadata.health()
        result, _ = await runtime.ingest(
            user, "synthetic.txt", b"Synthetic integration source"
        )
        again, duplicate = await runtime.ingest(
            user, "synthetic.txt", b"Synthetic integration source"
        )
        assert duplicate and result["document_id"] == again["document_id"]
        assert len(await runtime.retrieve(user, "source")) == 1
        assert await runtime.retrieve("other_" + user, "source") == []
        from retrieval_graph.search.hybrid import SearchService

        corpus = await metadata.lexical_corpus(
            user, max_chunks=5000, max_bytes=8 * 1024 * 1024
        )
        assert len(corpus) == 1 and corpus[0].metadata["user_id"] == user
        hybrid = await SearchService(runtime).search(
            user, "integration source", "hybrid"
        )
        assert hybrid.effective_mode == "hybrid" and len(hybrid.documents) == 1
        assert (
            await metadata.lexical_corpus(
                "other_" + user, max_chunks=5000, max_bytes=8 * 1024 * 1024
            )
            == []
        )
        docs: list[Document] = await runtime.retrieve(user, "source")
        from langchain_core.messages import HumanMessage

        answer = await runtime.answer(user, docs, [HumanMessage(content="source?")])
        assert answer["citations"][0]["document_id"] == result["document_id"]
        await runtime.delete_document(user, result["document_id"])
        assert await runtime.retrieve(user, "source") == []
        assert (
            await metadata.lexical_corpus(
                user, max_chunks=5000, max_bytes=8 * 1024 * 1024
            )
            == []
        )
        await runtime.ingest(user, "synthetic.txt", b"Synthetic integration source")
        corpus_after = await metadata.lexical_corpus(
            user, max_chunks=5000, max_bytes=8 * 1024 * 1024
        )
        assert len(corpus_after) == 1
        assert (
            corpus_after[0].metadata["generation"] != corpus[0].metadata["generation"]
        )
    finally:
        try:
            async with metadata.session() as session:
                await session.execute(delete(ChunkRow).where(ChunkRow.user_id == user))
                await session.execute(
                    delete(DocumentRow).where(DocumentRow.user_id == user)
                )
                await session.execute(
                    delete(ConversationRow).where(ConversationRow.user_id == user)
                )
        finally:
            try:
                if await vectors._call("has_collection", collection_name=collection):
                    await vectors._call("drop_collection", collection_name=collection)
            finally:
                await runtime.close()
