"""Build shadow indexes and gate explicit, auditable library publication."""

import asyncio
import json
from contextlib import asynccontextmanager
from hashlib import sha256
from typing import Any, AsyncIterator, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.auth_service import audit
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import library_index
from retrieval_graph.knowledge_identity import index_scope, knowledge_actor, session_owner
from retrieval_graph.knowledge_service import KnowledgeService
from retrieval_graph.offline.quality import QualityChecker
from retrieval_graph.search.hybrid import SearchService
from retrieval_graph.storage.handoffs import HandoffEventRow, HandoffRow
from retrieval_graph.storage.knowledge import LibraryRow, MemberRow, SourceRow
from retrieval_graph.storage.manifests import ensure_legacy_manifest, freeze_initial, require_configuration, verify_documents, verify_hash
from retrieval_graph.storage.models import (
    DocumentRow,
    MessageRow,
    TurnRow,
    utcnow,
)
from retrieval_graph.storage.versions import FeedbackRow, ReleaseRow, VersionRow


class Sample(BaseModel):
    """Bind a regression question to an expected immutable source."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=1000)
    source_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class VersionInput(BaseModel):
    """Select originals and a small retrieval regression set."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)
    source_ids: list[str] = Field(min_length=1, max_length=100)
    samples: list[Sample] = Field(min_length=1, max_length=25)


class ReviewInput(BaseModel):
    """Record an explicit human review rather than infer semantic correctness."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    note: str = Field(min_length=1, max_length=2000)
    graph_content_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class PublishInput(BaseModel):
    """Compare the observed active pointer before publication or rollback."""

    model_config = ConfigDict(extra="forbid")
    expected_current: str | None


class FeedbackInput(BaseModel):
    """Consent to sharing a bounded snapshot of one's own turn."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    thread_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    turn_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    rating: Literal["helpful", "incorrect", "missing"]
    comment: str = Field(default="", max_length=2000)


class ResolutionInput(ReviewInput):
    """Optionally turn an admitted failure into a retrieval regression sample."""

    sample: Sample | None = None


class SolutionInput(ReviewInput):
    """Require reviewed reusable wording instead of blindly copying a chat."""

    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=8000)


class VersionService:
    """Reuse library locks, SQL fencing and existing immutable worker profiles."""

    def __init__(self, knowledge: KnowledgeService):
        """Share application lifecycle and resource authorization."""
        self.k = knowledge
        self.r = knowledge.runtime
        self.metadata = knowledge.metadata

    @asynccontextmanager
    async def scope(self, user: str, kb: str, thread: str | None = None) -> AsyncIterator[str]:
        """Resolve a trusted persistent binding before any evidence read."""
        async with self.metadata.uow() as session:
            library, _ = await self.k.access(session, user, kb, lock=True)
            namespace = library.published_index or kb
            if thread:
                conversation = await self.r.conversations._thread(session, session_owner(kb, user), thread)
                namespace = conversation.index_namespace or kb
            namespace = await library_index(session, user, kb, namespace)
            if namespace != kb:
                version = await session.get(VersionRow, namespace)
                manifest = await ensure_legacy_manifest(session, version, self.r.settings, persist=False)
                require_configuration(manifest, self.r.settings)
            elif library.legacy_manifest is not None:
                require_configuration(library.legacy_manifest, self.r.settings)
        token = index_scope.set((kb, namespace))
        actor_token = knowledge_actor.set(user)
        try:
            yield namespace
        finally:
            index_scope.reset(token)
            knowledge_actor.reset(actor_token)

    async def row(self, session: AsyncSession, user: str, kb: str, version: str, permission: str = "read") -> VersionRow:
        """Lock the library first and reject cross-library version identifiers."""
        await self.k.access(session, user, kb, permission, lock=True)
        row = await session.scalar(select(VersionRow).where(VersionRow.version_id == version).with_for_update().execution_options(populate_existing=True))
        if row is None or row.knowledge_base_id != kb:
            raise AppError("NOT_FOUND", "知识版本不存在。", 404)
        return row

    @staticmethod
    def view(row: VersionRow) -> dict[str, Any]:
        """Expose immutable manifests and recorded gate evidence."""
        return {"version_id": row.version_id, "name": row.name, "sources": row.sources,
                "samples": row.samples, "check": row.check, "review_note": row.review_note,
                "reviewer_id": row.reviewer_id, "created_at": row.created_at.isoformat()+"Z",
                "manifest": row.manifest, "manifest_hash": row.manifest_hash, "manifest_revision": row.manifest_revision,
                "review_manifest_hash": row.review_manifest_hash, "reviewed_at": row.reviewed_at.isoformat()+"Z" if row.reviewed_at else None}

    async def listing(self, user: str, kb: str) -> dict[str, Any]:
        """Return bounded versions and the currently published pointer."""
        async with self.metadata.uow() as session:
            library, _ = await self.k.access(session, user, kb)
            rows = (await session.scalars(select(VersionRow).where(VersionRow.knowledge_base_id == kb).order_by(VersionRow.created_at.desc()).limit(50))).all()
            releases = (await session.scalars(select(ReleaseRow).where(ReleaseRow.knowledge_base_id == kb).order_by(ReleaseRow.created_at.desc()).limit(20))).all()
            return {"current": library.published_index, "legacy_manifest": library.legacy_manifest, "versions": [self.view(row) for row in rows], "releases": [{"previous":row.previous_id,"target":row.target_id,"actor":row.actor_id,"created_at":row.created_at.isoformat()+"Z", "manifest_hash":row.manifest_hash, "review":row.review} for row in releases]}

    async def create(self, user: str, kb: str, body: VersionInput) -> dict[str, Any]:
        """Freeze originals and profiles; do not touch the serving index."""
        async with self.metadata.uow() as session:
            library, _ = await self.k.access(session, user, kb, "write", lock=True)
            await freeze_initial(session, library, self.r.settings)
            existing = (await session.scalars(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(50))).all()
            if len(existing) >= 50:
                raise AppError("VERSION_LIMIT", "首版每库最多50个保留版本。", 409)
            ids = list(dict.fromkeys(body.source_ids))
            if any(s.source_id not in ids for s in body.samples):
                raise AppError("INVALID_SAMPLE", "期望来源须在本版原件清单内。", 422)
            sources = []
            for sid in ids:
                source = await session.get(SourceRow, sid)
                if source is None or source.knowledge_base_id != kb:
                    raise AppError("NOT_FOUND", "原文件不存在。", 404)
                sources.append({"source_id":sid, "sha256":source.sha256,"filename":source.filename,"profile":source.profile,"job_id":None})
            row = VersionRow(version_id=uuid4().hex,knowledge_base_id=kb,name=body.name,sources=sources,samples=[s.model_dump() for s in body.samples],check={},review_note="")
            session.add(row)
            await session.flush()
            return self.view(row)

    @staticmethod
    def fingerprint(row: VersionRow) -> str:
        """Bind build confirmation to all immutable source and profile inputs."""
        return sha256(json.dumps([{k:v for k,v in item.items() if k != "job_id"} for item in row.sources],sort_keys=True,ensure_ascii=False).encode()).hexdigest()

    async def preview(self, user: str, kb: str, version: str) -> dict[str, Any]:
        """Parse all pinned originals and expose a bounded slice before embedding."""
        async with self.metadata.uow() as session:
            row=await self.row(session,user,kb,version,"write")
        previews=[]
        remaining=20
        for item in row.sources:
            source=await self.k.source(user,kb,item["source_id"],"write")
            result=await asyncio.to_thread(self.k.inspect,source)
            chunks=result["chunks"][:remaining]
            remaining-=len(chunks)
            previews.append({"filename":source.filename,"chunk_count":result["chunk_count"],"warnings":result["warnings"],"chunks":chunks})
        await self.k.authorize(user,kb,"write")
        return {"preview_hash":self.fingerprint(row),"sources":previews}

    async def build(self, user: str, kb: str, version: str, fingerprint: str) -> dict[str, Any]:
        """Submit idempotent jobs under the version's independent owner."""
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"write")
            if row.manifest is not None or row.review_note or await session.scalar(select(ReleaseRow.release_id).where(ReleaseRow.target_id == version).limit(1).with_for_update()):
                raise AppError("VERSION_SEALED", "已审阅或发布的版本不能原地重建。",409)
        if not self.r.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "请启用后台导入。", 409)
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"write")
            if row.manifest is not None or row.review_note or await session.scalar(select(ReleaseRow.release_id).where(ReleaseRow.target_id == version).limit(1).with_for_update()):
                raise AppError("VERSION_SEALED", "已审阅或发布的版本不能原地重建。",409)
            row.manifest, row.manifest_hash = None, None
            row.check = {"passed":False}
            if fingerprint != self.fingerprint(row):
                raise AppError("PREVIEW_STALE","请重新预览本版原件与切分。",409)
            manifest = []
            for item in row.sources:
                if item.get("job_id"):
                    job=await self.r.ingest_jobs.store.detail("kb:"+version,item["job_id"])
                    if job["status"] == "failed" and not row.review_note:
                        await self.r.ingest_jobs.retry("kb:"+version,item["job_id"])
                    elif job["status"] == "expired" and not row.review_note:
                        source=await session.get(SourceRow,item["source_id"])
                        if source is None:
                            raise AppError("SOURCE_CHANGED","原件不存在。",409)
                        await self.r.ingest_jobs.store.submit("kb:"+version,item["filename"],source.content,item["profile"])
                    manifest.append(item)
                    continue
                source = await session.get(SourceRow,item["source_id"])
                if source is None or source.sha256 != item["sha256"]:
                    raise AppError("SOURCE_CHANGED", "原件已变化。",409)
                job = await self.r.ingest_jobs.store.submit("kb:"+version,item["filename"],source.content,item["profile"])
                manifest.append(item | {"job_id":job["job_id"]})
            row.sources = manifest
            return self.view(row)

    async def ready(self, row: VersionRow) -> dict[str, str]:
        """Require every pinned job and document generation to remain ready."""
        documents = {}
        async with self.metadata.uow() as session:
            if row.manifest is not None:
                manifest = verify_hash(row)
                require_configuration(manifest, self.r.settings)
                await verify_documents(session, manifest)
                from retrieval_graph.storage.graph_snapshots import verify_graph
                await verify_graph(session, row)
                return {item["source_id"]:item["document_id"] for item in manifest["documents"]}
            for item in row.sources:
                if not item.get("job_id"):
                    raise AppError("VERSION_NOT_READY", "请先构建全部原件。",409)
                job = await self.r.ingest_jobs.store.detail("kb:"+row.version_id,item["job_id"])
                doc = await session.get(DocumentRow,job.get("document_id")) if job.get("document_id") else None
                if job["status"] != "completed" or doc is None or doc.status != "ready" or doc.user_id != "kb:"+row.version_id or doc.embedding_version != self.r.settings.embedding_version:
                    raise AppError("VERSION_NOT_READY", "构建未完成或索引不可用。",409)
                documents[item["source_id"]] = doc.document_id
        return documents

    async def check(self, user: str, kb: str, version: str) -> dict[str, Any]:
        """Run bounded dense retrieval; retain failures without publishing."""
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"write")
            if row.review_note:
                raise AppError("VERSION_REVIEWED", "已审阅版本的检查记录固定。",409)
            check_token = uuid4().hex
            row.check = {"attempt":check_token,"passed":False}
        docs = await self.ready(row)
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"write")
            await ensure_legacy_manifest(session, row, self.r.settings)
            manifest_hash = row.manifest_hash
        sources_fingerprint = json.dumps(row.sources, sort_keys=True)
        search = SearchService(self.r.settings, self.metadata, self.r.vectors, self.r.embedding_client)
        results = await QualityChecker(search).check("kb:"+version, row.sources, row.samples, docs)
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"write")
            if row.review_note:
                raise AppError("VERSION_REVIEWED", "检查期间版本已被审阅。",409)
            if row.check.get("attempt") != check_token:
                raise AppError("CHECK_CHANGED","已有更新的检查，请刷新结果。",409)
            if json.dumps(row.sources, sort_keys=True) != sources_fingerprint or await self.ready(row) != docs:
                raise AppError("CHECK_CHANGED", "检查期间构建输入或索引已变化。", 409)
            if row.manifest_hash != manifest_hash:
                raise AppError("CHECK_CHANGED", "版本清单已变化。", 409)
            row.check = {"schema_version":2, "passed":bool(results) and all(r["hit"] for r in results),"samples":results,"kind":"retrieval_source_hit", "manifest_hash":manifest_hash, "dataset_hash":sha256(json.dumps(row.samples,sort_keys=True).encode()).hexdigest(), "evaluator":"source-hit-v1", "mode":"dense", "semantic_review":None}
            return self.view(row)

    async def review(self, user: str, kb: str, version: str, body: ReviewInput) -> dict[str, Any]:
        """Require explicit administrator review after retrieval checks."""
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"admin")
            if not row.check.get("passed"):
                raise AppError("CHECK_REQUIRED", "检索样本尚未全部通过。",409)
            verify_hash(row)
            if row.manifest.get("graph") and body.graph_content_hash != row.manifest["graph"]["content_hash"]:
                raise AppError("GRAPH_REVIEW_REQUIRED", "请显式确认当前图谱内容哈希并填写审阅说明。", 409)
            if row.check.get("manifest_hash") != row.manifest_hash:
                raise AppError("CHECK_CHANGED", "检查报告不属于当前封存清单。", 409)
            await self.ready(row)
            row.review_note,row.reviewer_id = body.note,user
            row.review_manifest_hash, row.reviewed_at = row.manifest_hash, utcnow()
            return self.view(row)

    async def publish(self, user: str, kb: str, version: str, body: PublishInput) -> dict[str, Any]:
        """Atomically replace the pointer after gate and readiness checks."""
        async with self.metadata.uow() as session:
            row = await self.row(session,user,kb,version,"admin")
            library,_ = await self.k.access(session,user,kb,"admin")
            if not row.check.get("passed") or not row.review_note:
                raise AppError("RELEASE_GATE", "须通过样本检查并完成人工审阅。",409)
            verify_hash(row)
            if row.review_manifest_hash != row.manifest_hash or row.check.get("manifest_hash") != row.manifest_hash:
                raise AppError("RELEASE_GATE", "检查和人工审阅须绑定当前封存清单。",409)
            await self.ready(row)
            if library.published_index == version:
                return {"current":version}
            if library.published_index != body.expected_current:
                raise AppError("RELEASE_CHANGED", "在线版本已变化，请刷新后发布。",409)
            pointer_match = (
                LibraryRow.published_index.is_(None)
                if body.expected_current is None
                else LibraryRow.published_index == body.expected_current
            )
            cas = await session.execute(
                update(LibraryRow)
                .where(LibraryRow.knowledge_base_id == kb, pointer_match)
                .values(published_index=version)
                .execution_options(synchronize_session=False)
            )
            if not getattr(cas, "rowcount", 0):
                raise AppError("RELEASE_CHANGED", "在线版本已变化，请刷新后发布。", 409)
            previous_id = library.published_index
            session.add(ReleaseRow(release_id=uuid4().hex,knowledge_base_id=kb,previous_id=previous_id,target_id=version,actor_id=user, manifest_hash=row.manifest_hash, expected_current=body.expected_current,
                                   review={"manifest_hash":row.review_manifest_hash,"reviewer_id":row.reviewer_id,"note":row.review_note,"reviewed_at":row.reviewed_at.isoformat()+"Z" if row.reviewed_at else None}))
            audit(session,user,"knowledge_publish",kb,previous=previous_id,target=version,manifest_hash=row.manifest_hash)
            await session.refresh(library)
            return {"current":version}

    async def feedback(self, user: str, kb: str, body: FeedbackInput) -> dict[str, Any]:
        """Upsert a user's explicit feedback without sharing other conversations."""
        owner = session_owner(kb,user)
        async with self.metadata.uow() as session:
            await self.k.access(session,user,kb,lock=True)
            await self.r.conversations._thread(session,owner,body.thread_id)
            turn = await session.get(TurnRow,body.turn_id)
            if turn is None or turn.user_id != owner or turn.thread_id != body.thread_id or not turn.response:
                raise AppError("NOT_FOUND", "可反馈的回答不存在。",404)
            message = await session.scalar(select(MessageRow.content).where(MessageRow.turn_id == body.turn_id,MessageRow.role == "human"))
            row = await session.scalar(select(FeedbackRow).where(FeedbackRow.user_id == user,FeedbackRow.turn_id == body.turn_id))
            if row is None:
                row = FeedbackRow(feedback_id=uuid4().hex,knowledge_base_id=kb,user_id=user,thread_id=body.thread_id,turn_id=body.turn_id,rating=body.rating,comment=body.comment,snapshot={"question":(message or "")[:2000],"answer":str(turn.response.get("answer",""))[:2000]},resolution="",regression={})
                session.add(row)
            else:
                row.rating,row.comment = body.rating,body.comment
            return {"feedback_id":row.feedback_id}

    async def feedback_list(self, user: str, kb: str) -> dict[str, Any]:
        """Expose only voluntarily shared snapshots to library administrators."""
        async with self.metadata.uow() as session:
            await self.k.access(session,user,kb,"admin")
            rows=(await session.scalars(select(FeedbackRow).where(FeedbackRow.knowledge_base_id == kb).order_by(FeedbackRow.created_at.desc()).limit(100))).all()
            return {"feedback":[{"feedback_id":r.feedback_id,"rating":r.rating,"comment":r.comment,"snapshot":r.snapshot,"resolution":r.resolution,"regression":r.regression} for r in rows]}

    async def resolve(self, user: str, kb: str, fid: str, body: ResolutionInput) -> dict[str, str]:
        """Record triage and an explicit reusable regression sample."""
        async with self.metadata.uow() as session:
            await self.k.access(session,user,kb,"admin",lock=True)
            row=await session.get(FeedbackRow,fid)
            if row is None or row.knowledge_base_id != kb:
                raise AppError("NOT_FOUND","反馈不存在。",404)
            if body.sample:
                source=await session.get(SourceRow,body.sample.source_id)
                if source is None or source.knowledge_base_id != kb:
                    raise AppError("NOT_FOUND","回归原件不存在。",404)
            row.resolution,row.regression=body.note,body.sample.model_dump() if body.sample else {}
            return {"status":"reviewed"}

    async def solution(self, user: str, kb: str, case_id: str, body: SolutionInput) -> dict[str, Any]:
        """Admit reviewed human knowledge as an original awaiting normal build gates."""
        async with self.metadata.uow() as session:
            await self.k.access(session,user,kb,"admin",lock=True)
            member=await session.get(MemberRow,(kb,user))
            if member is None or not member.can_handle:
                raise AppError("FORBIDDEN","审核人工结论还需显式人工处理权限。",403)
            case=await session.get(HandoffRow,case_id)
            if case is None or case.knowledge_base_id != kb or case.status != "closed":
                raise AppError("NOT_FOUND","已结案交接事项不存在。",404)
            closed=await session.scalar(select(HandoffEventRow.event_id).where(HandoffEventRow.case_id == case_id,HandoffEventRow.action == "close").limit(1))
            if not closed:
                raise AppError("REVIEW_REQUIRED","缺少人工结案记录。",409)
        content=f"# {body.title}\n\n{body.content}\n\n审核说明：{body.note}\n审核人：{user}\n来源交接：{case_id}\n"
        return await self.k.upload(user,kb,"reviewed-"+case_id+".md",content.encode())
