"""Authorize and coordinate the preview-to-build knowledge library workflow."""

import asyncio
import json
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, func, select
from sqlalchemy.orm import defer

from retrieval_graph.auth_service import audit
from retrieval_graph.contracts.files import validate_file
from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.knowledge_access import access
from retrieval_graph.knowledge_scope import parse_scope

if TYPE_CHECKING:
    from retrieval_graph.services import RagRuntime
from retrieval_graph.storage.accounts import AccountRow
from retrieval_graph.storage.handoffs import HandoffRow
from retrieval_graph.storage.jobs import public_job_without_content
from retrieval_graph.storage.knowledge import LibraryRow, MemberRow, SourceRow
from retrieval_graph.storage.models import DocumentRow, IngestJobRow, utcnow
from retrieval_graph.storage.versions import VersionRow


class Recipe(BaseModel):
    """Freeze the supported cleaning and splitting settings for the first build."""

    model_config = ConfigDict(extra="forbid")
    cleaning: Literal["basic-v1"] = "basic-v1"
    chunk_strategy: Literal["chars", "structure"] = "structure"
    chunk_size: int = Field(default=1000, ge=100, le=8000)
    chunk_overlap: int = Field(default=150, ge=0)

    @model_validator(mode="after")
    def valid(self) -> "Recipe":
        """Reject overlap that would defeat forward progress."""
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Overlap must be smaller than chunk size")
        return self


class LibraryInput(BaseModel):
    """Accept product metadata without storage identities or credentials."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    recipe: Recipe = Field(default_factory=Recipe)


class MemberInput(BaseModel):
    """Accept only supported roles for an existing configured user."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    user_id: str = Field(min_length=1, max_length=128)
    role: Literal["admin", "editor", "reader"]


class BuildInput(BaseModel):
    """Bind explicit construction to the exact previewed input and recipe."""

    model_config = ConfigDict(extra="forbid")
    preview_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


def library_view(row: LibraryRow, role: str) -> dict[str, Any]:
    """Project metadata without leaking storage principals."""
    return dict(knowledge_base_id=row.knowledge_base_id, name=row.name,
                description=row.description, role=role, owner_id=row.owner_id,
                recipe=row.recipe, status=row.status)


class KnowledgeService:
    """Use existing fenced ingestion and retain authorization in the application."""

    def __init__(self, runtime: "RagRuntime"):
        """Reuse shared runtime lifecycle; never mutate global splitter settings."""
        self.runtime = runtime
        self.metadata = runtime.metadata

    async def access(self, session: Any, user: str, kb: str, permission: str = "read", *, lock: bool = False) -> tuple[LibraryRow, str]:
        """Check current membership; lock the library first for serialized mutations."""
        return await access(session, user, kb, permission, lock=lock)

    async def authorize(self, user: str, kb: str, permission: str = "read") -> str:
        """Return the current role for request and post-execution checks."""
        async with self.metadata.uow() as session:
            _, role = await self.access(session, user, kb, permission)
            return role

    async def create(self, user: str, body: LibraryInput) -> dict[str, Any]:
        """Create a private library with its immutable owner administrator."""
        async with self.metadata.uow() as session:
            count = await session.scalar(select(func.count()).select_from(LibraryRow).where(LibraryRow.owner_id == user, LibraryRow.status == "active"))
            if count and count >= 20:
                raise AppError("LIBRARY_LIMIT", "首批每位用户最多20个知识库。", 409)
            row = LibraryRow(knowledge_base_id=uuid4().hex, owner_id=user, name=body.name,
                             description=body.description, recipe=body.recipe.model_dump(), status="active")
            session.add(row)
            await session.flush()
            session.add(MemberRow(knowledge_base_id=row.knowledge_base_id, user_id=user, role="admin"))
            return library_view(row, "admin")

    async def listing(self, user: str) -> list[dict[str, Any]]:
        """Return only libraries with a current membership."""
        async with self.metadata.uow() as session:
            rows = await session.execute(select(LibraryRow, MemberRow.role).join(MemberRow).where(MemberRow.user_id == user, LibraryRow.status == "active").order_by(LibraryRow.created_at.desc()).limit(100))
            return [library_view(row, role) for row, role in rows]

    async def members(self, user: str, kb: str) -> list[dict[str, Any]]:
        """Restrict membership enumeration to administrators."""
        async with self.metadata.uow() as session:
            await self.access(session, user, kb, "admin")
            rows = await session.scalars(select(MemberRow).where(MemberRow.knowledge_base_id == kb))
            return [dict(user_id=row.user_id, role=row.role, can_handle=row.can_handle) for row in rows]

    async def member(self, user: str, kb: str, target: str, role: str | None) -> None:
        """Serialize grants/revocations and protect the original owner from removal."""
        if role is not None and self.runtime.settings.auth_mode == "dev" and (target not in self.runtime.settings.dev_auth_tokens.values() or target.startswith(("kb:", "kbs:"))):
            raise AppError("UNKNOWN_MEMBER", "用户未配置登录身份。", 422)
        async with self.metadata.uow() as session:
            library, _ = await self.access(session, user, kb, "admin", lock=True)
            if role is not None and self.runtime.settings.auth_mode == "session":
                account=await session.get(AccountRow,target)
                if account is None or not account.enabled:
                    raise AppError("UNKNOWN_MEMBER","需要有效的已配置账号。",422)
            audit(session,user,"knowledge_member",kb,target=target,role=role)
            if target == library.owner_id:
                raise AppError("OWNER_PROTECTED", "不能移除或修改知识库创建者角色。", 409)
            row = await session.get(MemberRow, (kb, target))
            if role is None:
                if row:
                    await session.delete(row)
            elif row:
                row.role = role
            else:
                session.add(MemberRow(knowledge_base_id=kb, user_id=target, role=role))

    async def upload(self, user: str, kb: str, filename: str, content: bytes, model: str | None = None, version: str | None = None) -> dict[str, Any]:
        """Retain an original once per library without calling the embedding provider."""
        scope = parse_scope(model, version)
        name, kind = validate_file(filename, content, self.runtime.settings)
        digest = sha256(content).hexdigest()
        async with self.metadata.uow() as session:
            library, _ = await self.access(session, user, kb, "write", lock=True)
            existing = await session.scalar(select(SourceRow).where(SourceRow.knowledge_base_id == kb, SourceRow.sha256 == digest))
            if existing:
                requested = scope.model_dump() if scope else {"knowledge_model": None, "knowledge_version": None}
                if any(existing.profile.get(key) != value for key, value in requested.items()):
                    raise AppError("SOURCE_SCOPE_CONFLICT", "相同原件已使用其他型号/版本范围，请核对已有原件。", 409)
                return self.source_view(existing)
            count, size = (await session.execute(select(func.count(), func.coalesce(func.sum(SourceRow.size_bytes), 0)).where(SourceRow.knowledge_base_id == kb))).one()
            if count >= 100 or size + len(content) > 100 * 1024 * 1024:
                raise AppError("LIBRARY_CAPACITY", "首批每库最多100份原文件，总量100MiB。", 413)
            values = self.runtime.settings.model_dump()
            values.update(Recipe.model_validate(library.recipe).model_dump(exclude={"cleaning"}))
            options = type(self.runtime.settings).model_validate(values)
            profile = IngestProfile.capture(options, model, version, source_type=kind).model_dump()
            row = SourceRow(source_id=uuid4().hex, knowledge_base_id=kb, uploaded_by=user,
                            filename=name, sha256=digest, content=content, size_bytes=len(content), profile=profile)
            session.add(row)
            return self.source_view(row)

    @staticmethod
    def source_view(row: SourceRow) -> dict[str, Any]:
        """Expose immutable source/configuration identities without file bytes."""
        return dict(source_id=row.source_id, filename=row.filename, sha256=row.sha256,
                    bytes=row.size_bytes, job_id=row.job_id, profile=row.profile)

    async def source(self, user: str, kb: str, source: str, permission: str = "read") -> SourceRow:
        """Read an owned source only after checking its library membership."""
        async with self.metadata.uow() as session:
            await self.access(session, user, kb, permission)
            row = await session.scalar(select(SourceRow).where(SourceRow.knowledge_base_id == kb, SourceRow.source_id == source))
            if row is None:
                raise AppError("NOT_FOUND", "资料不存在或不可访问。", 404)
            return row

    async def sources(self, user: str, kb: str) -> list[dict[str, Any]]:
        """Join authoritative job status to source metadata without exposing payloads."""
        async with self.metadata.uow() as session:
            await self.access(session, user, kb)
            rows = await session.execute(select(SourceRow, IngestJobRow).options(defer(SourceRow.content), defer(IngestJobRow.content)).outerjoin(IngestJobRow, SourceRow.job_id == IngestJobRow.job_id).where(SourceRow.knowledge_base_id == kb).order_by(SourceRow.created_at.desc()))
            return [{**self.source_view(row), "job": {**public_job_without_content(job), "can_retry": job.status == "failed" and job.last_error != "DOCUMENT_REMOVED" and job.expires_at > utcnow() and job.attempts < 3} if job else None} for row, job in rows]

    def inspect(self, row: SourceRow) -> dict[str, Any]:
        """Run the same bounded parser/splitter used by the worker, without models."""
        from retrieval_graph.ingestion.loaders import load_pages, make_chunks

        options = IngestProfile.model_validate(row.profile).settings_for(self.runtime.settings)
        pages = load_pages(row.content, row.profile["source_type"], options)
        chunks = make_chunks(pages, row.source_id, "kb:" + row.knowledge_base_id, row.filename, "0" * 32, options)
        warnings = []
        empty = [number for number, text in pages if not text]
        if empty:
            warnings.append("存在无文本页，可能需要OCR或人工检查。")
        if any("\ufffd" in text for _, text in pages):
            warnings.append("存在替换字符，请核对原文件编码。")
        fingerprint = sha256(json.dumps({"source": row.sha256, "profile": row.profile, "parser": "pypdf-text-v1", "cleaning": "basic-v1"}, sort_keys=True).encode()).hexdigest()
        return dict(preview_hash=fingerprint, cleaning="basic-v1", pages=len(pages), empty_pages=empty,
                    characters=sum(len(text) for _, text in pages), chunk_count=len(chunks), warnings=warnings,
                    preview_truncated=len(chunks) > 20,
                    chunks=[dict(text=chunk.page_content, page_number=chunk.metadata["page_number"], section_path=chunk.metadata.get("section_path", []), chunk_index=chunk.metadata["chunk_index"]) for chunk in chunks[:20]])

    async def preview(self, user: str, kb: str, source: str) -> dict[str, Any]:
        """Recheck membership after CPU parsing before exposing source text."""
        row = await self.source(user, kb, source)
        result = await asyncio.to_thread(self.inspect, row)
        await self.authorize(user, kb)
        return result

    async def build(self, user: str, kb: str, source: str, fingerprint: str) -> dict[str, Any]:
        """Require preview agreement and queue the immutable source profile."""
        if not self.runtime.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "请启用后台导入并启动Linux Worker。", 409)
        async with self.metadata.uow() as session:
            await self.access(session,user,kb,"write",lock=True)
            version = await session.scalar(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(1))
            if version:
                raise AppError("VERSION_WORKFLOW_REQUIRED", "请通过版本构建索引，避免覆盖已有会话资料。",409)
        row = await self.source(user, kb, source, "write")
        preview = await asyncio.to_thread(self.inspect, row)
        if fingerprint != preview["preview_hash"]:
            raise AppError("PREVIEW_STALE", "配置或原文件已变化，请重新预览。", 409)
        async with self.metadata.uow() as session:
            await self.access(session, user, kb, "write", lock=True)
            if await session.scalar(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(1)):
                raise AppError("VERSION_WORKFLOW_REQUIRED","请通过版本构建索引。",409)
            current = await session.get(SourceRow, source)
            if current is None or current.knowledge_base_id != kb:
                raise AppError("NOT_FOUND", "资料已移除。", 404)
            job = await self.runtime.ingest_jobs.store.submit("kb:" + kb, row.filename, row.content, row.profile)
            current.job_id = job["job_id"]
            return job

    async def delete_index(self, user: str, kb: str, document: str) -> dict[str, str]:
        """Hide the index atomically with authorization, then clean vectors unlocked."""
        async with self.metadata.uow() as session:
            await self.access(session, user, kb, "write", lock=True)
            if await session.scalar(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(1)):
                raise AppError("VERSION_RETAINED", "版本保留期间不能删除原索引。", 409)
            if not self.runtime.settings.legacy_sync_enabled:
                return await self.metadata.schedule_cleanup("kb:" + kb, document)
            row = await self.metadata.begin_delete("kb:" + kb, document)
        return await self.runtime.ingestion().cleanup_document(row)

    async def remove_source(self, user: str, kb: str, source: str) -> None:
        """Require quiescent tasks and explicit index deletion before dropping originals."""
        row = await self.source(user, kb, source, "write")
        async with self.metadata.uow() as session:
            await self.access(session, user, kb, "write", lock=True)
            versions = (await session.scalars(select(VersionRow).where(VersionRow.knowledge_base_id == kb))).all()
            if any(any(item["source_id"] == source for item in v.sources) for v in versions):
                raise AppError("SOURCE_PINNED", "原件已绑定保留版本，不能直接删除。",409)
            job = await session.get(IngestJobRow, row.job_id) if row.job_id else None
            if job and job.status in {"queued", "running"}:
                raise AppError("BUILD_ACTIVE", "请等待构建结束后删除资料。", 409)
            doc = await session.scalar(select(DocumentRow).where(DocumentRow.user_id == "kb:" + kb, DocumentRow.sha256 == row.sha256))
            if doc and doc.status != "deleted":
                raise AppError("INDEX_EXISTS", "请先删除此资料的索引，再删除原文件。", 409)
            if job:
                job.content = None
                job.status = "expired"
                job.last_error = "DOCUMENT_REMOVED"
            await session.execute(delete(SourceRow).where(SourceRow.source_id == source, SourceRow.knowledge_base_id == kb))

    async def remove(self, user: str, kb: str) -> None:
        """Archive an empty library; require explicit source cleanup first."""
        async with self.metadata.uow() as session:
            row, _ = await self.access(session, user, kb, "admin", lock=True)
            count = await session.scalar(select(func.count()).select_from(SourceRow).where(SourceRow.knowledge_base_id == kb))
            if count:
                raise AppError("LIBRARY_NOT_EMPTY", "请先删除库内资料和索引。", 409)
            pending = await session.scalar(select(HandoffRow.case_id).where(HandoffRow.knowledge_base_id == kb, HandoffRow.status.in_(["waiting", "human"])).limit(1))
            if pending:
                raise AppError("HANDOFF_ACTIVE", "请先处理并结案库内的人工事项。", 409)
            row.status = "archived"
