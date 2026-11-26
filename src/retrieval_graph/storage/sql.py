"""Transactional metadata repository with fenced ingestion/deletion leases."""

from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, AsyncIterator, cast
from uuid import uuid4

from langchain_core.documents import Document
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import knowledge_owner
from retrieval_graph.knowledge_scope import scope_conditions
from retrieval_graph.settings import Settings
from retrieval_graph.storage.accounts import AccountRow
from retrieval_graph.storage.graph_models import GraphExtractionRow  # noqa: F401 - register graph candidate table
from retrieval_graph.storage.handoffs import HandoffRow
from retrieval_graph.storage.knowledge import LibraryRow, MemberRow, SourceRow
from retrieval_graph.storage.models import (
    ChunkRow,
    ConversationRow,
    DocumentRow,
    IngestJobRow,
    MemoryRow,
    MemorySettingsRow,
    MessageRow,
    TurnEventRow,
    TurnRow,
    utcnow,
)
from retrieval_graph.storage.processing_models import ArtifactRow, ProcessingJobRow  # noqa: F401 - register shared ORM tables
from retrieval_graph.storage.uow import UnitOfWork
from retrieval_graph.storage.versions import VersionRow


def public_document(row: DocumentRow, count: int = 0) -> dict[str, Any]:
    """Exclude leases and internal generation IDs from public responses."""
    return {
        "document_id": row.document_id,
        "filename": row.filename,
        "source_type": row.source_type,
        "knowledge_model": row.knowledge_model,
        "knowledge_version": row.knowledge_version,
        "status": row.status,
        "chunk_count": count,
        "last_error": row.last_error,
        "created_at": row.created_at.isoformat() + "Z",
        "updated_at": row.updated_at.isoformat() + "Z",
    }


class MetadataStore:
    """Use short transactions; never hold a DB transaction during model calls."""

    def __init__(self, settings: Settings) -> None:
        """Create a lazy engine; migrations remain explicit."""
        self.settings = settings
        dsn = settings.require_storage()
        options: dict[str, Any] = {
            "pool_pre_ping": True,
            "pool_recycle": 300,
            "hide_parameters": True,
        }
        if dsn.startswith("mysql"):
            options["connect_args"] = {
                "connect_timeout": int(settings.call_timeout_seconds)
            }
        self.engine = create_async_engine(dsn, **options)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.transactions = UnitOfWork(self.sessions)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Bound every transaction and map dependency failures to safe errors."""
        async with self.uow() as session:
            yield session

    @asynccontextmanager
    async def uow(self) -> AsyncIterator[AsyncSession]:
        """Share a task-local transaction and preserve account/session revocation."""
        from retrieval_graph.auth_service import require_active

        async with self.transactions.open(
            require_active, timeout=self.settings.call_timeout_seconds
        ) as session:
            yield session

    async def health(self) -> None:
        """Probe connectivity and migration availability without writing."""
        async with self.session() as session:
            await session.execute(text("SELECT 1"))
            await session.execute(select(DocumentRow.document_id).limit(1))
            await session.execute(select(DocumentRow.vector_target).limit(1))
            await session.execute(select(LibraryRow.legacy_manifest).limit(1))
            await session.execute(select(VersionRow.manifest_hash).limit(1))
            await session.execute(select(TurnRow.turn_id).limit(1))
            await session.execute(select(TurnRow.execution_policy).limit(1))
            await session.execute(select(TurnEventRow.turn_id).limit(1))
            await session.execute(select(MessageRow.message_id).limit(1))
            await session.execute(select(MemorySettingsRow.user_id).limit(1))
            await session.execute(select(MemoryRow.memory_id).limit(1))
            await session.execute(select(IngestJobRow.job_id).limit(1))
            await session.execute(select(LibraryRow.knowledge_base_id).limit(1))
            await session.execute(select(MemberRow.user_id).limit(1))
            await session.execute(select(SourceRow.source_id).limit(1))
            await session.execute(select(ConversationRow.control_mode).limit(1))
            await session.execute(select(MemberRow.can_handle).limit(1))
            await session.execute(select(HandoffRow.case_id).limit(1))
            await session.execute(select(VersionRow.version_id).limit(1))
            await session.execute(select(AccountRow.user_id).limit(1))
            await session.execute(select(LibraryRow.published_index).limit(1))
            await session.execute(select(ConversationRow.index_namespace).limit(1))

    async def claim(
        self, user: str, sha: str, filename: str, kind: str, *, job: tuple[str, str] | None = None, knowledge_model: str | None = None, knowledge_version: str | None = None, lease_deadline=None, processing_lease=None
    ) -> tuple[DocumentRow, bool]:
        """Claim one generation; reject concurrent live imports/deletions."""
        for attempt in range(2):
            try:
                async with self.session() as session:
                    from retrieval_graph.storage.manifests import protect_namespace

                    await protect_namespace(session, user, processing_lease=processing_lease, metadata=self)
                    row = await session.scalar(
                        select(DocumentRow)
                        .where(
                            DocumentRow.user_id == user,
                            DocumentRow.sha256 == sha,
                        )
                        .with_for_update()
                    )
                    now = utcnow()
                    if lease_deadline is not None and lease_deadline <= now:
                        raise AppError("JOB_FENCED", "上游处理任务执行权已失效。", 409)
                    task = None
                    if job is not None:
                        task = await session.scalar(select(IngestJobRow).where(IngestJobRow.job_id == job[0], IngestJobRow.user_id == user).with_for_update())
                        if task is None or task.status != "running" or task.fence != job[1] or task.lease_until is None or task.lease_until <= now:
                            raise AppError("JOB_FENCED", "后台任务执行权已失效。", 409)
                        if task.document_id is not None and (row is None or row.document_id != task.document_id or row.status in {"deleted", "deleting"}):
                            raise AppError("DOCUMENT_REMOVED", "原资料已删除，任务不会自动恢复它。", 409)
                    if row and row.status == "ready":
                        if (row.knowledge_model, row.knowledge_version) != (knowledge_model, knowledge_version):
                            raise AppError("REINDEX_REQUIRED", "相同文件的资料适用范围不同，请显式重新导入。", 409)
                        if row.embedding_version != self.settings.embedding_version:
                            raise AppError(
                                "REINDEX_REQUIRED",
                                "文档使用不同 Embedding 配置，请删除后重新导入。",
                                409,
                            )
                        first = await session.scalar(select(ChunkRow).where(ChunkRow.document_id == row.document_id, ChunkRow.generation == row.generation).order_by(ChunkRow.chunk_index).limit(1))
                        version = first.info.get("chunking_version") if first is not None else None
                        if (version is not None and version != self.settings.chunking_version_for(kind)) or (version is None and self.settings.chunk_strategy != "chars"):
                            raise AppError("REINDEX_REQUIRED", "文档已按另一切分策略入库，请先预览并显式重新导入；原资料未改动。", 409)
                        if task is not None:
                            task.document_id = row.document_id
                        return row, True
                    if row and (
                        row.status == "deleting"
                        or (
                            row.status == "pending"
                            and row.lease_until
                            and row.lease_until > now
                        )
                    ):
                        raise AppError(
                            "DOCUMENT_BUSY", "文档正在处理，请稍后重试。", 409
                        )
                    token = uuid4().hex
                    if row is not None:
                        row.retired_generations = list(
                            dict.fromkeys(
                                [
                                    *row.retired_generations,
                                    row.generation,
                                ]
                            )
                        )
                    if row is None:
                        row = DocumentRow(
                            document_id=uuid4().hex,
                            user_id=user,
                            filename=filename,
                            sha256=sha,
                            source_type=kind,
                            status="pending",
                            generation=token,
                            embedding_version=self.settings.embedding_version,
                        )
                        session.add(row)
                    row.status = "pending"
                    row.knowledge_model, row.knowledge_version = knowledge_model, knowledge_version
                    row.filename, row.source_type = filename, kind
                    row.generation = token
                    row.embedding_version = self.settings.embedding_version
                    from retrieval_graph.storage.manifests import active_config
                    row.vector_target = active_config(self.settings)["vector_target"]
                    row.lease_token = token
                    row.lease_until = now + timedelta(
                        seconds=self.settings.request_timeout_seconds
                        + self.settings.call_timeout_seconds
                        + 5,
                    )
                    if lease_deadline is not None:
                        row.lease_until = min(row.lease_until, lease_deadline)
                    row.last_error = None
                    row.updated_at = now
                    if task is not None:
                        task.document_id = row.document_id
                    await session.flush()
                    return row, False
            except IntegrityError:
                if attempt:
                    raise AppError(
                        "DOCUMENT_BUSY", "文档正在处理，请重试。", 409
                    ) from None
        raise AppError("DOCUMENT_BUSY", "文档正在处理。", 409)

    async def owned(self, user: str, document_id: str) -> DocumentRow:
        """Avoid disclosing another user's resource existence."""
        async with self.session() as session:
            row = await session.scalar(
                select(DocumentRow).where(
                    DocumentRow.document_id == document_id,
                    DocumentRow.user_id == user,
                )
            )
            if row is None:
                raise AppError("NOT_FOUND", "资源不存在。", 404)
            return row

    async def verify_lease(self, user: str, document_id: str, token: str) -> None:
        """Fence stale writers before external writes and at final commit."""
        row = await self.owned(user, document_id)
        if (
            row.status != "pending"
            or row.lease_token != token
            or not row.lease_until
            or row.lease_until <= utcnow()
        ):
            raise AppError("OPERATION_SUPERSEDED", "索引操作已失效，请重新导入。", 409)

    async def save_chunks(self, row: DocumentRow, docs: list[Document]) -> None:
        """Replace only while this ingestion generation still owns the row."""
        async with self.session() as session:
            current = await session.scalar(
                select(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.user_id == row.user_id,
                )
                .with_for_update()
            )
            if (
                current is None
                or current.status != "pending"
                or current.lease_token != row.lease_token
            ):
                raise AppError("OPERATION_SUPERSEDED", "索引操作已失效。", 409)
            await session.execute(
                delete(ChunkRow).where(ChunkRow.document_id == row.document_id)
            )
            session.add_all(
                [
                    ChunkRow(
                        chunk_id=d.metadata["chunk_id"],
                        document_id=row.document_id,
                        user_id=row.user_id,
                        generation=row.generation,
                        text=d.page_content,
                        page_number=d.metadata.get("page_number"),
                        chunk_index=d.metadata["chunk_index"],
                        info={"filename": row.filename, "chunking_version": d.metadata.get("chunking_version"), "chunking_strategy": d.metadata.get("chunking_strategy", "chars"), "knowledge_model": row.knowledge_model, "knowledge_version": row.knowledge_version, "section_path": d.metadata.get("section_path", [])},
                        embedding_model_version=row.embedding_version,
                    )
                    for d in docs
                ]
            )

    async def cleaned_generations(self, row: DocumentRow) -> None:
        """Forget retired generations only after successful scoped cleanup."""
        async with self.session() as session:
            result = await session.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.user_id == row.user_id,
                    DocumentRow.status == "pending",
                    DocumentRow.lease_token == row.lease_token,
                )
                .values(retired_generations=[])
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise AppError("OPERATION_SUPERSEDED", "索引操作已失效。", 409)

    async def finish(self, row: DocumentRow, *, processing_lease=None) -> None:
        """Prevent concurrent deletion or takeover from becoming ready again."""
        async with self.session() as session:
            from retrieval_graph.storage.manifests import protect_namespace

            await protect_namespace(session, row.user_id, processing_lease=processing_lease, metadata=self)
            result = await session.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.user_id == row.user_id,
                    DocumentRow.status == "pending",
                    DocumentRow.lease_token == row.lease_token,
                    DocumentRow.lease_until > utcnow(),
                )
                .values(
                    status="ready",
                    lease_token=None,
                    lease_until=None,
                    updated_at=utcnow(),
                )
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise AppError("OPERATION_SUPERSEDED", "索引已被其他操作取代。", 409)

    async def fail(self, row: DocumentRow, code: str) -> None:
        """Record only a safe error code, without reviving a deleted document."""
        async with self.session() as session:
            await session.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.user_id == row.user_id,
                    DocumentRow.status == "pending",
                    DocumentRow.lease_token == row.lease_token,
                )
                .values(
                    status="failed",
                    last_error=code,
                    lease_token=None,
                    lease_until=None,
                    updated_at=utcnow(),
                )
            )

    async def begin_delete(self, user: str, document_id: str) -> DocumentRow:
        """Immediately hide the document; retain its exact generation for cleanup."""
        async with self.session() as session:
            from retrieval_graph.storage.manifests import protect_namespace

            await protect_namespace(session, user, deletion=True, document_id=document_id)
            row = await session.scalar(
                select(DocumentRow)
                .where(
                    DocumentRow.document_id == document_id,
                    DocumentRow.user_id == user,
                )
                .with_for_update()
            )
            if row is None:
                raise AppError("NOT_FOUND", "资源不存在。", 404)
            if row.status == "deleted":
                return row
            if (
                row.status == "deleting"
                and row.lease_until
                and row.lease_until > utcnow()
            ):
                raise AppError("DOCUMENT_BUSY", "删除正在进行，请稍后重试。", 409)
            row.status = "deleting"
            row.lease_token = uuid4().hex
            row.lease_until = utcnow() + timedelta(
                seconds=self.settings.call_timeout_seconds + 5
            )
            row.updated_at = utcnow()
            return row

    async def finish_delete(self, row: DocumentRow) -> None:
        """Keep a tombstone for idempotency and ownership checks."""
        async with self.session() as session:
            result = await session.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.user_id == row.user_id,
                    DocumentRow.status == "deleting",
                    DocumentRow.lease_token == row.lease_token,
                    DocumentRow.lease_until > utcnow(),
                )
                .values(
                    status="deleted",
                    lease_token=None,
                    lease_until=None,
                    last_error=None,
                    updated_at=utcnow(),
                )
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise AppError("OPERATION_SUPERSEDED", "删除操作已失效。", 409)
            await session.execute(
                delete(ChunkRow).where(ChunkRow.document_id == row.document_id)
            )

    async def schedule_cleanup(self, user: str, document_id: str) -> dict[str, str]:
        """Hide SQL first and use its tombstone as a durable cleanup outbox."""
        async with self.uow():
            row = await self.begin_delete(user, document_id)
            if row.status != "deleted":
                row.lease_until = utcnow()
            return {"document_id": row.document_id, "status": row.status}

    async def cleanup_candidates(self) -> list[str]:
        """Read a bounded eligible page; duplicate broker hints remain harmless."""
        async with self.uow() as session:
            return list(await session.scalars(select(DocumentRow.document_id).where(DocumentRow.status == "deleting", DocumentRow.lease_until <= utcnow()).order_by(DocumentRow.updated_at).limit(25)))

    async def cleanup_dispatched(self, document_id: str) -> None:
        """Rotate published hints so unavailable work cannot starve the next page."""
        async with self.uow() as session:
            await session.execute(update(DocumentRow).where(DocumentRow.document_id == document_id, DocumentRow.status == "deleting", DocumentRow.lease_until <= utcnow()).values(updated_at=utcnow()))

    async def claim_cleanup(self, document_id: str) -> DocumentRow | None:
        """Grant one cleanup fence, after applying retained-version protection."""
        from retrieval_graph.storage.manifests import protect_namespace

        async with self.uow() as session:
            owner = await session.scalar(select(DocumentRow.user_id).where(DocumentRow.document_id == document_id))
            if owner is None:
                return None
            await protect_namespace(session, owner, deletion=True, document_id=document_id)
            row = await session.scalar(select(DocumentRow).where(DocumentRow.document_id == document_id).with_for_update().execution_options(populate_existing=True))
            if row.status != "deleting" or row.lease_until is None or row.lease_until > utcnow():
                return None
            from retrieval_graph.storage.manifests import active_config

            target = row.vector_target
            if target is None:
                job = await session.scalar(select(IngestJobRow).where(IngestJobRow.document_id == document_id, IngestJobRow.user_id == row.user_id, IngestJobRow.status == "completed").limit(1))
                target = job.ingest_profile.get("vector_target") if job and job.ingest_profile else None
            if target is None or target != active_config(self.settings)["vector_target"]:
                row.lease_token = uuid4().hex
                row.lease_until = utcnow() + timedelta(seconds=30)
                row.updated_at, row.last_error = utcnow(), "VERSION_CONFIGURATION_UNAVAILABLE"
            else:
                row.lease_token = uuid4().hex
                row.lease_until = utcnow() + timedelta(seconds=self.settings.call_timeout_seconds + 5)
                return row
        # Commit the bounded backoff before reporting the unsupported target.
        raise AppError("VERSION_CONFIGURATION_UNAVAILABLE", "清理Worker不支持原索引目标，保留删除待办。", 409)

    async def delete_failed(self, row: DocumentRow) -> None:
        """Permit explicit retry immediately after a failed vector cleanup."""
        async with self.session() as session:
            await session.execute(
                update(DocumentRow)
                .where(
                    DocumentRow.document_id == row.document_id,
                    DocumentRow.status == "deleting",
                    DocumentRow.lease_token == row.lease_token,
                )
                .values(last_error="VECTOR_DELETE_FAILED", lease_until=utcnow(), updated_at=utcnow())
            )

    async def list_documents(self, user: str) -> list[dict[str, Any]]:
        """List only owned, non-deleted documents, with authoritative chunk counts."""
        async with self.session() as session:
            rows = (
                await session.execute(
                    select(DocumentRow, func.count(ChunkRow.chunk_id))
                    .outerjoin(
                        ChunkRow,
                        ChunkRow.document_id == DocumentRow.document_id,
                    )
                    .where(DocumentRow.user_id == user, DocumentRow.status != "deleted")
                    .group_by(
                        DocumentRow.document_id,
                    )
                    .order_by(DocumentRow.created_at.desc())
                )
            ).all()
            return [public_document(row, count) for row, count in rows]

    async def document_info(self, user: str, document_id: str) -> dict[str, Any]:
        """Return a single owned document and its authoritative chunk count."""
        row = await self.owned(user, document_id)
        async with self.session() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(ChunkRow)
                .where(
                    ChunkRow.document_id == document_id,
                    ChunkRow.user_id == user,
                )
            )
        return public_document(row, count or 0)

    async def has_scoped_documents(self, user: str) -> bool:
        """Detect tagged knowledge without leaking another user's document labels."""
        user = knowledge_owner(user)
        async with self.session() as session:
            return await session.scalar(select(DocumentRow.document_id).where(DocumentRow.user_id == user, DocumentRow.status == "ready", DocumentRow.embedding_version == self.settings.embedding_version, DocumentRow.knowledge_model.is_not(None)).limit(1)) is not None

    async def ready_generations(self, user: str) -> list[str]:
        """Filter valid generations before vector candidate selection."""
        user = knowledge_owner(user)
        async with self.session() as session:
            from retrieval_graph.storage.manifests import index_conditions
            pinned = await index_conditions(session, user, self.settings)
            return list(
                (
                    await session.scalars(
                        select(DocumentRow.generation).where(
                            DocumentRow.user_id == user,
                            DocumentRow.status == "ready",
                        *scope_conditions(DocumentRow),
                        *pinned,
                            DocumentRow.embedding_version
                            == self.settings.embedding_version,
                        )
                    )
                ).all()
            )

    async def evidence(self, user: str, ids: list[str]) -> list[Document]:
        """Revalidate ready status after recall and before returning citations."""
        user = knowledge_owner(user)
        if not ids:
            return []
        async with self.session() as session:
            from retrieval_graph.storage.manifests import index_conditions
            pinned = await index_conditions(session, user, self.settings)
            rows = (
                await session.scalars(
                    select(ChunkRow)
                    .join(DocumentRow)
                    .where(
                        ChunkRow.user_id == user,
                        DocumentRow.user_id == user,
                        DocumentRow.status == "ready",
                        *scope_conditions(DocumentRow),
                        *pinned,
                        ChunkRow.generation == DocumentRow.generation,
                        DocumentRow.embedding_version
                        == self.settings.embedding_version,
                        ChunkRow.chunk_id.in_(ids),
                    )
                )
            ).all()
            by_id = {
                r.chunk_id: Document(
                    page_content=r.text,
                    metadata={
                        "chunk_id": r.chunk_id,
                        "document_id": r.document_id,
                        "user_id": r.user_id,
                        "filename": r.info["filename"],
                        "knowledge_model": r.info.get("knowledge_model"),
                        "knowledge_version": r.info.get("knowledge_version"),
                        "section_path": r.info.get("section_path", []),
                        "chunking_strategy": r.info.get("chunking_strategy", "chars"),
                        "chunking_version": r.info.get("chunking_version"),
                        "page_number": r.page_number,
                        "chunk_index": r.chunk_index,
                        "generation": r.generation,
                    },
                )
                for r in rows
            }
            return [by_id[i] for i in dict.fromkeys(ids) if i in by_id]

    async def lexical_corpus(
        self, user: str, *, max_chunks: int, max_bytes: int
    ) -> list[Document]:
        """Stream only current owned ready chunks; never silently sample a corpus."""
        user = knowledge_owner(user)
        docs: list[Document] = []
        size = 0
        async with self.session() as session:
            from retrieval_graph.storage.manifests import index_conditions
            pinned = await index_conditions(session, user, self.settings)
            query = (
                select(ChunkRow)
                .join(DocumentRow)
                .where(
                    ChunkRow.user_id == user,
                    DocumentRow.user_id == user,
                    DocumentRow.status == "ready",
                        *scope_conditions(DocumentRow),
                        *pinned,
                    ChunkRow.generation == DocumentRow.generation,
                    DocumentRow.embedding_version == self.settings.embedding_version,
                )
                .order_by(ChunkRow.chunk_id)
                .limit(max_chunks + 1)
                .execution_options(yield_per=128)
            )
            rows = await session.stream_scalars(query)
            try:
                async for row in rows:
                    size += len(row.text.encode("utf-8"))
                    if len(docs) >= max_chunks or size > max_bytes:
                        raise AppError("BM25_CORPUS_LIMIT", "语料超过本地 BM25 上限。")
                    docs.append(
                        Document(
                            page_content=row.text,
                            metadata={
                                "chunk_id": row.chunk_id,
                                "generation": row.generation,
                                "document_id": row.document_id,
                                "user_id": row.user_id,
                                "filename": row.info["filename"],
                                "knowledge_model": row.info.get("knowledge_model"),
                                "knowledge_version": row.info.get("knowledge_version"),
                                "section_path": row.info.get("section_path", []),
                                "chunking_strategy": row.info.get("chunking_strategy", "chars"),
                                "chunking_version": row.info.get("chunking_version"),
                                "page_number": row.page_number,
                                "chunk_index": row.chunk_index,
                            },
                        )
                    )
            finally:
                await rows.close()
        return docs

    async def conversation(
        self, user: str, thread: str, runtime: str, create: bool
    ) -> None:
        """Separate persistent ownership from nonpersistent batch A history."""
        async with self.session() as session:
            if create:
                session.add(
                    ConversationRow(thread_id=thread, user_id=user, runtime_id=runtime)
                )
                return
            row = await session.scalar(
                select(ConversationRow).where(
                    ConversationRow.thread_id == thread,
                    ConversationRow.user_id == user,
                )
            )
            if row is None:
                raise AppError("NOT_FOUND", "会话不存在。", 404)
            if row.runtime_id != runtime:
                raise AppError(
                    "THREAD_STATE_LOST",
                    "服务重启后本批次会话状态不可恢复，请创建新会话。",
                    409,
                )

    async def close(self) -> None:
        """Dispose of pooled connections."""
        await self.engine.dispose()
