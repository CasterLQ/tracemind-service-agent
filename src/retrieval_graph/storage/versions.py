"""Keep immutable index manifests, publication audits and consented feedback."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class VersionRow(Base):
    """Freeze a bounded source manifest under an independent index identity."""

    __tablename__ = "tm_knowledge_versions"
    version_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    samples: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    check: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    review_note: Mapped[str] = mapped_column(Text, default="")
    reviewer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    manifest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    manifest_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    review_manifest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ReleaseRow(Base):
    """Audit each explicit publish or rollback pointer change."""

    __tablename__ = "tm_knowledge_releases"
    release_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    previous_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    target_id: Mapped[str] = mapped_column(String(32))
    actor_id: Mapped[str] = mapped_column(String(128))
    manifest_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_current: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FeedbackRow(Base):
    """Share only an explicitly submitted answer snapshot with administrators."""

    __tablename__ = "tm_knowledge_feedback"
    __table_args__ = (UniqueConstraint("user_id", "turn_id", name="uq_tm_feedback_turn"),)
    feedback_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    user_id: Mapped[str] = mapped_column(String(128))
    thread_id: Mapped[str] = mapped_column(String(32))
    turn_id: Mapped[str] = mapped_column(String(32))
    rating: Mapped[str] = mapped_column(String(16))
    comment: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    resolution: Mapped[str] = mapped_column(Text, default="")
    regression: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
