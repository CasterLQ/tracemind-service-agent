"""Fenced parsing, embedding and indexing without query graphs or checkpoints."""

import asyncio
import math
from hashlib import sha256
from time import perf_counter
from typing import Any

from langchain_core.documents import Document

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import load_pages, make_chunks, validate_file
from retrieval_graph.knowledge_scope import parse_scope
from retrieval_graph.providers.base import EmbeddingClient
from retrieval_graph.telemetry import event


class IngestionService:
    """Borrow explicitly supplied index dependencies; never own online state."""

    def __init__(self, settings, metadata, vectors, embedding: EmbeddingClient):
        self.settings, self.metadata, self.vectors, self.embedding = (
            settings,
            metadata,
            vectors,
            embedding,
        )

    async def ingest(
        self,
        user: str,
        filename: str,
        content: bytes,
        *,
        job: tuple[str, str] | None = None,
        knowledge_model: str | None = None,
        knowledge_version: str | None = None,
        prepared_chunks: list[dict[str, Any]] | None = None,
        authorize_commit=None,
        lease_deadline=None,
        processing_lease=None,
    ) -> tuple[dict[str, Any], bool]:
        """Parse and index directly; leave recoverable metadata on failure."""
        self.metadata.transactions.assert_external_allowed()

        name, kind = validate_file(filename, content, self.settings)
        scope = parse_scope(knowledge_model, knowledge_version)
        row, duplicate = await self.metadata.claim(
            user,
            sha256(content).hexdigest(),
            name,
            kind,
            job=job,
            lease_deadline=lease_deadline,
            processing_lease=processing_lease,
            **(scope.model_dump() if scope else {}),
        )
        if duplicate:
            return await self.metadata.document_info(user, row.document_id), True
        started = perf_counter()
        finished = False
        try:
            async with asyncio.timeout(self.settings.request_timeout_seconds):
                for retired in row.retired_generations:
                    await self.vectors.delete(user, row.document_id, retired)
                if row.retired_generations:
                    await self.metadata.cleaned_generations(row)
                if prepared_chunks is None:
                    pages = await asyncio.to_thread(load_pages, content, kind, self.settings)
                    docs = make_chunks(pages, row.document_id, user, row.filename, row.generation, self.settings)
                else:
                    docs = []
                    for chunk in prepared_chunks:
                        info = dict(chunk["metadata"])
                        info.update(document_id=row.document_id, user_id=user, filename=row.filename, generation=row.generation)
                        info["chunk_id"] = sha256(f"{row.document_id}:{info['chunk_id']}".encode()).hexdigest()[:32]
                        docs.append(Document(page_content=chunk["text"], metadata=info))
                await self.metadata.save_chunks(row, docs)
                await self.index_documents(user, docs)
                async with self.metadata.uow() as session:
                    if authorize_commit is not None:
                        await authorize_commit(session)
                    await self.metadata.finish(row, processing_lease=processing_lease)
                finished = True
                return await self.metadata.document_info(user, row.document_id), False
        except BaseException as exc:
            code = exc.code if isinstance(exc, AppError) else "INGEST_FAILED"
            try:
                if not finished:
                    async with asyncio.timeout(
                        min(self.settings.call_timeout_seconds, 5)
                    ):
                        await asyncio.shield(self.metadata.fail(row, code))
                        await asyncio.shield(
                            self.vectors.delete(user, row.document_id, row.generation)
                        )
            except Exception:
                pass
            if isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                raise
            if isinstance(exc, AppError):
                raise
            raise AppError(
                "INGEST_FAILED", "索引失败或超时，可重新上传同一文件重试。"
            ) from None
        finally:
            event(
                "index_finished",
                document_id=row.document_id,
                success=finished,
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )

    async def index_documents(self, user: str, docs: list[Document]) -> None:
        """Validate the ingestion lease before indexing each batch."""
        self.metadata.transactions.assert_external_allowed()
        size = self.settings.embedding_batch_size
        for offset in range(0, len(docs), size):
            batch = docs[offset : offset + size]
            meta = batch[0].metadata
            await self.metadata.verify_lease(
                user, meta["document_id"], meta["generation"]
            )
            vectors = await self.embedding.embed([doc.page_content for doc in batch])
            if len(vectors) != len(batch) or any(
                len(v) != self.settings.embedding_dimension
                or not all(math.isfinite(x) for x in v)
                or not any(v)
                for v in vectors
            ):
                raise AppError(
                    "EMBEDDING_DIMENSION", "Embedding 返回数量或向量维度无效。"
                )
            await self.vectors.upsert(batch, vectors)

    async def delete_document(self, user: str, document_id: str) -> dict[str, str]:
        """Hide first; generation-scoped cleanup cannot touch a later reimport."""
        row = await self.metadata.begin_delete(user, document_id)
        return await self.cleanup_document(row)

    async def cleanup_document(self, row) -> dict[str, str]:
        """Complete only the already-authorized, generation-fenced deletion."""
        self.metadata.transactions.assert_external_allowed()
        user, document_id = row.user_id, row.document_id
        try:
            for generation in dict.fromkeys([*row.retired_generations, row.generation]):
                await self.vectors.delete(user, document_id, generation)
            if row.status != "deleted":
                await self.metadata.finish_delete(row)
        except BaseException:
            if row.status != "deleted":
                try:
                    await asyncio.shield(self.metadata.delete_failed(row))
                except Exception:
                    pass
            raise
        return {"document_id": document_id, "status": "deleted"}
