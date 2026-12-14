"""Coordinate explicit human ownership with the existing SQL turn fence."""

import json
from datetime import timedelta
from hashlib import sha256
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.auth_service import audit
from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import session_owner
from retrieval_graph.knowledge_service import KnowledgeService
from retrieval_graph.schemas.models import ChatResponse
from retrieval_graph.storage.handoffs import HandoffEventRow, HandoffRow
from retrieval_graph.storage.knowledge import LibraryRow, MemberRow
from retrieval_graph.storage.models import ConversationRow, MessageRow, TurnRow, utcnow

# Declarative HITL state machine: (current_control_mode, action) -> (next_case_status, next_control_mode)
HANDOFF_TRANSITIONS: dict[tuple[str, str], tuple[str, str]] = {
    ("ai", "request"): ("waiting", "waiting"),
    ("waiting", "claim"): ("human", "human"),
    ("human", "claim"): ("human", "human"),
    ("waiting", "reply"): ("waiting", "waiting"),
    ("human", "reply"): ("human", "human"),
    ("human", "close"): ("closed", "closed"),
    ("closed", "reopen"): ("waiting", "waiting"),
    ("closed", "resume_ai"): ("closed", "ai"),
}


def validate_transition(control_mode: str, action: str) -> tuple[str, str]:
    """Enforce legal HITL control-plane state transitions explicitly."""
    target = HANDOFF_TRANSITIONS.get((control_mode, action))
    if target is None:
        if action == "reply" and control_mode == "closed":
            raise AppError("HANDOFF_CLOSED", "事项已结案，请重开后补充。", 409)
        raise AppError("HANDOFF_FORBIDDEN", "当前状态或权限不允许该操作。", 409)
    return target


class HandoffInput(BaseModel):
    """Require consented issue text and an explicit idempotency key."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_key: str = Field(pattern=r"^[a-f0-9]{32}$")
    content: str = Field(min_length=1, max_length=2000)


class HandoffAction(HandoffInput):
    """Fence user and handler commands against the observed case revision."""

    action: Literal["claim", "reply", "close", "reopen", "resume_ai"]
    expected_version: int = Field(ge=1)
    content: str = Field(default="", max_length=4000)


class HandlerInput(BaseModel):
    """Grant service capability separately from knowledge administration."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool


def decision(response: ChatResponse) -> dict[str, Any]:
    """Translate verified Agent outcomes into safe application next actions."""
    reason = response.reason or ""
    outcome = response.outcome
    if reason == "conflicting_evidence":
        category, hint = "conflict", "资料存在冲突，请核对适用范围或交给人工确认。"
    elif outcome == "needs_clarification" or reason == "knowledge_scope_required":
        category, hint = "clarify", "请补充型号、版本或具体情境；也可以请人工协助。"
    elif outcome == "dependency_failed" or reason in {"tool_timeout", "model_unavailable", "vector_unavailable", "mcp_unavailable"}:
        category, hint = "dependency_failed", "依赖服务暂不可用，可稍后重试或转人工。"
    elif outcome == "budget_exhausted" or reason in {"step_limit", "chat_call_limit", "repeated_call_limit"}:
        category, hint = "budget_exhausted", "本轮已达到执行预算，可缩小问题范围或转人工。"
    elif reason and reason not in {"direct", "memory_instruction"} or outcome == "insufficient_evidence":
        category, hint = "insufficient_evidence", "现有证据不足以可靠回答，可补充资料或转人工。"
    else:
        category, hint = "answered", "可查看引用核对回答；仍有疑问时可主动转人工。"
    return {"category": category, "message": hint, "handoff_available": True,
            "handoff_recommended": category in {"conflict", "dependency_failed", "budget_exhausted", "insufficient_evidence"}}


class HandoffService:
    """Lock library, conversation, then turn in every control mutation."""

    def __init__(self, knowledge: KnowledgeService):
        """Reuse the library authorizer and durable turn store."""
        self.knowledge = knowledge
        self.runtime = knowledge.runtime
        self.metadata = knowledge.metadata

    async def access(self, session: AsyncSession, user: str, kb: str) -> MemberRow:
        """Serialize membership changes with handoff reads and mutations."""
        await self.knowledge.access(session, user, kb, lock=True)
        member = await session.get(MemberRow, (kb, user))
        assert member is not None
        return member

    async def capability(self, user: str, kb: str) -> dict[str, Any]:
        """Expose only the current user's independent service permission."""
        async with self.metadata.session() as session:
            member = await self.access(session, user, kb)
            return {"can_handle": member.can_handle, "user_id": user}

    async def grant(self, user: str, kb: str, target: str, enabled: bool) -> dict[str, Any]:
        """Allow an administrator to explicitly enable or withdraw handlers."""
        async with self.metadata.session() as session:
            await self.knowledge.access(session, user, kb, "admin", lock=True)
            member = await session.get(MemberRow, (kb, target))
            if member is None:
                raise AppError("NOT_FOUND", "请先添加知识库成员。", 404)
            member.can_handle = enabled
            audit(session,user,"handler_grant",kb,target=target,enabled=enabled)
            return {"user_id": target, "can_handle": enabled}

    async def new_thread(self, user: str, kb: str) -> dict[str, str]:
        """Allocate an owned thread before AI starts so takeover can race safely."""
        async with self.metadata.session() as session:
            await self.access(session, user, kb)
            library = await session.get(LibraryRow,kb)
            assert library is not None
            row = ConversationRow(thread_id=uuid4().hex, user_id=session_owner(kb, user), runtime_id="", control_mode="ai", index_namespace=library.published_index or kb)
            session.add(row)
            return {"thread_id": row.thread_id, "control_mode": "ai"}

    @staticmethod
    def view(row: HandoffRow, conversation: ConversationRow) -> dict[str, Any]:
        """Return bounded shared context and explicit ownership metadata."""
        now = utcnow()
        return {"case_id": row.case_id, "thread_id": row.thread_id, "status": row.status,
                "control_mode": conversation.control_mode, "version": row.version,
                "requester_id": row.requester_id, "assignee_id": row.assignee_id,
                "summary": row.summary, "created_at": row.created_at.isoformat() + "Z",
                "updated_at": row.updated_at.isoformat() + "Z",
                "lease_until": row.lease_until.isoformat() + "Z" if row.lease_until else None,
                "overdue": row.status == "waiting" and row.updated_at < now - timedelta(minutes=30)}

    @staticmethod
    def digest(body: HandoffInput, user: str) -> str:
        """Bind retries to the same actor, action, text and observed revision."""
        return sha256((user + json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False)).encode()).hexdigest()

    async def replay(self, session: AsyncSession, case: HandoffRow, body: HandoffInput, user: str) -> bool:
        """Never repeat a completed command after a transport retry."""
        event = await session.scalar(select(HandoffEventRow).where(HandoffEventRow.case_id == case.case_id, HandoffEventRow.request_key == body.request_key).with_for_update())
        if event is None:
            return False
        if event.request_hash != self.digest(body, user):
            raise AppError("IDEMPOTENCY_CONFLICT", "同一操作键不能用于不同内容。", 409)
        return True

    def record(self, session: AsyncSession, case: HandoffRow, body: HandoffInput, user: str, action: str) -> None:
        """Append consent, ownership and message events in the control transaction."""
        session.add(HandoffEventRow(event_id=uuid4().hex, case_id=case.case_id, version=case.version,
                    request_key=body.request_key, request_hash=self.digest(body, user), actor_id=user,
                    action=action, content=body.content))
        case.updated_at = utcnow()

    async def request(self, user: str, kb: str, thread: str, body: HandoffInput) -> dict[str, Any]:
        """Commit a minimal consented snapshot and invalidate any in-flight AI."""
        interrupted_turn_id: str | None = None
        async with self.metadata.session() as session:
            await self.access(session, user, kb)
            conversation = await self.runtime.conversations._thread(session, session_owner(kb, user), thread)
            case = await session.scalar(select(HandoffRow).where(HandoffRow.thread_id == thread).with_for_update())
            if case is not None:
                if await self.replay(session, case, body, user):
                    return self.view(case, conversation)
                if conversation.control_mode != "ai":
                    raise AppError("HANDOFF_EXISTS", "已有交接事项，请查看状态或补充消息。", 409)
            next_status, next_control = validate_transition(conversation.control_mode, "request")
            question = await session.scalar(select(MessageRow.content).where(MessageRow.thread_id == thread, MessageRow.role == "human").order_by(MessageRow.sequence.desc()).limit(1).with_for_update())
            latest = await session.scalar(select(TurnRow).where(TurnRow.thread_id == thread, TurnRow.status == "completed").order_by(TurnRow.created_at.desc()).limit(1).with_for_update())
            response = latest.response if latest and latest.response else {}
            summary = {"issue": body.content, "latest_question": (question or "")[:2000],
                       "last_answer": str(response.get("answer", ""))[:2000],
                       "reason": response.get("reason"), "outcome": response.get("outcome"),
                       "citations": [{k: c.get(k) for k in ("chunk_id", "filename", "page_number")} | {"snippet": str(c.get("snippet", ""))[:300]} for c in response.get("citations", [])[:5]],
                       "evidence_notice": "交接时摘要，仅供定位；可能来自上一轮，来源变更后须重新核验。"}
            if case is None:
                case = HandoffRow(case_id=uuid4().hex, thread_id=thread, knowledge_base_id=kb, requester_id=user, summary=summary, version=1)
                session.add(case)
                await session.flush()
            else:
                case.version += 1
                case.summary = summary
            case.status, case.assignee_id, case.lease_until = next_status, None, None
            if conversation.active_turn_id:
                turn = await session.scalar(select(TurnRow).where(TurnRow.turn_id == conversation.active_turn_id).with_for_update())
                if turn and turn.status == "running":
                    interrupted_turn_id = turn.turn_id
                    turn.status, turn.fence, turn.lease_until = "interrupted", uuid4().hex, utcnow()
                    if turn.pending_calls:
                        turn.tokens_in = turn.tokens_out = None
            conversation.active_turn_id, conversation.control_mode = None, next_control
            conversation.updated_at = utcnow()
            self.record(session, case, body, user, "request")
            await session.flush()
            result = self.view(case, conversation)
        if interrupted_turn_id is not None:
            await self.runtime.progress.record_preempted(
                session_owner(kb, user), thread, interrupted_turn_id
            )
        self.runtime.preempt_thread(thread)
        return result

    async def own(self, user: str, kb: str, thread: str) -> dict[str, Any]:
        """Let members inspect only their own conversation's handoff state."""
        async with self.metadata.session() as session:
            await self.access(session, user, kb)
            conversation = await self.runtime.conversations._thread(session, session_owner(kb, user), thread)
            case = await session.scalar(select(HandoffRow).where(HandoffRow.thread_id == thread))
            return {"control_mode": conversation.control_mode, "handoff": self.view(case, conversation) if case else None}

    async def locked_case(self, session: AsyncSession, user: str, kb: str, case_id: str) -> tuple[HandoffRow, ConversationRow, MemberRow]:
        """Enforce Library -> Conversation -> Handoff FOR UPDATE lock order with current reads."""
        member = await self.access(session, user, kb)
        locator = (
            await session.execute(
                select(HandoffRow.thread_id, HandoffRow.requester_id).where(
                    HandoffRow.case_id == case_id, HandoffRow.knowledge_base_id == kb
                )
            )
        ).first()
        if locator is None or (locator.requester_id != user and not member.can_handle):
            raise AppError("NOT_FOUND", "交接事项不存在或不可访问。", 404)
        conversation = await self.runtime.conversations._thread(
            session, session_owner(kb, locator.requester_id), locator.thread_id
        )
        case = await session.scalar(
            select(HandoffRow)
            .where(HandoffRow.case_id == case_id, HandoffRow.knowledge_base_id == kb)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if case is None:
            raise AppError("NOT_FOUND", "交接事项不存在或不可访问。", 404)
        return case, conversation, member

    async def listing(self, user: str, kb: str, after: str = "") -> dict[str, Any]:
        """Expose a paginated consented queue only to explicitly granted handlers."""
        async with self.metadata.session() as session:
            member = await self.access(session, user, kb)
            if not member.can_handle:
                raise AppError("FORBIDDEN", "需单独授予人工处理权限。", 403)
            rows = (await session.execute(select(HandoffRow, ConversationRow).join(ConversationRow, ConversationRow.thread_id == HandoffRow.thread_id).where(HandoffRow.knowledge_base_id == kb, HandoffRow.case_id > after, ConversationRow.status == "active").order_by(HandoffRow.case_id).limit(51))).all()
            return {"cases": [self.view(c, t) for c, t in rows[:50]], "next_cursor": rows[49][0].case_id if len(rows) > 50 else None}

    async def detail(self, user: str, kb: str, case_id: str, after: int = 0) -> dict[str, Any]:
        """Read only shared events, never the private conversation history."""
        async with self.metadata.session() as session:
            case, conversation, _ = await self.locked_case(session, user, kb, case_id)
            events = (await session.scalars(select(HandoffEventRow).where(HandoffEventRow.case_id == case_id, HandoffEventRow.version > after).order_by(HandoffEventRow.version).limit(101))).all()
            return self.view(case, conversation) | {"events": [{"event_id": e.event_id, "version": e.version, "actor_id": e.actor_id, "action": e.action, "content": e.content, "created_at": e.created_at.isoformat() + "Z"} for e in events[:100]], "next_cursor": events[99].version if len(events) > 100 else None}

    async def action(self, user: str, kb: str, case_id: str, body: HandoffAction) -> dict[str, Any]:
        """Apply one versioned, idempotent human command under the same DB lock."""
        async with self.metadata.session() as session:
            case, conversation, member = await self.locked_case(session, user, kb, case_id)
            if await self.replay(session, case, body, user):
                return self.view(case, conversation)
            if case.version != body.expected_version:
                raise AppError("HANDOFF_CHANGED", "事项已更新，请刷新后重试。", 409)
            requester = user == case.requester_id
            now = utcnow()
            next_status, next_control = validate_transition(conversation.control_mode, body.action)
            next_assignee = case.assignee_id
            next_lease = case.lease_until
            if body.action == "claim":
                if not member.can_handle:
                    raise AppError("HANDOFF_FORBIDDEN", "当前状态或权限不允许认领。", 409)
                old_member = await session.get(MemberRow, (kb, case.assignee_id)) if case.assignee_id else None
                if case.assignee_id != user and old_member and old_member.can_handle and case.lease_until and case.lease_until > now:
                    raise AppError("HANDOFF_CLAIMED", "事项仍由其他处理人持有。", 409)
                next_assignee, next_lease = user, now + timedelta(minutes=30)
            elif body.action in {"reply", "close"}:
                handler = member.can_handle and case.assignee_id == user and case.lease_until is not None and case.lease_until > now
                if body.action == "reply" and requester:
                    pass
                elif not handler or conversation.control_mode != "human":
                    raise AppError("HANDOFF_NOT_OWNED", "需先认领或续期，才能回复或结案。", 409)
                if not body.content:
                    raise AppError("EMPTY_MESSAGE", "回复或结案须填写内容。", 422)
                if handler:
                    next_lease = now + timedelta(minutes=30)
                if body.action == "close":
                    next_lease = None
            else:
                if not requester or case.status != "closed":
                    raise AppError("HANDOFF_FORBIDDEN", "仅提问者可在结案后重开或恢复AI。", 409)
                if body.action == "reopen":
                    next_assignee, next_lease = None, None
            cas = await session.execute(
                update(HandoffRow)
                .where(
                    HandoffRow.case_id == case.case_id,
                    HandoffRow.version == body.expected_version,
                )
                .values(
                    status=next_status,
                    assignee_id=next_assignee,
                    lease_until=next_lease,
                    version=body.expected_version + 1,
                    updated_at=now,
                )
                .execution_options(synchronize_session=False)
            )
            if not getattr(cas, "rowcount", 0):
                raise AppError("HANDOFF_CHANGED", "事项已更新，请刷新后重试。", 409)
            await session.refresh(case)
            conversation.control_mode = next_control
            conversation.updated_at = now
            self.record(session, case, body, user, body.action)
            return self.view(case, conversation)
