"""Persist password accounts, revocable opaque sessions and content-free audit."""

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from retrieval_graph.storage.models import Base, utcnow


class AccountRow(Base):
    """Keep stable application identities independently of login credentials."""

    __tablename__ = "tm_accounts"
    user_id: Mapped[str] = mapped_column(String(128),primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    enabled: Mapped[bool] = mapped_column(default=True)
    credential_version: Mapped[int] = mapped_column(Integer,default=1)
    failed_attempts: Mapped[int] = mapped_column(Integer,default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime,default=utcnow)


class AuthSessionRow(Base):
    """Store only token digests, finite expiry and a credential generation."""

    __tablename__ = "tm_auth_sessions"
    token_digest: Mapped[str] = mapped_column(String(64),primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("tm_accounts.user_id"),index=True)
    credential_version: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime,index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime,default=utcnow)


class AuditRow(Base):
    """Record security and release facts without passwords or chat contents."""

    __tablename__ = "tm_security_audit"
    audit_id: Mapped[str] = mapped_column(String(32),primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(128),index=True)
    action: Mapped[str] = mapped_column(String(40),index=True)
    resource_id: Mapped[str] = mapped_column(String(128),index=True)
    details: Mapped[dict[str,Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime,default=utcnow)
