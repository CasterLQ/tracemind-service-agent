"""Check Milvus SDK contracts, schema ownership and timeout boundaries."""

import asyncio

import pytest
from langchain_core.documents import Document
from pymilvus import MilvusClient

from retrieval_graph.errors import AppError
from retrieval_graph.storage.milvus import MilvusStore

pytestmark = pytest.mark.anyio


def fake_client_factory(monkeypatch, existing=None, fail=False):
    class Client:
        create_schema = staticmethod(MilvusClient.create_schema)
        prepare_index_params = staticmethod(MilvusClient.prepare_index_params)

        def __init__(self, **kwargs):
            self.info = existing
            self.calls = []
            self.closed = False

        def get_server_version(self, **kwargs):
            if fail:
                raise RuntimeError("password=do-not-expose")
            return "3.0.2"

        def has_collection(self, **kwargs):
            return self.info is not None

        def create_collection(self, **kwargs):
            self.calls.append(("create_collection", kwargs))
            self.info = kwargs["schema"].to_dict()

        def describe_collection(self, **kwargs):
            return self.info

        def load_collection(self, **kwargs):
            self.calls.append(("load_collection", kwargs))

        def upsert(self, **kwargs):
            self.calls.append(("upsert", kwargs))

        def search(self, **kwargs):
            self.calls.append(("search", kwargs))
            return [[{"entity": {"chunk_id": "a" * 32}, "distance": 0.9}]]

        def delete(self, **kwargs):
            self.calls.append(("delete", kwargs))

        def close(self):
            self.closed = True

    monkeypatch.setattr("retrieval_graph.storage.milvus.MilvusClient", Client)
    return Client


async def test_sdk_schema_generation_filters_and_idempotent_ids(runtime, monkeypatch):
    fake_client_factory(monkeypatch)
    store = MilvusStore(runtime.settings)
    try:
        await asyncio.gather(store.ensure(), store.ensure())
        assert len([c for c in store.client.calls if c[0] == "create_collection"]) == 1
        doc = Document(
            page_content="synthetic",
            metadata={
                "chunk_id": "a" * 32,
                "document_id": "b" * 32,
                "generation": "c" * 32,
                "user_id": "alice",
            },
        )
        await store.upsert([doc], [[1, 0, 0, 0]])
        await store.upsert([doc], [[1, 0, 0, 0]])
        writes = [c[1]["data"] for c in store.client.calls if c[0] == "upsert"]
        assert writes[0][0]["id"] == writes[1][0]["id"]
        injected = 'alice" or user_id != "alice'
        hits = await store.search(injected, [1, 0, 0, 0], ["c" * 32], 5)
        assert hits == [("a" * 32, 0.9)]
        search = [c[1] for c in store.client.calls if c[0] == "search"][-1]
        assert (
            injected not in search["filter"]
            and search["filter_params"]["owner"] == injected
        )
        assert search["filter_params"]["generations"] == ["c" * 32]
        assert search["consistency_level"] == "Strong"
        await store.delete("alice", "b" * 32, "c" * 32)
        cleanup = [c[1] for c in store.client.calls if c[0] == "delete"][-1]
        assert cleanup["filter_params"]["generation"] == "c" * 32
        assert all(
            c[1]["timeout"] == runtime.settings.call_timeout_seconds
            for c in store.client.calls
        )
    finally:
        await store.close()
    assert store.client.closed


async def test_existing_unowned_collection_is_rejected(runtime, monkeypatch):
    fake_client_factory(
        monkeypatch, existing={"description": "another-project", "fields": []}
    )
    store = MilvusStore(runtime.settings)
    try:
        with pytest.raises(AppError) as error:
            await store.ensure()
        assert error.value.code == "VECTOR_SCHEMA_MISMATCH"
        assert not any(c[0] == "upsert" for c in store.client.calls)
    finally:
        await store.close()


async def test_vector_errors_and_metadata_timeout_are_safe(runtime, monkeypatch):
    fake_client_factory(monkeypatch, fail=True)
    store = MilvusStore(runtime.settings)
    try:
        with pytest.raises(AppError) as error:
            await store.health()
        assert error.value.code == "VECTOR_UNAVAILABLE"
        assert "do-not-expose" not in str(error.value)
    finally:
        await store.close()
    runtime.metadata.settings = runtime.settings.model_copy(
        update={"call_timeout_seconds": 0.01}
    )
    with pytest.raises(AppError) as error:
        async with runtime.metadata.session():
            await asyncio.sleep(0.1)
    assert error.value.code == "STORAGE_UNAVAILABLE"
