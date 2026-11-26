"""Authorize, deduplicate and fence durable offline work without a broker."""

import json
import re
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from retrieval_graph.auth_service import auth_context, require_active
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_access import access
from retrieval_graph.observability import capture_trace_context
from retrieval_graph.storage.accounts import AccountRow
from retrieval_graph.storage.knowledge import LibraryRow, SourceRow
from retrieval_graph.storage.manifests import verify_documents, verify_hash
from retrieval_graph.storage.models import utcnow
from retrieval_graph.storage.processing_models import ArtifactRow, ProcessingJobRow
from retrieval_graph.storage.versions import ReleaseRow, VersionRow

NON_RETRYABLE = {"TASK_AUTHORIZATION_REVOKED", "SOURCE_CHANGED", "VERSION_SEALED", "PROTOCOL_UNSUPPORTED", "ARTIFACT_INVALID"}


def fingerprint(value: Any) -> str:
    """Hash a deterministic representation of trusted SQL inputs."""
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def public_task(row: ProcessingJobRow) -> dict[str, Any]:
    """Expose state and references without source bytes or private lease data."""
    return {
        "job_id": row.job_id, "schema_version": row.schema_version, "kind": row.kind,
        "source_id": row.input_data.get("source_id"), "version_id": row.input_data.get("version_id"),
        "input_fingerprint": row.input_fingerprint, "status": row.status, "stage": row.stage,
        "attempts": row.attempts, "result_id": row.result_id, "last_error": row.last_error,
        "can_retry": row.status == "failed" and row.last_error not in NON_RETRYABLE and row.attempts < 3 and row.expires_at > utcnow(),
        "created_at": row.created_at.isoformat() + "Z", "updated_at": row.updated_at.isoformat() + "Z",
    }


@dataclass(frozen=True)
class ProcessingLease:
    """Carry only a task identity and the fence granted by SQL."""

    job_id: str
    fence: str


class ProcessingJobs:
    """Reuse the application's transaction and knowledge authorization policy."""

    def __init__(self, metadata):
        """Borrow the metadata lifecycle and transaction owner."""
        self.metadata = metadata

    async def _account(self, session, user, expected=None):
        if self.metadata.settings.auth_mode != "session":
            if user not in self.metadata.settings.dev_auth_tokens.values():
                raise AppError("TASK_AUTHORIZATION_REVOKED", "任务提交者已失效。", 403)
            return None
        account = await session.scalar(select(AccountRow).where(AccountRow.user_id == user).with_for_update())
        if account is None or not account.enabled or (expected is not None and account.credential_version != expected):
            raise AppError("TASK_AUTHORIZATION_REVOKED", "任务提交者已失效。", 403)
        return account.credential_version

    async def _inputs(self, session, user, kb, source_id, version_id):
        await access(session, user, kb, "write", lock=True)
        if bool(source_id) == bool(version_id):
            raise AppError("INVALID_TASK_INPUT", "请指定原件或版本。", 422)
        version = await session.scalar(select(VersionRow).where(VersionRow.version_id == version_id).with_for_update().execution_options(populate_existing=True)) if version_id else None
        if version_id and (version is None or version.knowledge_base_id != kb):
            raise AppError("NOT_FOUND", "版本不存在或不可访问。", 404)
        ids = [item["source_id"] for item in version.sources] if version else [source_id]
        sources = []
        for sid in ids:
            source = await session.scalar(select(SourceRow).options(defer(SourceRow.content)).where(SourceRow.source_id == sid, SourceRow.knowledge_base_id == kb).with_for_update().execution_options(populate_existing=True))
            if source is None:
                raise AppError("SOURCE_CHANGED", "原件已移除。", 409)
            sources.append({"source_id": sid, "sha256": source.sha256, "filename": source.filename, "profile": source.profile})
        if version and [{k: v for k, v in item.items() if k != "job_id"} for item in version.sources] != sources:
            raise AppError("SOURCE_CHANGED", "版本原件或配置已变化。", 409)
        return {"source_id": source_id, "version_id": version_id, "sources": sources}, version

    async def _unsealed(self, session, kb, version_id):
        library = await session.scalar(select(LibraryRow).where(LibraryRow.knowledge_base_id == kb).with_for_update().execution_options(populate_existing=True))
        if version_id:
            version = await session.scalar(select(VersionRow).where(VersionRow.version_id == version_id).with_for_update().execution_options(populate_existing=True))
            released = await session.scalar(select(ReleaseRow.release_id).where(ReleaseRow.target_id == version_id).limit(1).with_for_update())
            if version is None or version.review_note or released or library.published_index == version_id:
                raise AppError("VERSION_SEALED", "已审阅或发布版本不能被离线任务改写。", 409)
        elif library.legacy_manifest is not None or library.published_index or await session.scalar(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(1).with_for_update()):
            raise AppError("VERSION_SEALED", "已有版本，请通过新版本工作流构建。", 409)

    async def _artifact(self, session, row):
        artifact = await session.get(ArtifactRow, row.result_id) if row.result_id else None
        if row.status != "completed" or artifact is None:
            raise AppError("RESULT_NOT_READY", "任务结果尚未就绪。", 409)
        if fingerprint(row.input_data) != row.input_fingerprint or artifact.job_id != row.job_id or artifact.input_fingerprint != row.input_fingerprint or fingerprint(artifact.payload) != artifact.sha256:
            raise AppError("ARTIFACT_INVALID", "任务产物校验失败。", 409)
        return artifact.payload

    async def submit(self, user, kb, kind, key, *, source_id=None, version_id=None, preview_job_id=None, trace_id=None, _conflict_retries=1):
        """Persist authorized immutable work once for each idempotency key."""
        if kind not in {"preview", "build", "check"} or not re.fullmatch(r"[a-f0-9]{32}", key):
            raise AppError("INVALID_TASK_INPUT", "任务类型或幂等键无效。", 422)
        try:
            async with self.metadata.uow() as session:
                credential_version = await self._account(session, user)
                inputs, version = await self._inputs(session, user, kb, source_id, version_id)
                if kind == "build":
                    preview = await session.get(ProcessingJobRow, preview_job_id) if preview_job_id else None
                    if preview is None or preview.knowledge_base_id != kb or preview.kind != "preview" or preview.input_data != inputs:
                        raise AppError("PREVIEW_STALE", "请使用当前原件与配置的完成预览。", 409)
                    await self._artifact(session, preview)
                    inputs = inputs | {"preview_job_id": preview.job_id}
                if kind == "check":
                    if version is None:
                        raise AppError("VERSION_REQUIRED", "质量检查需要显式版本。", 409)
                    build_query = select(ProcessingJobRow).where(
                        ProcessingJobRow.knowledge_base_id == kb,
                        ProcessingJobRow.kind.in_(["build", "graph_build"]),
                        ProcessingJobRow.status == "completed",
                        ProcessingJobRow.input_data["version_id"].as_string() == version_id,
                    )
                    if version.manifest is not None:
                        verify_hash(version)
                        build_query = build_query.join(ArtifactRow, ArtifactRow.artifact_id == ProcessingJobRow.result_id).where(ArtifactRow.sha256 == version.manifest_hash)
                    built = await session.scalar(build_query.order_by(ProcessingJobRow.created_at.desc()).limit(1))
                    if built is None or built.input_data.get("version_id") != version_id:
                        raise AppError("VERSION_NOT_READY", "请先完成本版构建。", 409)
                    manifest = await self._artifact(session, built)
                    if version.manifest is not None and verify_hash(version) != manifest:
                        raise AppError("CHECK_CHANGED", "构建产物与当前封存清单不一致。", 409)
                    inputs = inputs | {"build_job_id": built.job_id, "manifest_hash": fingerprint(manifest), "samples": version.samples}
                digest = fingerprint(inputs)
                existing = await session.scalar(select(ProcessingJobRow).where(ProcessingJobRow.submitted_by == user, ProcessingJobRow.knowledge_base_id == kb, ProcessingJobRow.kind == kind, ProcessingJobRow.request_key == key))
                if existing:
                    if existing.input_fingerprint != digest:
                        raise AppError("IDEMPOTENCY_CONFLICT", "同一幂等键已绑定其他输入。", 409)
                    return public_task(existing)
                if kind != "preview":
                    await self._unsealed(session, kb, version_id)
                    peers = await session.scalars(select(ProcessingJobRow).where(ProcessingJobRow.knowledge_base_id == kb, ProcessingJobRow.kind.in_(["build", "check", "graph_build"]), ProcessingJobRow.status.in_(["queued", "running"])))
                    if any(peer.input_data.get("version_id") == version_id for peer in peers):
                        raise AppError("TASK_BUSY", "该版本已有进行中的构建或检查任务。", 409)
                now = utcnow()
                row = ProcessingJobRow(job_id=uuid4().hex, schema_version=2, kind=kind, knowledge_base_id=kb, submitted_by=user, credential_version=credential_version, request_key=key, input_fingerprint=digest, input_data=inputs, status="queued", stage="queued", attempts=0, trace_id=trace_id or uuid4().hex, created_at=now, updated_at=now, dispatch_after=now, expires_at=now + timedelta(hours=24))
                if version is not None and kind in {"build", "check"}:
                    version.check = {"passed": False, "attempt": row.job_id}
                row.trace_context = capture_trace_context()
                session.add(row)
                await session.flush()
                return public_task(row)
        except IntegrityError:
            if _conflict_retries == 0:
                raise AppError("TASK_BUSY", "任务登记冲突，请使用原幂等键重试。", 409) from None
            return await self.submit(user, kb, kind, key, source_id=source_id, version_id=version_id, preview_job_id=preview_job_id, trace_id=trace_id, _conflict_retries=_conflict_retries - 1)

    async def detail(self, user, kb, job):
        """Read task state only after checking current knowledge access."""
        async with self.metadata.uow() as session:
            await access(session, user, kb)
            row = await session.get(ProcessingJobRow, job)
            if row is None or row.knowledge_base_id != kb:
                raise AppError("NOT_FOUND", "任务不存在或不可访问。", 404)
            return public_task(row)

    async def listing(self, user, kb):
        """List a bounded page of visible durable task summaries."""
        async with self.metadata.uow() as session:
            await access(session, user, kb)
            rows = await session.scalars(select(ProcessingJobRow).where(ProcessingJobRow.knowledge_base_id == kb).order_by(ProcessingJobRow.created_at.desc()).limit(100))
            return [public_task(row) for row in rows]

    async def result(self, user, kb, job):
        """Return a hash-verified artifact to a currently authorized reader."""
        async with self.metadata.uow() as session:
            await access(session, user, kb)
            row = await session.get(ProcessingJobRow, job)
            if row is None or row.knowledge_base_id != kb:
                raise AppError("NOT_FOUND", "任务不存在或不可访问。", 404)
            return await self._artifact(session, row)

    async def guard(self, session, lease):
        """Lock and recheck identity, inputs, sealing and current ownership."""
        row = await session.get(ProcessingJobRow, lease.job_id)
        if row is None:
            raise AppError("JOB_FENCED", "任务执行权已失效。", 409)
        await self._account(session, row.submitted_by, row.credential_version)
        try:
            await access(session, row.submitted_by, row.knowledge_base_id, "write", lock=True)
        except AppError:
            raise AppError("TASK_AUTHORIZATION_REVOKED", "任务提交者写权限已撤销。", 403) from None
        row = await session.scalar(select(ProcessingJobRow).where(ProcessingJobRow.job_id == lease.job_id).with_for_update().execution_options(populate_existing=True))
        if row.status != "running" or row.fence != lease.fence or row.lease_until is None or row.lease_until <= utcnow():
            raise AppError("JOB_FENCED", "任务执行权已失效。", 409)
        if not self.supports(row):
            raise AppError("PROTOCOL_UNSUPPORTED", "任务协议不受支持。", 409)
        if fingerprint(row.input_data) != row.input_fingerprint:
            raise AppError("ARTIFACT_INVALID", "任务输入指纹校验失败。", 409)
        inputs, _ = await self._inputs(session, row.submitted_by, row.knowledge_base_id, row.input_data.get("source_id"), row.input_data.get("version_id"))
        if inputs["sources"] != row.input_data["sources"]:
            raise AppError("SOURCE_CHANGED", "任务原件或配置已变化。", 409)
        if row.kind != "preview":
            await self._unsealed(session, row.knowledge_base_id, row.input_data.get("version_id"))
        if row.kind == "check":
            version = await session.get(VersionRow, row.input_data["version_id"])
            if version.check.get("attempt") != row.job_id:
                raise AppError("CHECK_CHANGED", "检查任务已被较新请求替代。", 409)
        return row

    @staticmethod
    def supports(row):
        """Reject protocols outside this worker's registered execution contract."""
        return row.schema_version == 2 and row.kind in {"preview", "build", "check"}

    async def protocol(self, job):
        """Resolve routing from durable SQL instead of broker payload fields."""
        async with self.metadata.uow() as session:
            row = await session.get(ProcessingJobRow, job)
            return row.schema_version if row else None

    async def claim(self, job):
        """Grant one fenced lease for queued or recoverable work."""
        now, fence = utcnow(), uuid4().hex
        async with self.metadata.uow() as session:
            result = await session.execute(update(ProcessingJobRow).where(ProcessingJobRow.job_id == job, ProcessingJobRow.expires_at > now, ProcessingJobRow.attempts < 3, or_(ProcessingJobRow.status == "queued", (ProcessingJobRow.status == "running") & (ProcessingJobRow.lease_until < now))).values(status="running", stage="starting", fence=fence, lease_until=now + timedelta(seconds=self.metadata.settings.processing_lease_seconds), attempts=ProcessingJobRow.attempts + 1, updated_at=now))
            if not result.rowcount:
                return None
            return ProcessingLease(job, fence)

    async def complete(self, lease, payload):
        """Commit a guarded artifact and its terminal task state atomically."""
        if len(json.dumps(payload, ensure_ascii=False).encode()) > self.metadata.settings.processing_artifact_max_bytes:
            raise AppError("ARTIFACT_TOO_LARGE", "处理产物超过大小限制。", 413)
        async with self.metadata.uow() as session:
            row = await self.guard(session, lease)
            if row.kind == "build" and row.input_data.get("version_id"):
                version = await session.get(VersionRow, row.input_data["version_id"])
                if payload.get("schema_version") != 2 or payload.get("revision") != (version.manifest_revision or 0) + 1:
                    raise AppError("MANIFEST_INVALID", "构建清单版本无效。", 409)
                await verify_documents(session, payload)
                version.manifest, version.manifest_hash, version.manifest_revision = payload, fingerprint(payload), payload["revision"]
                version.review_note, version.reviewer_id, version.review_manifest_hash, version.reviewed_at = "", None, None, None
            artifact = ArtifactRow(artifact_id=uuid4().hex, job_id=row.job_id, input_fingerprint=row.input_fingerprint, sha256=fingerprint(payload), payload=payload)
            session.add(artifact)
            row.result_id, row.status, row.stage = artifact.artifact_id, "completed", "completed"
            row.fence = row.lease_until = None
            row.last_error, row.updated_at = None, utcnow()

    async def stage(self, lease, stage):
        """Renew a current lease while recording bounded task progress."""
        async with self.metadata.uow() as session:
            row = await self.guard(session, lease)
            row.stage, row.updated_at = stage, utcnow()
            row.lease_until = utcnow() + timedelta(seconds=self.metadata.settings.processing_lease_seconds)

    async def fail(self, lease, code):
        """Record a safe failure only while this lease still owns the task."""
        async with self.metadata.uow() as session:
            await session.execute(update(ProcessingJobRow).where(ProcessingJobRow.job_id == lease.job_id, ProcessingJobRow.fence == lease.fence, ProcessingJobRow.status == "running", ProcessingJobRow.lease_until > utcnow()).values(status="failed", stage="failed", last_error=code, fence=None, lease_until=None, updated_at=utcnow()))

    async def retry(self, user, kb, job):
        """Reauthorize and requeue retryable work under the shared lock order."""
        # Resolve the recorded actor before acquiring either actor's account lock.
        async with self.metadata.uow() as session:
            await access(session, user, kb, "write")
            row = await session.get(ProcessingJobRow, job)
            if row is None or row.knowledge_base_id != kb:
                raise AppError("NOT_FOUND", "任务不存在。", 404)
            submitter = row.submitted_by
        identity = auth_context.get()
        service_token = auth_context.set(None)
        try:
            async with self.metadata.uow() as session:
                for actor in sorted({user, submitter}):
                    await session.scalar(select(AccountRow).where(AccountRow.user_id == actor).with_for_update())
                request_token = auth_context.set(identity)
                try:
                    await require_active(session)
                    return await self._retry_locked(session, user, kb, job)
                finally:
                    auth_context.reset(request_token)
        finally:
            auth_context.reset(service_token)

    async def _retry_locked(self, session, user, kb, job):
        await access(session, user, kb, "write", lock=True)
        row = await session.scalar(select(ProcessingJobRow).where(ProcessingJobRow.job_id == job, ProcessingJobRow.knowledge_base_id == kb).with_for_update().execution_options(populate_existing=True))
        if row is None:
            raise AppError("NOT_FOUND", "任务不存在。", 404)
        if row.status in {"queued", "running"}:
            return public_task(row)
        if not public_task(row)["can_retry"]:
            raise AppError("JOB_NOT_RETRYABLE", "该任务不可重试，请重新提交。", 409)
        await self._account(session, row.submitted_by, row.credential_version)
        await access(session, row.submitted_by, kb, "write")
        if row.kind != "preview":
            await self._unsealed(session, kb, row.input_data.get("version_id"))
            peers = await session.scalars(select(ProcessingJobRow).where(ProcessingJobRow.knowledge_base_id == kb, ProcessingJobRow.kind.in_(["build", "check", "graph_build"]), ProcessingJobRow.status.in_(["queued", "running"])).with_for_update())
            if any(peer.input_data.get("version_id") == row.input_data.get("version_id") for peer in peers):
                raise AppError("TASK_BUSY", "该版本已有进行中的构建或检查任务。", 409)
            version = await session.get(VersionRow, row.input_data.get("version_id")) if row.input_data.get("version_id") else None
            if version:
                version.check = {"passed": False, "attempt": row.job_id}
        row.status, row.stage, row.last_error = "queued", "queued", None
        row.dispatch_after, row.updated_at = utcnow(), utcnow()
        return public_task(row)

    async def dispatch_candidates(self):
        """Reserve eligible durable work for bounded broker publication."""
        now = utcnow()
        async with self.metadata.uow() as session:
            inactive = or_(ProcessingJobRow.lease_until.is_(None), ProcessingJobRow.lease_until < now)
            await session.execute(update(ProcessingJobRow).where(ProcessingJobRow.status.in_(["queued", "running", "failed"]), ProcessingJobRow.expires_at <= now, inactive).values(status="expired", stage="expired", last_error="TASK_EXPIRED", fence=None, lease_until=None, updated_at=now))
            await session.execute(update(ProcessingJobRow).where(ProcessingJobRow.status == "running", ProcessingJobRow.lease_until < now, ProcessingJobRow.attempts >= 3).values(status="failed", stage="failed", last_error="WORKER_INTERRUPTED", fence=None, lease_until=None, updated_at=now))
            rows = list(await session.scalars(select(ProcessingJobRow).where(ProcessingJobRow.expires_at > now, ProcessingJobRow.attempts < 3, ProcessingJobRow.dispatch_after <= now, or_(ProcessingJobRow.status == "queued", (ProcessingJobRow.status == "running") & (ProcessingJobRow.lease_until < now))).order_by(ProcessingJobRow.created_at).limit(10).with_for_update(skip_locked=True)))
            for row in rows:
                row.dispatch_after = now + timedelta(seconds=60)
            return [row.job_id for row in rows]

    async def publish_failed(self, job):
        """Retain durable work after a failed broker publication."""
        async with self.metadata.uow() as session:
            await session.execute(update(ProcessingJobRow).where(ProcessingJobRow.job_id == job, ProcessingJobRow.status == "queued").values(last_error="QUEUE_UNAVAILABLE", updated_at=utcnow()))
