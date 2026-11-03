"""Short SQL transactions for durable turns, fencing and raw conversation history."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import (
    index_scope,
    knowledge_owner,
    restore_index,
)
from retrieval_graph.memory_policy import Candidate
from retrieval_graph.storage.memories import (
    MemoryStore,
    check_version,
    delete_thread_memories,
    locked_settings,
)
from retrieval_graph.storage.models import (
    ChunkRow,
    ConversationRow,
    DocumentRow,
    MessageRow,
    TurnEventRow,
    TurnRow,
    utcnow,
)
from retrieval_graph.storage.sql import MetadataStore


@dataclass
class TurnClaim:
    """Carry only the accepted turn's identifiers and durable accounting."""

    turn_id: str
    thread_id: str
    user_id: str
    request_key: str
    request_hash: str
    fence: str
    deadline: datetime
    checkpoint_key: str
    step_count: int
    chat_calls: int
    call_counts: dict[str, int]
    tokens_in: int | None
    tokens_out: int | None
    response: dict[str, Any] | None
    replay: bool = False
    resumed: bool = False
    execution_policy: str = "legacy"


def snapshot(row: TurnRow, *, replay: bool = False, resumed: bool = False) -> TurnClaim:
    """Detach mutable ORM state from the executor's fencing token."""
    return TurnClaim(
        row.turn_id,
        row.thread_id,
        row.user_id,
        row.request_key,
        row.request_hash,
        row.fence,
        row.deadline,
        row.checkpoint_key,
        row.step_count,
        row.chat_calls,
        dict(row.call_counts),
        row.tokens_in,
        row.tokens_out,
        row.response,
        replay,
        resumed,
        row.execution_policy,
    )


class ConversationStore:
    """Serialize each thread with a DB row lock and renewable fenced turn lease."""

    def __init__(self, metadata: MetadataStore) -> None:
        """Share the established bounded SQL transaction boundary."""
        self.metadata, self.settings = metadata, metadata.settings
        self.memories = MemoryStore(metadata)

    async def flag_late_checkpoint(self, claim: TurnClaim) -> None:
        """Reopen cleanup when an old write finishes after a deletion receipt."""
        async with self.metadata.session() as session:
            conversation = await self._thread(
                session, claim.user_id, claim.thread_id, deleting=True
            )
            if conversation.status == "deleted":
                conversation.status = "deleting"

    async def _thread(
        self, session: AsyncSession, user: str, thread: str, *, deleting: bool = False
    ) -> ConversationRow:
        from retrieval_graph.auth_service import require_active

        await require_active(session)
        row = await session.scalar(
            select(ConversationRow)
            .where(ConversationRow.user_id == user, ConversationRow.thread_id == thread)
            .with_for_update()
        )
        if row is None or (row.status != "active" and not deleting):
            raise AppError("NOT_FOUND", "会话不存在或不可访问。", 404)
        restore_index(user,row.index_namespace)
        return row

    async def _guard(
        self, session: AsyncSession, claim: TurnClaim
    ) -> tuple[ConversationRow, TurnRow]:
        conversation = await self._thread(session, claim.user_id, claim.thread_id)
        self.require_ai(conversation)
        row = await session.scalar(
            select(TurnRow)
            .where(TurnRow.turn_id == claim.turn_id, TurnRow.user_id == claim.user_id)
            .with_for_update()
        )
        now = utcnow()
        if (
            row is None
            or row.status != "running"
            or row.fence != claim.fence
            or row.lease_until <= now
            or row.deadline <= now
            or conversation.active_turn_id != row.turn_id
        ):
            raise AppError("TURN_FENCED", "轮次租约已失效，不能继续写入。", 409)
        await self._memory_guard(session, row)
        return conversation, row

    @staticmethod
    def require_ai(conversation: ConversationRow) -> None:
        """Reject execution while a human owns or has closed the conversation."""
        if conversation.control_mode != "ai":
            raise AppError("HUMAN_CONTROL", "会话已交给人工处理；结案后由提问者显式恢复AI。", 409)

    async def check_delivery(self, user: str, thread: str) -> None:
        """Recheck ownership immediately before delivering a completed answer."""
        async with self.metadata.session() as session:
            self.require_ai(await self._thread(session, user, thread))

    async def _memory_guard(
        self, session: AsyncSession, row: TurnRow, *, replay: bool = False
    ) -> None:
        if row.memory_active and not self.settings.memory_enabled:
            raise AppError(
                "RESULT_STALE" if replay else "MEMORY_CHANGED",
                "全局记忆开关已关闭，请使用新请求键。",
                409,
            )
        await check_version(session, row, replay=replay)

    async def prepare_memory(
        self, claim: TurnClaim, requested: bool | None, question: str
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Bind consent once per turn and reconstruct live, non-checkpointed recall."""
        if self.settings.memory_enabled and requested is not False:
            await self.memories.ensure_settings(claim.user_id)
        async with self.metadata.session() as session:
            _, row = await self._guard(session, claim)
            if not row.memory_configured:
                row.memory_configured = True
                if (
                    self.settings.memory_enabled
                    and requested is not False
                    and not claim.resumed
                ):
                    settings = await locked_settings(session, claim.user_id)
                    assert settings is not None
                    row.memory_version, row.memory_active = (
                        settings.version,
                        settings.enabled,
                    )
            if not row.memory_active:
                return False, []
            # On resume, do not adopt newly relevant memories absent from the original snapshot.
            recalled = await self.memories.recall(session, claim.user_id, question)
            if claim.resumed:
                original = {(r["memory_id"], r["revision"]) for r in row.memory_refs}
                recalled = [
                    r for r in recalled if (r["memory_id"], r["revision"]) in original
                ]
            else:
                row.memory_refs = [
                    {"memory_id": r["memory_id"], "revision": r["revision"]}
                    for r in recalled
                ]
            row.memory_reads += 1
            from retrieval_graph.telemetry import event

            event(
                "memory_content_read",
                turn_id=row.turn_id,
                reads=row.memory_reads,
                recalled=len(recalled),
            )
            return True, recalled

    async def _evidence(
        self, session: AsyncSession, user: str, versions: list[dict[str, str]]
    ) -> None:
        if not versions:
            return
        rows = (
            await session.scalars(
                select(ChunkRow)
                .join(DocumentRow)
                .where(
                    ChunkRow.user_id == knowledge_owner(user),
                    DocumentRow.user_id == knowledge_owner(user),
                    DocumentRow.status == "ready",
                    DocumentRow.generation == ChunkRow.generation,
                    DocumentRow.embedding_version == self.settings.embedding_version,
                    ChunkRow.chunk_id.in_([v["chunk_id"] for v in versions]),
                )
                .with_for_update()
            )
        ).all()
        known = {(r.chunk_id, r.generation) for r in rows}
        if any((v["chunk_id"], v["generation"]) not in known for v in versions):
            raise AppError(
                "RESULT_STALE", "回答来源已变化，请使用新的请求键重新提问。", 409
            )

    async def claim_turn(
        self,
        user: str,
        thread_id: str | None,
        request_key: str,
        request_hash: str,
        message: str,
    ) -> TurnClaim:
        """Deduplicate before allocating a new thread; never renew the overall deadline."""
        for attempt in range(2):
            try:
                return await self._claim(
                    user, thread_id, request_key, request_hash, message
                )
            except IntegrityError:
                if attempt:
                    raise AppError(
                        "TURN_BUSY", "请求正在被处理，请稍后重试。", 409
                    ) from None
        raise AssertionError("unreachable")

    async def _claim(
        self, user: str, thread_id: str | None, key: str, digest: str, message: str
    ) -> TurnClaim:
        async with self.metadata.session() as session:
            existing = await session.scalar(
                select(TurnRow).where(
                    TurnRow.user_id == user, TurnRow.request_key == key
                )
            )
            now = utcnow()
            if existing is not None:
                conversation = await self._thread(session, user, existing.thread_id)
                self.require_ai(conversation)
                row = await session.scalar(
                    select(TurnRow)
                    .where(TurnRow.turn_id == existing.turn_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                assert row is not None
                if row.request_hash != digest or thread_id not in {None, row.thread_id}:
                    raise AppError(
                        "IDEMPOTENCY_CONFLICT", "同一请求键不能用于不同内容。", 409
                    )
                if row.status == "completed":
                    await self._evidence(session, user, row.evidence_versions)
                    await self._memory_guard(session, row, replay=True)
                    return snapshot(row, replay=True)
                if row.status != "running" or row.deadline <= now:
                    raise AppError(
                        "TURN_INTERRUPTED", "原轮次已结束或超时，请使用新请求键。", 409
                    )
                if row.lease_until > now:
                    raise AppError("TURN_BUSY", "轮次仍在运行，请稍后重试。", 409)
                row.fence = uuid4().hex
                row.lease_until = min(
                    row.deadline,
                    now + timedelta(seconds=self.settings.turn_lease_seconds),
                )
                if row.pending_calls:
                    row.tokens_in = row.tokens_out = None
                    row.pending_calls = 0
                conversation.active_turn_id = row.turn_id
                await session.flush()
                return snapshot(row, resumed=True)
            if thread_id is None:
                conversation = ConversationRow(
                    thread_id=uuid4().hex,
                    user_id=user,
                    runtime_id="",
                    index_namespace=(binding[1] if (binding := index_scope.get()) else None),
                    status="active",
                    version=1,
                    next_sequence=1,
                )
                session.add(conversation)
                await session.flush()
            else:
                conversation = await self._thread(session, user, thread_id)
            self.require_ai(conversation)
            if conversation.active_turn_id:
                # InnoDB REPEATABLE READ may already have a snapshot from the
                # request-key lookup. Use a current locking read, otherwise a
                # just-committed competing turn can be invisible here.
                previous = await session.scalar(
                    select(TurnRow)
                    .where(TurnRow.turn_id == conversation.active_turn_id)
                    .with_for_update()
                )
                if previous is not None and previous.status == "running":
                    if previous.lease_until > now:
                        raise AppError("TURN_BUSY", "此会话已有运行中的轮次。", 409)
                    # New keys do not silently replace a resumable unfinished request.
                    if previous.deadline > now:
                        raise AppError(
                            "TURN_PENDING", "请先用原请求键恢复中断轮次。", 409
                        )
                    previous.status = "interrupted"
            turn_id = uuid4().hex
            checkpoint_key = (
                "tracemind_"
                + sha256(
                    f"{user}:{conversation.thread_id}:{conversation.version}:{turn_id}".encode()
                ).hexdigest()
            )
            row = TurnRow(
                turn_id=turn_id,
                thread_id=conversation.thread_id,
                user_id=user,
                request_key=key,
                request_hash=digest,
                execution_policy="adaptive-v1" if self.settings.agent_policy == "adaptive" else "legacy",
                fence=uuid4().hex,
                deadline=now + timedelta(seconds=self.settings.request_timeout_seconds),
                lease_until=now
                + timedelta(
                    seconds=min(
                        self.settings.turn_lease_seconds,
                        self.settings.request_timeout_seconds,
                    )
                ),
                checkpoint_key=checkpoint_key,
            )
            session.add(row)
            await session.flush()
            session.add(
                MessageRow(
                    message_id=sha256((turn_id + ":human").encode()).hexdigest()[:32],
                    thread_id=conversation.thread_id,
                    turn_id=turn_id,
                    user_id=user,
                    sequence=conversation.next_sequence,
                    role="human",
                    content=message,
                )
            )
            conversation.next_sequence += 1
            conversation.active_turn_id = turn_id
            conversation.updated_at = now
            await session.flush()
            return snapshot(row)

    async def check(self, claim: TurnClaim) -> None:
        """Fence source reads and checkpoint writes as well as final commits."""
        async with self.metadata.session() as session:
            await self._guard(session, claim)

    async def renew(self, claim: TurnClaim) -> None:
        """Keep a live owner distinguishable from an expired process."""
        async with self.metadata.session() as session:
            _, row = await self._guard(session, claim)
            row.lease_until = min(
                row.deadline,
                utcnow() + timedelta(seconds=self.settings.turn_lease_seconds),
            )

    async def reserve_action(
        self, claim: TurnClaim, digest: str
    ) -> tuple[int, dict[str, int]]:
        """Charge before execution, including actions interrupted before checkpointing."""
        async with self.metadata.session() as session:
            _, row = await self._guard(session, claim)
            if row.step_count >= self.settings.agent_max_steps:
                raise AppError("STEP_LIMIT", "行动次数已达上限。", 429)
            if row.call_counts.get(digest, 0) >= self.settings.agent_max_repeated_calls:
                raise AppError("REPEATED_CALL_LIMIT", "重复工具调用已达上限。", 429)
            row.step_count += 1
            row.call_counts = {
                **row.call_counts,
                digest: row.call_counts.get(digest, 0) + 1,
            }
            return row.step_count, dict(row.call_counts)

    async def reserve_chat_call(self, claim: TurnClaim) -> int:
        """Reserve one logical call before contacting a supplier."""
        async with self.metadata.session() as session:
            _, row = await self._guard(session, claim)
            if row.chat_calls >= self.settings.agent_max_chat_calls:
                raise AppError("CHAT_CALL_LIMIT", "模型调用次数已达上限。", 429)
            row.chat_calls += 1
            row.pending_calls += 1
            return row.chat_calls

    async def record_usage(
        self, claim: TurnClaim, incoming: int | None, outgoing: int | None
    ) -> None:
        """Keep unknown interrupted usage unknown rather than inventing zero cost."""
        async with self.metadata.session() as session:
            _, row = await self._guard(session, claim)
            row.pending_calls = max(0, row.pending_calls - 1)
            row.tokens_in = (
                row.tokens_in + incoming
                if row.tokens_in is not None and incoming is not None
                else None
            )
            row.tokens_out = (
                row.tokens_out + outgoing
                if row.tokens_out is not None and outgoing is not None
                else None
            )

    async def complete_turn(
        self,
        claim: TurnClaim,
        response: dict[str, Any],
        versions: list[dict[str, str]],
        *,
        memories: list[Candidate] | None = None,
        memory_source: str = "",
        memory_only: bool = False,
    ) -> None:
        """Atomically commit the public response and one assistant message."""
        async with self.metadata.session() as session:
            conversation, row = await self._guard(session, claim)
            await self._evidence(session, claim.user_id, versions)
            if memories:
                saved = await self.memories.save(session, row, memories, memory_source)
                response["memory"] = {
                    **response.get("memory", {}),
                    "status": "saved",
                    "saved_ids": saved,
                }
                if memory_only:
                    response["answer"] = (
                        "已记住你明确提供的信息。可在记忆列表查看来源或删除。"
                    )
            session.add(
                MessageRow(
                    message_id=sha256(
                        (row.turn_id + ":assistant").encode()
                    ).hexdigest()[:32],
                    thread_id=row.thread_id,
                    turn_id=row.turn_id,
                    user_id=row.user_id,
                    sequence=conversation.next_sequence,
                    role="ai",
                    content=str(response["answer"]),
                )
            )
            conversation.next_sequence += 1
            conversation.active_turn_id = None
            conversation.updated_at = utcnow()
            row.response, row.evidence_versions, row.status = (
                response,
                versions,
                "completed",
            )
            row.lease_until = utcnow()

    async def interrupt(self, claim: TurnClaim, *, terminal: bool = False) -> None:
        """Release the executor without reviving a deleted thread or stale owner."""
        async with self.metadata.session() as session:
            conversation = await self._thread(
                session, claim.user_id, claim.thread_id, deleting=True
            )
            row = await session.scalar(
                select(TurnRow)
                .where(TurnRow.turn_id == claim.turn_id)
                .with_for_update()
            )
            if row and row.fence == claim.fence and row.status == "running":
                row.lease_until = utcnow()
                if terminal:
                    row.status = "interrupted"
                    if conversation.active_turn_id == row.turn_id:
                        conversation.active_turn_id = None

    async def history(self, user: str, thread: str) -> list[BaseMessage]:
        """Load a bounded projection of completed rounds, never mutate originals."""
        async with self.metadata.session() as session:
            await self._thread(session, user, thread)
            rows = (
                await session.scalars(
                    select(MessageRow)
                    .join(TurnRow)
                    .where(
                        MessageRow.user_id == user,
                        MessageRow.thread_id == thread,
                        TurnRow.status == "completed",
                    )
                    .order_by(MessageRow.sequence.desc())
                    .limit(200)
                )
            ).all()
            return [
                (HumanMessage if r.role == "human" else AIMessage)(
                    content=r.content, id=r.message_id
                )
                for r in reversed(rows)
            ]

    async def list_messages(
        self, user: str, thread: str, *, after: int = 0, limit: int = 50
    ) -> dict[str, Any]:
        """Expose original records, including explicitly labelled unfinished inputs."""
        async with self.metadata.session() as session:
            await self._thread(session, user, thread)
            rows = (
                await session.execute(
                    select(MessageRow, TurnRow.status)
                    .join(TurnRow)
                    .where(
                        MessageRow.user_id == user,
                        MessageRow.thread_id == thread,
                        MessageRow.sequence > after,
                    )
                    .order_by(MessageRow.sequence)
                    .limit(limit + 1)
                )
            ).all()
            return {
                "messages": [
                    {
                        "message_id": r.message_id,
                        "turn_id": r.turn_id,
                        "sequence": r.sequence,
                        "role": r.role,
                        "content": r.content,
                        "turn_status": status,
                        "created_at": r.created_at.isoformat() + "Z",
                    }
                    for r, status in rows[:limit]
                ],
                "next_cursor": rows[limit - 1][0].sequence
                if len(rows) > limit
                else None,
            }

    async def list_threads(
        self, user: str, *, after: str | None = None, limit: int = 50
    ) -> dict[str, Any]:
        """Page owned active threads in a stable identifier order."""
        async with self.metadata.session() as session:
            query = select(ConversationRow).where(
                ConversationRow.user_id == user, ConversationRow.status == "active"
            )
            if after:
                query = query.where(ConversationRow.thread_id > after)
            rows = (
                await session.scalars(
                    query.order_by(ConversationRow.thread_id).limit(limit + 1)
                )
            ).all()
            return {
                "conversations": [
                    {
                        "thread_id": r.thread_id,
                        "created_at": r.created_at.isoformat() + "Z",
                        "updated_at": r.updated_at.isoformat() + "Z",
                        "control_mode": r.control_mode,
                    }
                    for r in rows[:limit]
                ],
                "next_cursor": rows[limit - 1].thread_id if len(rows) > limit else None,
            }

    async def begin_delete(self, user: str, thread: str) -> tuple[list[str], bool]:
        """Hide immediately, but wait for old leases before claiming physical cleanup."""
        async with self.metadata.session() as session:
            conversation = await self._thread(session, user, thread, deleting=True)
            from retrieval_graph.storage.handoffs import HandoffEventRow, HandoffRow
            from retrieval_graph.storage.versions import FeedbackRow

            await session.execute(delete(FeedbackRow).where(FeedbackRow.thread_id == thread))

            cases = select(HandoffRow.case_id).where(HandoffRow.thread_id == thread)
            await session.execute(delete(HandoffEventRow).where(HandoffEventRow.case_id.in_(cases)))
            await session.execute(delete(HandoffRow).where(HandoffRow.thread_id == thread))
            if conversation.status == "active":
                conversation.status = "deleting"
                conversation.version += 1
            await delete_thread_memories(session, user, thread)
            rows = (
                await session.scalars(
                    select(TurnRow).where(
                        TurnRow.thread_id == thread, TurnRow.user_id == user
                    )
                )
            ).all()
            return [r.checkpoint_key for r in rows], any(
                r.status == "running" and r.lease_until > utcnow() for r in rows
            )

    async def finish_delete(self, user: str, thread: str) -> None:
        """Delete only after the caller has removed this thread's checkpoints."""
        async with self.metadata.session() as session:
            conversation = await self._thread(session, user, thread, deleting=True)
            live = await session.scalar(
                select(TurnRow.turn_id).where(
                    TurnRow.thread_id == thread,
                    TurnRow.status == "running",
                    TurnRow.lease_until > utcnow(),
                )
            )
            if live:
                raise AppError(
                    "TURN_BUSY", "会话已隐藏，等待在途轮次退出后重试删除。", 409
                )
            await session.execute(delete(TurnEventRow).where(TurnEventRow.turn_id.in_(select(TurnRow.turn_id).where(TurnRow.user_id == user, TurnRow.thread_id == thread))))
            await session.execute(
                delete(MessageRow).where(
                    MessageRow.user_id == user, MessageRow.thread_id == thread
                )
            )
            # Keep content-free request-key tombstones: retrying a deleted first
            # turn must not create a new conversation under the same key.
            turns = (
                await session.scalars(
                    select(TurnRow).where(
                        TurnRow.user_id == user, TurnRow.thread_id == thread
                    )
                )
            ).all()
            for turn in turns:
                turn.status, turn.response, turn.evidence_versions = "deleted", None, []
                turn.call_counts, turn.pending_calls = {}, 0
                turn.tokens_in = turn.tokens_out = None
                turn.memory_refs, turn.memory_version, turn.memory_active = (
                    [],
                    None,
                    False,
                )
            conversation.status, conversation.active_turn_id = "deleted", None
