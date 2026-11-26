"""Offline unit fixtures; no real model or vector service can be contacted."""

import json

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr

from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
from retrieval_graph.providers.base import Completion
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.models import Base
from retrieval_graph.storage.sql import MetadataStore

ALICE_TOKEN = "a" * 32
BOB_TOKEN = "b" * 32


@pytest.fixture(autouse=True)
def no_external_calls(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "false")

    async def blocked_async(*args, **kwargs):
        raise AssertionError("Unit tests must not use real HTTP transport")

    def blocked_sync(*args, **kwargs):
        raise AssertionError("Unit tests must not contact external services")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked_sync)
    monkeypatch.setattr("pymilvus.MilvusClient.__init__", blocked_sync)


class FakeProvider:
    def __init__(self):
        self.embed_calls = 0
        self.chat_calls = 0
        self.rewrites = 0
        self.bad_citation = False
        self.before_answer = None
        self.before_embed = None
        self.fail_embed = False

    async def embed(self, texts):
        self.embed_calls += 1
        if self.before_embed:
            await self.before_embed()
        if self.fail_embed:
            self.fail_embed = False
            raise AppError("MODEL_UNAVAILABLE", "Synthetic model failure")
        return [[1.0, 0.0, 0.0, 0.0] for _ in texts]

    async def complete(self, messages, *, json_output=False, max_output_tokens=None):
        system = messages[0]["content"]
        if "阶段 verify" in system:
            return Completion('{"sufficient":true,"next_action":null}', 0, 0)
        if "阶段 rerank" in system:
            evidence = json.loads(system.split("证据：", 1)[1])
            return Completion(
                json.dumps({"chunk_ids": [d["chunk_id"] for d in evidence]}), 3, 1
            )
        if "阶段 plan" in system:
            return Completion(
                json.dumps(
                    {"queries": [json.loads(messages[-1]["content"])["question"]]}
                ),
                0,
                0,
            )
        if "证据：" not in messages[0]["content"]:
            self.rewrites += 1
            return Completion("独立检索问题：" + messages[-1]["content"], 5, 3)
        self.chat_calls += 1
        if self.before_answer:
            await self.before_answer()
        evidence = json.loads(messages[0]["content"].split("证据：", 1)[1])
        chunk_id = "forged" if self.bad_citation else evidence[0]["chunk_id"]
        return Completion(
            json.dumps(
                {
                    "answer": "根据资料：" + evidence[0]["text"][:200],
                    "chunk_ids": [chunk_id],
                },
                ensure_ascii=False,
            ),
            10,
            5,
        )

    async def close(self):
        pass


class FakeVectors:
    def __init__(self):
        self.records = {}
        self.fail_upsert = False
        self.fail_delete = False
        self.before_upsert = None

    async def ensure(self):
        pass

    async def health(self):
        return "fake-milvus"

    async def upsert(self, docs, vectors):
        if self.before_upsert:
            await self.before_upsert()
        for doc in docs:
            m = doc.metadata
            self.records[(m["generation"], m["chunk_id"])] = doc
        if self.fail_upsert:
            self.fail_upsert = False
            raise AppError("VECTOR_UNAVAILABLE", "Synthetic partial-write failure")

    async def search(self, user, vector, generations, k):
        return [
            (d.metadata["chunk_id"], 1.0)
            for d in self.records.values()
            if d.metadata["user_id"] == user and d.metadata["generation"] in generations
        ][:k]

    async def delete(self, user, document_id, generation):
        if self.fail_delete:
            raise AppError("VECTOR_UNAVAILABLE", "Synthetic deletion failure")
        self.records = {
            key: d
            for key, d in self.records.items()
            if not (
                d.metadata["user_id"] == user
                and d.metadata["document_id"] == document_id
                and d.metadata["generation"] == generation
            )
        }

    async def close(self):
        pass


@pytest.fixture
async def runtime(tmp_path):
    settings = Settings(
        _env_file=None,
        # These existing tests exercise the explicitly retained source-checkout
        # compatibility handlers. R3 tests separately assert default v2 behavior.
        legacy_sync_enabled=True,
        mysql_dsn=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'metadata.db'}"),
        embedding_model="synthetic",
        embedding_dimension=4,
        embedding_base_url="https://embedding.invalid/v1",
        embedding_api_key=SecretStr("synthetic"),
        chat_model="synthetic",
        chat_base_url="https://chat.invalid/v1",
        chat_api_key=SecretStr("synthetic"),
        dev_auth_tokens={ALICE_TOKEN: "alice", BOB_TOKEN: "bob"},
    )
    metadata = MetadataStore(settings)
    async with metadata.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    active = RagRuntime(
        settings, metadata, FakeVectors(), FakeProvider(), checkpointer=InMemorySaver()
    )
    yield active
    await active.close()


@pytest.fixture
async def client(runtime):
    app = create_app(runtime=runtime)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
            headers={"Authorization": f"Bearer {ALICE_TOKEN}"},
        ) as client:
            yield client
