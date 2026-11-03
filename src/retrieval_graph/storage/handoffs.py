"""Persist consented handoffs separately from private model conversations."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class HandoffRow(Base):
    """Keep one versioned control case for each private conversation."""

    __tablename__ = "tm_handoffs"
    case_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    thread_id: Mapped[str] = mapped_column(ForeignKey("tm_conversations.thread_id"), unique=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    requester_id: Mapped[str] = mapped_column(String(128))
    assignee_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="waiting", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class HandoffEventRow(Base):
    """Record idempotent commands and human messages without model thoughts."""

    __tablename__ = "tm_handoff_events"
    __table_args__ = (UniqueConstraint("case_id", "request_key", name="uq_tm_handoff_request"),)
    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    case_id: Mapped[str] = mapped_column(ForeignKey("tm_handoffs.case_id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    request_key: Mapped[str] = mapped_column(String(32))
    request_hash: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(16))
    content: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
