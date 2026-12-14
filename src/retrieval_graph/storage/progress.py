"""Serialize a small progress journal through the existing fenced turn locks."""

import asyncio
import json
from typing import Any

from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.storage.conversations import ConversationStore, TurnClaim
from retrieval_graph.storage.models import TurnEventRow, TurnRow, utcnow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.telemetry import event

TYPES = {
    "accepted",
    "planning",
    "tool_started",
    "tool_finished",
    "evidence_checked",
    "graph_retrieved",
    "preempted",
    "terminal",
}
TEXT_VALUES = {
    "stage": {"route", "verify"},
    "tool": {"search_knowledge", "read_chunk", "rejected"},
    "status": {
        "running",
        "completed",
        "retrying",
        "sufficient",
        "insufficient",
        "used",
        "fallback",
        "human_takeover",
    },
    "outcome": {
        "answered",
        "needs_clarification",
        "insufficient_evidence",
        "budget_exhausted",
        "dependency_failed",
    },
}


def project(payload: dict[str, Any]) -> dict[str, Any]:
    """Discard arbitrary text and accept only fixed enums and bounded counters."""
    result: dict[str, Any] = {}
    for name, value in payload.items():
        if (
            name in TEXT_VALUES
            and isinstance(value, str)
            and value in TEXT_VALUES[name]
        ):
            result[name] = value
        elif name in {"step", "count"} and type(value) is int and 0 <= value <= 10000:
            result[name] = value
    return result


def public_event(row: TurnEventRow) -> dict[str, Any]:
    """Return one bounded event without server execution details."""
    return {"sequence": row.sequence, "type": row.event_type, "payload": row.payload}


class ProgressStore:
    """Preserve at most 199 progress events plus one committed terminal event."""

    def __init__(
        self, metadata: MetadataStore, conversations: ConversationStore
    ) -> None:
        """Reuse authoritative identity, lease and memory checks."""
        self.metadata, self.conversations = metadata, conversations

    async def append(
        self, claim: TurnClaim, event_type: str, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Lock the turn before allocating an ordinal; reject stale executors."""
        if event_type not in TYPES:
            raise AppError("PROGRESS_EVENT_INVALID", "进度事件无效。", 422)
        safe = project(payload)
        if event_type == "accepted":
            safe.update(thread_id=claim.thread_id, turn_id=claim.turn_id)
        if len(json.dumps(safe, ensure_ascii=False).encode()) > 1024:
            raise AppError("PROGRESS_PAYLOAD_LIMIT", "进度事件过大。", 422)
        async with self.metadata.session() as session:
            if event_type == "terminal":
                await self.conversations._thread(
                    session, claim.user_id, claim.thread_id
                )
                row = await session.scalar(
                    select(TurnRow)
                    .where(
                        TurnRow.turn_id == claim.turn_id,
                        TurnRow.user_id == claim.user_id,
                    )
                    .with_for_update()
                )
                if row is None or row.status != "completed" or row.fence != claim.fence:
                    raise AppError("TURN_FENCED", "轮次尚未提交或执行器已失效。", 409)
                await self.conversations._memory_guard(session, row, replay=True)
                await self.conversations._evidence(
                    session, claim.user_id, row.evidence_versions
                )
                safe = {
                    "status": "completed",
                    **project({"outcome": (row.response or {}).get("outcome")}),
                }
            else:
                await self.conversations._guard(session, claim)
            last = await session.scalar(
                select(TurnEventRow)
                .where(TurnEventRow.turn_id == claim.turn_id)
                .order_by(TurnEventRow.sequence.desc())
                .limit(1)
                .with_for_update()
            )
            if last is not None and last.event_type == "terminal":
                return public_event(last) if event_type == "terminal" else None
            sequence = last.sequence + 1 if last else 1
            if sequence > (200 if event_type == "terminal" else 199):
                return None
            row_event = TurnEventRow(
                turn_id=claim.turn_id,
                sequence=sequence,
                event_type=event_type,
                payload=safe,
            )
            session.add(row_event)
            await session.flush()
            return public_event(row_event)

    async def emit(
        self, claim: TurnClaim | None, event_type: str, payload: dict[str, Any]
    ) -> None:
        """Make progress best-effort without hiding cancellation of the executor."""
        if claim is None:
            return
        try:
            async with asyncio.timeout(1):
                await self.append(claim, event_type, payload)
        except (AppError, TimeoutError):
            event("progress_unavailable", turn_id=claim.turn_id)

    async def record_preempted(
        self, user: str, thread_id: str, turn_id: str
    ) -> dict[str, Any] | None:
        """Append a structured human-takeover interruption event to an in-flight turn."""
        try:
            async with self.metadata.session() as session:
                await self.conversations._thread(session, user, thread_id)
                row = await session.scalar(
                    select(TurnRow)
                    .where(TurnRow.turn_id == turn_id, TurnRow.user_id == user)
                    .with_for_update()
                )
                if row is None or row.status == "completed":
                    return None
                last = await session.scalar(
                    select(TurnEventRow)
                    .where(TurnEventRow.turn_id == turn_id)
                    .order_by(TurnEventRow.sequence.desc())
                    .limit(1)
                    .with_for_update()
                )
                if last is not None and last.event_type in {"terminal", "preempted"}:
                    return public_event(last)
                sequence = last.sequence + 1 if last else 1
                if sequence > 200:
                    return None
                row_event = TurnEventRow(
                    turn_id=turn_id,
                    sequence=sequence,
                    event_type="preempted",
                    payload={"status": "human_takeover"},
                )
                session.add(row_event)
                await session.flush()
                return public_event(row_event)
        except AppError:
            return None

    async def list_after(
        self,
        user: str,
        thread: str,
        turn: str,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Revalidate ownership and completed result freshness on every poll."""
        if not 0 <= after_sequence <= 200 or not 1 <= limit <= 200:
            raise AppError("PROGRESS_CURSOR_INVALID", "进度游标无效。", 422)
        async with self.metadata.session() as session:
            await self.conversations._thread(session, user, thread)
            row = await session.scalar(
                select(TurnRow).where(
                    TurnRow.turn_id == turn,
                    TurnRow.thread_id == thread,
                    TurnRow.user_id == user,
                )
            )
            if row is None:
                raise AppError("NOT_FOUND", "轮次不存在或不可访问。", 404)
            await self.conversations._memory_guard(
                session, row, replay=row.status == "completed"
            )
            if row.status == "completed":
                await self.conversations._evidence(session, user, row.evidence_versions)
            rows = (
                await session.scalars(
                    select(TurnEventRow)
                    .where(
                        TurnEventRow.turn_id == turn,
                        TurnEventRow.sequence > after_sequence,
                    )
                    .order_by(TurnEventRow.sequence)
                    .limit(limit + 1)
                )
            ).all()
            terminal_sequence = await session.scalar(
                select(TurnEventRow.sequence)
                .where(
                    TurnEventRow.turn_id == turn, TurnEventRow.event_type == "terminal"
                )
                .limit(1)
            )
            return {
                "events": [public_event(e) for e in rows[:limit]],
                "has_more": len(rows) > limit,
                "status": row.status,
                "terminal_sequence": terminal_sequence,
                "may_resume": row.status == "running" and row.deadline > utcnow(),
                "retry_required": row.status == "running"
                and (row.lease_until <= utcnow() or row.deadline <= utcnow()),
            }
