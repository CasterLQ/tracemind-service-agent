"""MySQL-compatible authoritative metadata tables."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import MEDIUMBLOB, MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Use naive UTC consistently for MySQL DATETIME and SQLite tests."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    """Declare project metadata."""


class IngestJobRow(Base):
    """Persist bounded upload payloads independently of broker delivery."""

    __tablename__ = "tm_ingest_jobs"
    __table_args__ = (UniqueConstraint("user_id", "sha256", name="uq_tm_job_user_sha"),)
    job_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    filename: Mapped[str] = mapped_column(String(255))
    content: Mapped[bytes | None] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=True)
    ingest_profile: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(16), index=True, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    fence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispatch_after: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    document_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class DocumentRow(Base):
    """Keep tombstones and leases for recoverable cross-store operations."""

    __tablename__ = "tm_documents"
    __table_args__ = (UniqueConstraint("user_id", "sha256", name="uq_tm_user_sha"),)
    document_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    source_type: Mapped[str] = mapped_column(String(8))
    status: Mapped[str] = mapped_column(String(16), index=True)
    generation: Mapped[str] = mapped_column(String(32))
    retired_generations: Mapped[list[str]] = mapped_column(JSON, default=list)
    embedding_version: Mapped[str] = mapped_column(String(24))
    vector_target: Mapped[str | None] = mapped_column(String(24), nullable=True)
    knowledge_model: Mapped[str | None] = mapped_column(String(128), index=True)
    knowledge_version: Mapped[str | None] = mapped_column(String(64))
    lease_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChunkRow(Base):
    """Keep source text outside the vector service as authoritative evidence."""

    __tablename__ = "tm_chunks"
    chunk_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("tm_documents.document_id"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    generation: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    page_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    info: Mapped[dict[str, Any]] = mapped_column(JSON)
    embedding_model_version: Mapped[str] = mapped_column(String(24))


class ConversationRow(Base):
    """Own the durable message timeline and current fenced turn."""

    __tablename__ = "tm_conversations"
    thread_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    runtime_id: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="active")
    version: Mapped[int] = mapped_column(Integer, default=1)
    next_sequence: Mapped[int] = mapped_column(Integer, default=1)
    active_turn_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    control_mode: Mapped[str] = mapped_column(String(16), default="ai", server_default="ai")
    index_namespace: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class TurnRow(Base):
    """Persist ownership, fencing, budget reservations and idempotent responses."""

    __tablename__ = "tm_turns"
    __table_args__ = (
        UniqueConstraint("user_id", "request_key", name="uq_tm_request_key"),
    )
    turn_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("tm_conversations.thread_id"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    request_key: Mapped[str] = mapped_column(String(32))
    request_hash: Mapped[str] = mapped_column(String(64))
    execution_policy: Mapped[str] = mapped_column(String(32), default="legacy", server_default="legacy")
    status: Mapped[str] = mapped_column(String(16), default="running")
    fence: Mapped[str] = mapped_column(String(32))
    deadline: Mapped[datetime] = mapped_column(DateTime)
    lease_until: Mapped[datetime] = mapped_column(DateTime)
    checkpoint_key: Mapped[str] = mapped_column(String(80))
    response: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    evidence_versions: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    step_count: Mapped[int] = mapped_column(Integer, default=0)
    chat_calls: Mapped[int] = mapped_column(Integer, default=0)
    pending_calls: Mapped[int] = mapped_column(Integer, default=0)
    call_counts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    tokens_in: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    tokens_out: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    memory_configured: Mapped[bool] = mapped_column(default=False)
    memory_active: Mapped[bool] = mapped_column(default=False)
    memory_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    memory_reads: Mapped[int] = mapped_column(Integer, default=0)
    memory_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class TurnEventRow(Base):
    """Store content-free, ordered progress separately from model state."""

    __tablename__ = "tm_turn_events"
    turn_id: Mapped[str] = mapped_column(ForeignKey("tm_turns.turn_id", ondelete="CASCADE"), primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MessageRow(Base):
    """Preserve full original messages independently of bounded graph projections."""

    __tablename__ = "tm_messages"
    __table_args__ = (
        UniqueConstraint("turn_id", "role", name="uq_tm_turn_role"),
        UniqueConstraint("thread_id", "sequence", name="uq_tm_message_sequence"),
    )
    message_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("tm_conversations.thread_id"), index=True
    )
    turn_id: Mapped[str] = mapped_column(ForeignKey("tm_turns.turn_id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    sequence: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MemorySettingsRow(Base):
    """Version every user consent or content change independently of conversations."""

    __tablename__ = "tm_memory_settings"
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MemoryRow(Base):
    """Keep bounded structured memories with explicit user-message provenance."""

    __tablename__ = "tm_memories"
    __table_args__ = (UniqueConstraint("user_id", "type", "key", name="uq_tm_memory_key"),)
    memory_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    type: Mapped[str] = mapped_column(String(24))
    key: Mapped[str] = mapped_column(String(32))
    value: Mapped[str] = mapped_column(Text)
    normalized_value: Mapped[str] = mapped_column(Text)
    source_thread_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_excerpt: Mapped[str] = mapped_column(Text)
    source_hash: Mapped[str] = mapped_column(String(64))
    sources: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    confidence: Mapped[float] = mapped_column(Float)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
