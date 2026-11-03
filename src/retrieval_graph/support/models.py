"""Persist support facts, runs, action drafts and transactional receipts."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class DeviceRow(Base):
    """Own one synthetic or integrated equipment record."""

    __tablename__ = "tm_support_devices"
    __table_args__ = (UniqueConstraint("user_id", "asset_code"),)
    device_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    asset_code: Mapped[str] = mapped_column(String(64))
    model: Mapped[str] = mapped_column(String(128))
    knowledge_version: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="active")
    revision: Mapped[int] = mapped_column(Integer, default=1)
    synthetic: Mapped[bool] = mapped_column(default=True)


class TicketRow(Base):
    """Bind one ticket to exactly one confirmed action."""

    __tablename__ = "tm_support_tickets"
    __table_args__ = (UniqueConstraint("user_id", "action_id"),)
    ticket_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    action_id: Mapped[str] = mapped_column(String(32))
    device_id: Mapped[str] = mapped_column(String(32))
    summary: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RunRow(Base):
    """Reserve budgets and persist graph outputs across requests."""

    __tablename__ = "tm_support_runs"
    __table_args__ = (UniqueConstraint("user_id", "request_key"),)
    run_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    request_key: Mapped[str] = mapped_column(String(32))
    request_hash: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    asset_code: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending")
    chat_attempts: Mapped[int] = mapped_column(Integer, default=0)
    embedding_attempts: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    replies: Mapped[int] = mapped_column(Integer, default=0)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ActionRow(Base):
    """Freeze a payload and source versions before explicit confirmation."""

    __tablename__ = "tm_support_actions"
    __table_args__ = (UniqueConstraint("run_id"),)
    action_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    run_id: Mapped[str] = mapped_column(String(32))
    device_id: Mapped[str] = mapped_column(String(32))
    device_revision: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    payload_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    ticket_id: Mapped[str | None] = mapped_column(String(32))


class EventRow(Base):
    """Record source-free business state transitions atomically."""

    __tablename__ = "tm_support_events"
    event_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True)
    action_id: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
