"""Own ingestion state, durable payloads, bounded dispatch and fenced execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from pathlib import PurePosixPath
from typing import Any
from uuid import uuid4

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.profiles import IngestProfile
from retrieval_graph.storage.models import DocumentRow, IngestJobRow, utcnow
from retrieval_graph.storage.sql import MetadataStore


def public_job(row: IngestJobRow) -> dict[str, Any]:
    """Exclude file content, leases, fences and internal ownership."""
    return {"job_id": row.job_id, "filename": row.filename, "status": row.status,
            "attempts": row.attempts, "document_id": row.document_id,
            "last_error": row.last_error, "created_at": row.created_at.isoformat()+"Z",
            "updated_at": row.updated_at.isoformat()+"Z",
            "can_retry": row.status == "failed" and row.last_error != "DOCUMENT_REMOVED" and row.content is not None and row.expires_at > utcnow() and row.attempts < 3}


@dataclass(frozen=True)
class JobClaim:
    """Carry one private execution lease outside SQL transactions."""

    job_id: str
    user: str
    filename: str
    content: bytes
    fence: str
    profile: dict[str, Any] | None = None


class JobStore:
    """Keep SQL authoritative even if the message broker loses a delivery."""

    def __init__(self, metadata: MetadataStore) -> None:
        """Reuse the current metadata engine and configured time bounds."""
        self.metadata = metadata

    async def submit(self, user: str, filename: str, content: bytes, profile: dict[str, Any] | None = None) -> dict[str, Any]:
        """Deduplicate same-user file uploads, preserving failed-job retry intent."""
        digest = sha256(content).hexdigest()
        profile = profile or IngestProfile.capture(self.metadata.settings, source_type=PurePosixPath(filename).suffix.lower().lstrip(".")).model_dump()
        for attempt in range(2):
            try:
                async with self.metadata.session() as session:
                    row = await session.scalar(select(IngestJobRow).where(IngestJobRow.user_id == user, IngestJobRow.sha256 == digest).with_for_update())
                    if row is not None:
                        if row.status in {"queued", "running", "failed"} and row.expires_at > utcnow() and not (row.status == "failed" and row.last_error in {"DOCUMENT_REMOVED", "INGEST_PROFILE_MISSING"}):
                            if row.ingest_profile != profile:
                                raise AppError("INGEST_PROFILE_CONFLICT", "同一文件已有不同处理快照的任务，未改动原任务。", 409)
                            return public_job(row)
                        if row.status == "completed":
                            document = await session.get(DocumentRow, row.document_id)
                            if document is not None and document.status == "ready":
                                if row.ingest_profile != profile:
                                    raise AppError("INGEST_PROFILE_CONFLICT", "文件已有不同配置的完成任务，请核对原资料并显式重新导入。", 409)
                                return public_job(row)
                        # A deleted/expired original is a new explicit upload cycle.
                        row.content, row.filename = content, filename
                        row.ingest_profile = profile
                        row.status, row.attempts = "queued", 0
                        row.fence = row.lease_until = row.document_id = row.last_error = None
                        row.created_at = row.updated_at = row.dispatch_after = utcnow()
                        row.expires_at = utcnow()+timedelta(hours=24)
                    else:
                        row = IngestJobRow(job_id=uuid4().hex, user_id=user, sha256=digest, filename=filename, content=content, ingest_profile=profile, status="queued", attempts=0, expires_at=utcnow()+timedelta(hours=24))
                        session.add(row)
                    await session.flush()
                    return public_job(row)
            except IntegrityError:
                if attempt:
                    raise AppError("JOB_BUSY", "任务登记冲突，请重试上传。", 409) from None
        raise AssertionError("unreachable")

    async def list_owned(self, user: str) -> list[dict[str, Any]]:
        """Return only a bounded owned page without loading payload bytes."""
        from sqlalchemy.orm import defer

        async with self.metadata.session() as session:
            rows = await session.scalars(select(IngestJobRow).options(defer(IngestJobRow.content)).where(IngestJobRow.user_id == user).order_by(IngestJobRow.created_at.desc()).limit(50))
            # Avoid accessing deferred content from this public projection.
            return [{**public_job_without_content(row), "can_retry": row.status == "failed" and row.last_error != "DOCUMENT_REMOVED" and row.expires_at > utcnow() and row.attempts < 3} for row in rows]

    async def detail(self, user: str, job: str) -> dict[str, Any]:
        """Check user ownership before exposing state."""
        async with self.metadata.session() as session:
            row = await session.scalar(select(IngestJobRow).where(IngestJobRow.job_id == job, IngestJobRow.user_id == user))
            if row is None:
                raise AppError("NOT_FOUND", "任务不存在或不可访问。", 404)
            return public_job(row)

    async def claim(self, job: str) -> JobClaim | None:
        """Use one atomic conditional update for MySQL and SQLite delivery races."""
        now, fence = utcnow(), uuid4().hex
        duration = self.metadata.settings.request_timeout_seconds + self.metadata.settings.call_timeout_seconds + 90
        async with self.metadata.session() as session:
            result = await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == job, IngestJobRow.expires_at > now, IngestJobRow.content.is_not(None), IngestJobRow.attempts < 3, or_(IngestJobRow.status == "queued", (IngestJobRow.status == "running") & (IngestJobRow.lease_until < now))).values(status="running", fence=fence, lease_until=now+timedelta(seconds=duration), attempts=IngestJobRow.attempts+1, last_error=None, updated_at=now))
            if not getattr(result, "rowcount", 0):
                return None
            row = await session.get(IngestJobRow, job)
            assert row is not None and row.content is not None
            return JobClaim(job, row.user_id, row.filename, row.content, fence, row.ingest_profile)

    async def finish(self, job: str, fence: str, status: str, *, document: str | None = None, error: str | None = None) -> None:
        """Reject stale executors and remove bytes only after a committed success."""
        values: dict[str, Any] = dict(status=status, last_error=error, lease_until=None, fence=None, updated_at=utcnow())
        if status == "completed":
            values["content"] = None
            values["document_id"] = document
        async with self.metadata.session() as session:
            await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == job, IngestJobRow.fence == fence, IngestJobRow.status == "running", IngestJobRow.lease_until > utcnow()).values(**values))

    async def retry(self, user: str, job: str) -> dict[str, Any]:
        """Require explicit user intent for failed execution; never reset attempts."""
        async with self.metadata.session() as session:
            row = await session.scalar(select(IngestJobRow).where(IngestJobRow.job_id == job, IngestJobRow.user_id == user).with_for_update())
            if row is None:
                raise AppError("NOT_FOUND", "任务不存在或不可访问。", 404)
            if not public_job(row)["can_retry"]:
                raise AppError("JOB_NOT_RETRYABLE", "当前任务不可重试，请确认状态或重新上传。", 409)
            row.status, row.last_error, row.dispatch_after, row.updated_at = "queued", None, utcnow(), utcnow()
            return public_job(row)

    async def dispatch_candidates(self) -> list[str]:
        """Expire retained payloads and reserve at most ten deliveries per sweep."""
        await self.expire()
        now = utcnow()
        async with self.metadata.session() as session:
            await session.execute(update(IngestJobRow).where(IngestJobRow.status == "running", IngestJobRow.lease_until < now, IngestJobRow.attempts >= 3).values(status="failed", last_error="WORKER_INTERRUPTED", lease_until=None, fence=None, updated_at=now))
            rows = list(await session.scalars(select(IngestJobRow).where(IngestJobRow.expires_at > now, IngestJobRow.attempts < 3, IngestJobRow.dispatch_after <= now, or_(IngestJobRow.status == "queued", (IngestJobRow.status == "running") & (IngestJobRow.lease_until < now))).order_by(IngestJobRow.created_at).limit(10).with_for_update(skip_locked=True)))
            for row in rows:
                row.dispatch_after = now+timedelta(seconds=60)
            return [row.job_id for row in rows]

    async def expire(self) -> None:
        """Clear expired retained uploads even when background dispatch is disabled."""
        now = utcnow()
        async with self.metadata.session() as session:
            await session.execute(update(IngestJobRow).where(IngestJobRow.expires_at < now, IngestJobRow.status.in_(["queued", "failed", "running"]), or_(IngestJobRow.lease_until.is_(None), IngestJobRow.lease_until < now)).values(status="expired", content=None, fence=None, lease_until=None, last_error="UPLOAD_EXPIRED", updated_at=now))

    async def publish_failed(self, job: str) -> None:
        """Record a safe transport code without losing the durable task."""
        async with self.metadata.session() as session:
            await session.execute(update(IngestJobRow).where(IngestJobRow.job_id == job, IngestJobRow.status == "queued").values(last_error="QUEUE_UNAVAILABLE", updated_at=utcnow()))


def public_job_without_content(row: IngestJobRow) -> dict[str, Any]:
    """Project list fields without a deferred-payload read."""
    return {"job_id": row.job_id, "filename": row.filename, "status": row.status,
            "attempts": row.attempts, "document_id": row.document_id, "last_error": row.last_error,
            "created_at": row.created_at.isoformat()+"Z", "updated_at": row.updated_at.isoformat()+"Z"}
