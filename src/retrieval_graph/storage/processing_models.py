"""Store versioned offline work and content-addressed processing artifacts."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class ProcessingJobRow(Base):
    """Keep dispatch reservation and processing ownership in one durable row."""

    __tablename__ = "tm_processing_jobs"
    __table_args__ = (UniqueConstraint("submitted_by", "knowledge_base_id", "kind", "request_key", name="uq_tm_processing_request"),)
    job_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=2)
    kind: Mapped[str] = mapped_column(String(16))
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    submitted_by: Mapped[str] = mapped_column(String(128))
    credential_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_key: Mapped[str] = mapped_column(String(32))
    input_fingerprint: Mapped[str] = mapped_column(String(64))
    input_data: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(24), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    fence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispatch_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    result_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(48), nullable=True)
    trace_id: Mapped[str] = mapped_column(String(32))
    trace_context: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ArtifactRow(Base):
    """Bind a complete processing result to its immutable task input."""

    __tablename__ = "tm_processing_artifacts"
    artifact_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("tm_processing_jobs.job_id"), unique=True)
    input_fingerprint: Mapped[str] = mapped_column(String(64))
    sha256: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
