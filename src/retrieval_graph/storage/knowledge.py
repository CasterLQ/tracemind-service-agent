"""Persist private knowledge libraries, memberships and original source files."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import MEDIUMBLOB
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class LibraryRow(Base):
    """Own a stable storage namespace independent of individual members."""

    __tablename__ = "tm_knowledge_bases"
    legacy_manifest: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    knowledge_base_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(128), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="active")
    recipe: Mapped[dict[str, Any]] = mapped_column(JSON)
    published_index: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MemberRow(Base):
    """Grant a reader, editor or administrator role within exactly one library."""

    __tablename__ = "tm_knowledge_members"
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    can_handle: Mapped[bool] = mapped_column(default=False, server_default="0")


class SourceRow(Base):
    """Retain immutable originals and processing snapshots beyond queue expiry."""

    __tablename__ = "tm_knowledge_sources"
    __table_args__ = (UniqueConstraint("knowledge_base_id", "sha256", name="uq_tm_kb_source_sha"),)
    source_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    uploaded_by: Mapped[str] = mapped_column(String(128))
    filename: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), "mysql"))
    size_bytes: Mapped[int] = mapped_column(Integer)
    profile: Mapped[dict[str, Any]] = mapped_column(JSON)
    job_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
