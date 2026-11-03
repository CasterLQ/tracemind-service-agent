"""Keep consent, memory versions and provenance in short MySQL transactions."""

import re
from datetime import timedelta
from hashlib import sha256
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.errors import AppError
from retrieval_graph.memory_policy import Candidate, equivalent, normalize
from retrieval_graph.storage.models import MemoryRow, MemorySettingsRow, TurnRow, utcnow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.telemetry import event


async def locked_settings(session: AsyncSession, user: str) -> MemorySettingsRow | None:
    """Use a current locking read even under MySQL REPEATABLE READ snapshots."""
    return cast(
        MemorySettingsRow | None,
        await session.scalar(
            select(MemorySettingsRow)
            .where(MemorySettingsRow.user_id == user)
            .with_for_update()
        ),
    )


async def check_version(
    session: AsyncSession, row: TurnRow, *, replay: bool = False
) -> MemorySettingsRow | None:
    """Reject any result that depended on revoked or changed consent/content."""
    if row.memory_version is None:
        return None
    settings = await locked_settings(session, row.user_id)
    event("memory_settings_checked", turn_id=row.turn_id, replay=replay)
    if settings is None or settings.version != row.memory_version:
        raise AppError(
            "RESULT_STALE" if replay else "MEMORY_CHANGED",
            "记忆或开关已变化，请使用新请求键重新提问。",
            409,
        )
    if row.memory_refs:
        refs = (
            await session.scalars(
                select(MemoryRow)
                .where(
                    MemoryRow.user_id == row.user_id,
                    MemoryRow.memory_id.in_([r["memory_id"] for r in row.memory_refs]),
                )
                .with_for_update()
            )
        ).all()
        known = {
            (r.memory_id, r.revision)
            for r in refs
            if r.status == "active"
            and (r.expires_at is None or r.expires_at > utcnow())
        }
        if any((r["memory_id"], r["revision"]) not in known for r in row.memory_refs):
            raise AppError(
                "RESULT_STALE" if replay else "MEMORY_CHANGED",
                "使用的记忆已到期或变化，请使用新请求键。",
                409,
            )
    return settings


def scrub(row: MemoryRow) -> None:
    """Retain only an owned tombstone with no remembered content or source excerpt."""
    row.status = "deleted"
    row.value = row.normalized_value = row.source_excerpt = row.source_hash = ""
    row.source_thread_id = row.source_message_id = None
    row.sources, row.confidence = [], 0
    row.revision += 1
    row.updated_at = utcnow()
    row.expires_at = None


async def delete_thread_memories(session: AsyncSession, user: str, thread: str) -> None:
    """Revoke current-source memories and remove older merged source references."""
    settings = await locked_settings(session, user)
    if settings is None:
        return
    rows = (
        await session.scalars(
            select(MemoryRow)
            .where(MemoryRow.user_id == user, MemoryRow.status == "active")
            .with_for_update()
        )
    ).all()
    changed = False
    for row in rows:
        if row.source_thread_id == thread:
            scrub(row)
            changed = True
        else:
            kept = [s for s in row.sources if s["thread_id"] != thread]
            if len(kept) != len(row.sources):
                row.sources = kept
                changed = True
    if changed:
        settings.version += 1
        settings.updated_at = utcnow()


class MemoryStore:
    """Read memory content only after global and user permission checks."""

    def __init__(self, metadata: MetadataStore) -> None:
        """Reuse the existing database and connection lifecycle."""
        self.metadata, self.settings = metadata, metadata.settings

    async def ensure_settings(self, user: str) -> None:
        """Create a consent row in its own short transaction before locking it."""
        try:
            async with self.metadata.session() as session:
                if await session.get(MemorySettingsRow, user) is None:
                    session.add(MemorySettingsRow(user_id=user))
        except IntegrityError:
            pass  # A concurrent initializer won the same primary key.

    async def get_settings(self, user: str) -> dict[str, Any]:
        """Return consent metadata without selecting remembered values."""
        async with self.metadata.session() as session:
            row = await session.get(MemorySettingsRow, user)
            return {
                "global_enabled": self.settings.memory_enabled,
                "enabled": bool(row and row.enabled),
                "effective_enabled": bool(
                    self.settings.memory_enabled and row and row.enabled
                ),
                "version": row.version if row else 1,
            }

    async def set_enabled(self, user: str, enabled: bool) -> dict[str, Any]:
        """Revoke in-flight usage immediately through a version increment."""
        if enabled and not self.settings.memory_enabled:
            raise AppError(
                "MEMORY_DISABLED", "全局记忆开关关闭，不能启用用户记忆。", 409
            )
        await self.ensure_settings(user)
        async with self.metadata.session() as session:
            row = await locked_settings(session, user)
            assert row is not None
            if row.enabled != enabled:
                row.enabled, row.version, row.updated_at = (
                    enabled,
                    row.version + 1,
                    utcnow(),
                )
        return await self.get_settings(user)

    async def recall(
        self, session: AsyncSession, user: str, question: str
    ) -> list[dict[str, Any]]:
        """Select at most five relevant active values using SQL keys/terms, no vectors."""
        keys = ["language", "response_style", "timezone", "unit_system"]
        for key, words in {
            "database": "数据库 mysql sql database",
            "vector_store": "向量 milvus vector",
            "programming_language": "语言 代码 python java 编程",
            "project_name": "项目 名称 project",
            "project_scope": "项目 范围 scope",
            "answer_format": "回答 格式 format",
            "active_task": "任务 继续 task",
        }.items():
            if any(word in question.casefold() for word in words.split()):
                keys.append(key)
        terms = re.findall(r"[\w]{2,32}", normalize(question))[:16]
        matches: list[ColumnElement[bool]] = [MemoryRow.key.in_(keys)]
        matches.extend(
            MemoryRow.normalized_value.contains(term, autoescape=True) for term in terms
        )
        rows = (
            await session.scalars(
                select(MemoryRow)
                .where(
                    MemoryRow.user_id == user,
                    MemoryRow.status == "active",
                    MemoryRow.confidence >= 0.85,
                    or_(
                        MemoryRow.expires_at.is_(None), MemoryRow.expires_at > utcnow()
                    ),
                    or_(*matches),
                )
                .order_by(MemoryRow.updated_at.desc(), MemoryRow.memory_id)
                .limit(5)
            )
        ).all()
        return [
            {
                "memory_id": r.memory_id,
                "type": r.type,
                "key": r.key,
                "value": r.value,
                "revision": r.revision,
                "authority": "user_preference_only",
            }
            for r in rows
        ]

    async def save(
        self, session: AsyncSession, turn: TurnRow, items: list[Candidate], source: str
    ) -> list[str]:
        """Commit validated values inside the same fenced transaction as the answer."""
        settings = await check_version(session, turn)
        if (
            not self.settings.memory_enabled
            or not turn.memory_active
            or settings is None
            or not settings.enabled
        ):
            raise AppError("MEMORY_CHANGED", "记忆权限已变化，不能保存。", 409)
        saved = []
        now = utcnow()
        message_id = sha256((turn.turn_id + ":human").encode()).hexdigest()[:32]
        provenance = {
            "thread_id": turn.thread_id,
            "message_id": message_id,
            "excerpt": source[:500],
            "hash": sha256(source.encode()).hexdigest(),
            "at": now.isoformat() + "Z",
        }
        for item in items:
            row = await session.scalar(
                select(MemoryRow)
                .where(
                    MemoryRow.user_id == turn.user_id,
                    MemoryRow.type == item.type,
                    MemoryRow.key == item.key,
                )
                .with_for_update()
            )
            same = (
                row is not None
                and row.status == "active"
                and equivalent(row.value, item.value)
            )
            if row is None:
                row = MemoryRow(
                    memory_id=uuid4().hex,
                    user_id=turn.user_id,
                    type=item.type,
                    key=item.key,
                    revision=1,
                    sources=[],
                )
                session.add(row)
            elif not same:
                row.revision += 1
            if not same:
                row.value, row.normalized_value, row.sources = (
                    item.value,
                    normalize(item.value),
                    [],
                )
            row.source_thread_id, row.source_message_id = turn.thread_id, message_id
            row.source_excerpt, row.source_hash = (
                provenance["excerpt"],
                provenance["hash"],
            )
            row.sources = [s for s in row.sources if s["message_id"] != message_id][
                -4:
            ] + [provenance]
            row.confidence, row.status, row.updated_at = item.confidence, "active", now
            # Explicit reaffirmation starts a fresh bounded task period, never an implicit recall.
            row.expires_at = (
                now + timedelta(days=7) if item.type == "task_constraint" else None
            )
            saved.append(row.memory_id)
            turn.memory_refs = [
                r for r in turn.memory_refs if r["memory_id"] != row.memory_id
            ] + [{"memory_id": row.memory_id, "revision": row.revision}]
        if saved:
            settings.version += 1
            settings.updated_at = now
            turn.memory_version = settings.version
        return saved

    async def list_memories(
        self, user: str, after: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        """Expose provenance and estimated confidence only while enabled."""
        async with self.metadata.session() as session:
            settings = await locked_settings(session, user)
            if (
                not self.settings.memory_enabled
                or settings is None
                or not settings.enabled
            ):
                return {"memories": [], "next_cursor": None, "status": "disabled"}
            query = select(MemoryRow).where(
                MemoryRow.user_id == user,
                MemoryRow.status == "active",
                or_(MemoryRow.expires_at.is_(None), MemoryRow.expires_at > utcnow()),
            )
            if after:
                query = query.where(MemoryRow.memory_id > after)
            rows = (
                await session.scalars(
                    query.order_by(MemoryRow.memory_id).limit(limit + 1)
                )
            ).all()
            return {
                "memories": [
                    {
                        "memory_id": r.memory_id,
                        "type": r.type,
                        "key": r.key,
                        "value": r.value,
                        "source_thread_id": r.source_thread_id,
                        "source_message_id": r.source_message_id,
                        "source_excerpt": r.source_excerpt,
                        "source_hash": r.source_hash,
                        "sources": r.sources,
                        "confidence": r.confidence,
                        "revision": r.revision,
                        "created_at": r.created_at.isoformat() + "Z",
                        "updated_at": r.updated_at.isoformat() + "Z",
                        "expires_at": r.expires_at.isoformat() + "Z"
                        if r.expires_at
                        else None,
                    }
                    for r in rows[:limit]
                ],
                "version": settings.version,
                "status": "enabled",
                "next_cursor": rows[limit - 1].memory_id if len(rows) > limit else None,
            }

    async def delete(self, user: str, memory_id: str) -> dict[str, str]:
        """Delete even when disabled, but never reveal another user's identifiers."""
        async with self.metadata.session() as session:
            settings = await locked_settings(session, user)
            row = await session.scalar(
                select(MemoryRow)
                .where(MemoryRow.user_id == user, MemoryRow.memory_id == memory_id)
                .with_for_update()
            )
            if row is None:
                raise AppError("NOT_FOUND", "记忆不存在或不可访问。", 404)
            if row.status != "deleted":
                assert settings is not None
                scrub(row)
                settings.version += 1
                settings.updated_at = utcnow()
        return {"memory_id": memory_id, "status": "deleted"}
