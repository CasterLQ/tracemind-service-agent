"""Persist source-bound graph candidates with the existing authorization and lock order."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

from sqlalchemy import select

from retrieval_graph.contracts.knowledge_graph import (
    GraphProfile,
    GraphSource,
    fingerprint,
)
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.storage.manifests import digest, verify_hash
from retrieval_graph.storage.models import ChunkRow, DocumentRow, utcnow
from retrieval_graph.storage.graph_models import GraphExtractionRow
from retrieval_graph.storage.processing import ProcessingJobs
from retrieval_graph.storage.versions import VersionRow


@dataclass(frozen=True)
class GraphLease:
    """Prove ownership of a short-lived extraction attempt."""

    unit_id: str
    fence: str
    actor: str


def unit_view(row):
    """Return a private candidate and its processing provenance after authorization."""
    return {
        key: getattr(row, key)
        for key in (
            "unit_id",
            "knowledge_base_id",
            "version_id",
            "chunk_id",
            "input_hash",
            "source",
            "profile",
            "status",
            "attempts",
            "http_calls",
            "result",
            "raw_output",
            "usage",
            "last_error",
        )
    }


class GraphExtractionStore:
    """Reuse SQL transactions, existing membership and account-version checks."""

    def __init__(self, metadata):
        self.metadata = metadata
        self.accounts = ProcessingJobs(metadata)

    async def source(
        self, session, actor, kb, version_id, chunk_id, permission="write"
    ):
        """Lock library, version and source rows before revalidating exact chunk identity."""
        credential = await self.accounts._account(session, actor)
        await access(session, actor, kb, permission, lock=True)
        version = await session.scalar(
            select(VersionRow)
            .where(VersionRow.version_id == version_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if version is None or version.knowledge_base_id != kb:
            raise AppError("NOT_FOUND", "知识版本不存在或不可访问。", 404)
        manifest = verify_hash(version)
        fact = next(
            (
                doc
                for doc in manifest["documents"]
                if any(c["chunk_id"] == chunk_id for c in doc["chunks"])
            ),
            None,
        )
        if fact is None:
            raise AppError("NOT_FOUND", "分块不属于指定资料版本。", 404)
        doc = await session.scalar(
            select(DocumentRow)
            .where(DocumentRow.document_id == fact["document_id"])
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        chunk = await session.scalar(
            select(ChunkRow)
            .where(ChunkRow.chunk_id == chunk_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            doc is None
            or chunk is None
            or doc.status != "ready"
            or doc.user_id != "kb:" + version_id
            or chunk.user_id != doc.user_id
            or chunk.document_id != doc.document_id
            or doc.generation != fact["generation"]
            or chunk.generation != doc.generation
        ):
            raise AppError("GRAPH_SOURCE_CHANGED", "图谱抽取来源已变化。", 409)
        expected = next(
            c["sha256"] for c in fact["chunks"] if c["chunk_id"] == chunk_id
        )
        actual = digest(
            {
                "text": chunk.text,
                "metadata": chunk.info,
                "page": chunk.page_number,
                "index": chunk.chunk_index,
            }
        )
        if expected != actual or doc.sha256 != fact["sha256"]:
            raise AppError("GRAPH_SOURCE_CHANGED", "原文分块指纹已变化。", 409)
        if not doc.knowledge_model or not doc.knowledge_version:
            raise AppError("GRAPH_SCOPE_PENDING", "请先确认资料型号和手册版本。", 409)
        source = GraphSource(
            knowledge_base_id=kb,
            version_id=version_id,
            manifest_hash=manifest.get("graph", {}).get("source_manifest_hash", version.manifest_hash),
            source_id=fact["source_id"],
            source_sha256=fact["sha256"],
            document_id=doc.document_id,
            generation=doc.generation,
            chunk_id=chunk_id,
            chunk_hash=actual,
            filename=doc.filename,
            page_number=chunk.page_number,
            knowledge_model=doc.knowledge_model,
            knowledge_version=doc.knowledge_version,
            text=chunk.text,
        )
        return source, credential

    async def chunks(self, actor, kb, version_id):
        """List only the authorized immutable version's planned extraction units."""
        async with self.metadata.uow() as session:
            await self.accounts._account(session, actor)
            await access(session, actor, kb, "write", lock=True)
            version = await session.get(VersionRow, version_id)
            if version is None or version.knowledge_base_id != kb:
                raise AppError("NOT_FOUND", "知识版本不存在或不可访问。", 404)
            return [
                c["chunk_id"]
                for doc in verify_hash(version)["documents"]
                for c in doc["chunks"]
            ]

    async def prepare(self, actor, kb, version_id, chunk_id, profile: GraphProfile):
        """Reuse a stable actor/config/source identity without resetting durable request usage."""
        if not profile.scope_confirmed:
            raise AppError(
                "GRAPH_SCOPE_PENDING", "请先核验并确认资料型号和手册版本。", 409
            )
        async with self.metadata.uow() as session:
            source, credential = await self.source(
                session, actor, kb, version_id, chunk_id
            )
            inputs = fingerprint(
                [source.model_dump(), profile.model_dump(), actor, credential]
            )
            unit_id = inputs[:32]
            row = await session.get(GraphExtractionRow, unit_id)
            if row is None:
                row = GraphExtractionRow(
                    unit_id=unit_id,
                    knowledge_base_id=kb,
                    version_id=version_id,
                    chunk_id=chunk_id,
                    actor=actor,
                    actor_version=credential,
                    input_hash=inputs,
                    source=source.model_dump(),
                    profile=profile.model_dump(),
                    status="pending",
                    attempts=0,
                    http_calls=0,
                    usage=[],
                )
                session.add(row)
                await session.flush()
            return unit_view(row)

    async def _row(self, session, actor, unit_id, permission="write"):
        row = await session.get(GraphExtractionRow, unit_id)
        if row is None:
            raise AppError("NOT_FOUND", "抽取单元不存在。", 404)
        source, credential = await self.source(
            session,
            actor,
            row.knowledge_base_id,
            row.version_id,
            row.chunk_id,
            permission,
        )
        row = await session.scalar(
            select(GraphExtractionRow)
            .where(GraphExtractionRow.unit_id == unit_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if source.model_dump() != row.source:
            raise AppError("GRAPH_SOURCE_CHANGED", "抽取单元来源快照已变化。", 409)
        if permission == "write" and (
            actor != row.actor or credential != row.actor_version
        ):
            raise AppError("NOT_FOUND", "抽取单元执行身份已变化。", 404)
        return row

    async def detail(self, actor, unit_id):
        async with self.metadata.uow() as session:
            return unit_view(await self._row(session, actor, unit_id, "read"))

    async def claim(self, actor, unit_id):
        async with self.metadata.uow() as session:
            row = await self._row(session, actor, unit_id)
            if row.status == "completed" or (
                row.status == "running"
                and row.lease_until
                and row.lease_until > utcnow()
            ):
                return None
            if row.attempts >= 3:
                raise AppError("GRAPH_RETRY_LIMIT", "该抽取单元已达到重试上限。", 409)
            row.status, row.fence = "running", uuid4().hex
            row.attempts += 1
            row.lease_until = utcnow() + timedelta(seconds=300)
            row.updated_at = utcnow()
            return GraphLease(row.unit_id, row.fence, actor)

    async def _guard(self, session, lease):
        row = await self._row(session, lease.actor, lease.unit_id)
        if (
            row.status != "running"
            or row.fence != lease.fence
            or row.lease_until is None
            or row.lease_until <= utcnow()
        ):
            raise AppError("GRAPH_SUPERSEDED", "抽取执行权已失效。", 409)
        return row

    async def reserve(self, lease, maximum):
        """Charge a supplier HTTP attempt before transport and recheck source authority."""
        async with self.metadata.uow() as session:
            row = await self._guard(session, lease)
            if row.http_calls >= maximum:
                raise AppError(
                    "GRAPH_HTTP_LIMIT", "该抽取单元已达到HTTP请求上限。", 429
                )
            row.http_calls += 1
            row.updated_at = utcnow()

    async def complete(self, lease, result, usage, raw_output=None):
        async with self.metadata.uow() as session:
            row = await self._guard(session, lease)
            row.result, row.raw_output = result, raw_output
            row.usage = [*row.usage, usage]
            row.status, row.last_error = "completed", None
            row.fence = row.lease_until = None
            row.updated_at = utcnow()

    async def fail(self, lease, code, usage, raw_output=None):
        """Record failure by fence even after revocation, without storing an uncommitted candidate."""
        async with self.metadata.uow() as session:
            row = await session.scalar(
                select(GraphExtractionRow)
                .where(GraphExtractionRow.unit_id == lease.unit_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                row is None
                or row.status != "running"
                or row.fence != lease.fence
                or row.lease_until is None
                or row.lease_until <= utcnow()
            ):
                return
            row.status, row.last_error = "failed", code
            row.raw_output = raw_output
            row.usage = [*row.usage, usage]
            row.fence = row.lease_until = None
            row.updated_at = utcnow()
