"""Register graph candidate storage without importing authorization services."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class GraphExtractionRow(Base):
    """Retain draft output and every charged supplier attempt without publishing facts."""

    __tablename__ = "tm_graph_extraction_units"
    unit_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True
    )
    version_id: Mapped[str] = mapped_column(
        ForeignKey("tm_knowledge_versions.version_id"), index=True
    )
    chunk_id: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(128))
    actor_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_hash: Mapped[str] = mapped_column(String(64))
    source: Mapped[dict[str, Any]] = mapped_column(JSON)
    profile: Mapped[dict[str, Any]] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    http_calls: Mapped[int] = mapped_column(Integer, default=0)
    fence: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    raw_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    usage: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    last_error: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GraphSnapshotRow(Base):
    """Seal a content-addressed graph under a single library version."""

    __tablename__ = "tm_graph_snapshots"
    snapshot_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    knowledge_base_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_bases.knowledge_base_id"), index=True)
    version_id: Mapped[str] = mapped_column(ForeignKey("tm_knowledge_versions.version_id"), index=True)
    source_hash: Mapped[str] = mapped_column(String(64))
    content_hash: Mapped[str] = mapped_column(String(64))
    profile: Mapped[dict[str, Any]] = mapped_column(JSON)
    unit_ids: Mapped[list[str]] = mapped_column(JSON)
    entity_count: Mapped[int] = mapped_column(Integer)
    assertion_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class GraphEntityRow(Base):
    """Retain every source occurrence when merging same-scope entity identities."""

    __tablename__ = "tm_graph_entities"
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("tm_graph_snapshots.snapshot_id"), primary_key=True)
    entity_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(32), index=True)
    knowledge_model: Mapped[str] = mapped_column(String(128), index=True)
    knowledge_version: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class GraphAssertionRow(Base):
    """Store directional facts together with conditions and exact source locators."""

    __tablename__ = "tm_graph_assertions"
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("tm_graph_snapshots.snapshot_id"), primary_key=True)
    assertion_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    predicate: Mapped[str] = mapped_column(String(32), index=True)
    knowledge_model: Mapped[str] = mapped_column(String(128), index=True)
    knowledge_version: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class GraphQualityRow(Base):
    """Keep automatic structural evidence separate from explicit version review."""

    __tablename__ = "tm_graph_quality_reports"
    report_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("tm_graph_snapshots.snapshot_id"), unique=True)
    content_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
