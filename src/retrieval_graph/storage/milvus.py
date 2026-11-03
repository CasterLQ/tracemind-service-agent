"""Bounded Milvus SDK calls and generation-fenced vector records."""

import asyncio
from hashlib import sha256
from typing import Any

from langchain_core.documents import Document
from pymilvus import DataType, MilvusClient  # type: ignore[import-untyped]

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings


class MilvusStore:
    """Operate only on an explicitly named project collection."""

    def __init__(self, settings: Settings) -> None:
        """Defer service connection until an explicitly requested operation."""
        self.settings = settings
        self.client: Any = None
        self._init_lock = asyncio.Lock()
        self._schema_lock = asyncio.Lock()
        self._ready = False

    async def _call(self, method: str, **kwargs: Any) -> Any:
        try:
            async with asyncio.timeout(self.settings.call_timeout_seconds + 1):
                if self.client is None:
                    # Construct lazily: health and startup must not block the event loop.
                    async with self._init_lock:
                        if self.client is None:
                            self.client = await asyncio.to_thread(
                                MilvusClient,
                                uri=self.settings.milvus_uri,
                                token=self.settings.milvus_token.get_secret_value(),
                                timeout=self.settings.call_timeout_seconds,
                            )
                return await asyncio.to_thread(
                    getattr(self.client, method),
                    timeout=self.settings.call_timeout_seconds,
                    **kwargs,
                )
        except AppError:
            raise
        except Exception:
            raise AppError("VECTOR_UNAVAILABLE", "Milvus 不可用或操作超时。") from None

    async def health(self) -> str:
        """Read the actual service version, without creating collections."""
        return str(await self._call("get_server_version"))

    async def ensure(self) -> None:
        """Serialize collection creation within this application instance."""
        async with self._schema_lock:
            await self._ensure()

    async def _ensure(self) -> None:
        """Validate schema identity before any document write."""
        if self._ready:
            return
        if not self.settings.embedding_dimension:
            raise AppError("CONFIG_REQUIRED", "请配置实际 EMBEDDING_DIMENSION。")
        name = self.settings.milvus_collection
        description = f"tracemind:v1:{self.settings.embedding_version}"
        if not await self._call("has_collection", collection_name=name):
            schema = MilvusClient.create_schema(
                auto_id=False, enable_dynamic_field=False, description=description
            )
            schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=64)
            for field in ("chunk_id", "document_id", "generation"):
                schema.add_field(field, DataType.VARCHAR, max_length=32)
            schema.add_field("user_id", DataType.VARCHAR, max_length=128)
            schema.add_field(
                "vector", DataType.FLOAT_VECTOR, dim=self.settings.embedding_dimension
            )
            indexes = MilvusClient.prepare_index_params()
            indexes.add_index(
                field_name="vector", index_type="AUTOINDEX", metric_type="COSINE"
            )
            await self._call(
                "create_collection",
                collection_name=name,
                schema=schema,
                index_params=indexes,
            )
        info = await self._call("describe_collection", collection_name=name)
        fields = {f["name"]: f for f in info.get("fields", [])}
        if (
            info.get("description") != description
            or set(fields)
            != {"id", "chunk_id", "document_id", "generation", "user_id", "vector"}
            or int(fields.get("vector", {}).get("params", {}).get("dim", 0))
            != self.settings.embedding_dimension
        ):
            raise AppError(
                "VECTOR_SCHEMA_MISMATCH",
                "Collection 不属于当前模型/schema，请使用新的项目专属 Collection。",
            )
        await self._call("load_collection", collection_name=name)
        self._ready = True

    async def upsert(self, docs: list[Document], vectors: list[list[float]]) -> None:
        """Stable chunk IDs plus generation IDs fence delayed stale writes."""
        await self.ensure()
        rows = []
        for doc, vector in zip(docs, vectors, strict=True):
            m = doc.metadata
            rows.append(
                {
                    "id": sha256(
                        f"{m['generation']}:{m['chunk_id']}".encode()
                    ).hexdigest(),
                    "chunk_id": m["chunk_id"],
                    "document_id": m["document_id"],
                    "generation": m["generation"],
                    "user_id": m["user_id"],
                    "vector": vector,
                }
            )
        await self._call(
            "upsert", collection_name=self.settings.milvus_collection, data=rows
        )

    async def search(
        self, user: str, vector: list[float], generations: list[str], k: int
    ) -> list[tuple[str, float]]:
        """Use scalar templates to avoid expression injection."""
        if not generations:
            return []
        await self.ensure()
        result = await self._call(
            "search",
            collection_name=self.settings.milvus_collection,
            data=[vector],
            anns_field="vector",
            filter="user_id == {owner} and generation in {generations}",
            filter_params={"owner": user, "generations": generations},
            limit=k,
            output_fields=["chunk_id"],
            consistency_level="Strong",
            search_params={"metric_type": "COSINE", "params": {}},
        )
        return [
            (hit["entity"]["chunk_id"], float(hit["distance"])) for hit in result[0]
        ]

    async def delete(self, user: str, document_id: str, generation: str) -> None:
        """Never delete a newer reimport while cleaning up an old generation."""
        name = self.settings.milvus_collection
        if await self._call("has_collection", collection_name=name):
            await self._call(
                "delete",
                collection_name=name,
                filter="user_id == {owner} and document_id == {doc} and generation == {generation}",
                filter_params={
                    "owner": user,
                    "doc": document_id,
                    "generation": generation,
                },
            )

    async def close(self) -> None:
        """Release the SDK connection."""
        if self.client is not None:
            await asyncio.to_thread(self.client.close)
