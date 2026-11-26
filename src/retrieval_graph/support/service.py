"""Enforce owned records, durable budgets and exactly-once local ticket creation."""

import hashlib
import json
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError

from retrieval_graph.errors import AppError
from retrieval_graph.storage.models import ChunkRow, DocumentRow, utcnow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.support.knowledge import evidence_owner, library_index
from retrieval_graph.support.models import (
    ActionRow,
    DeviceRow,
    EventRow,
    RunRow,
    TicketRow,
)


def digest(value: Any) -> str:
    """Bind immutable request and action payloads."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def public(row: Any) -> dict[str, Any]:
    """Project scalar columns only, without credentials."""
    return {
        c.name: getattr(row, c.name).isoformat() + "Z"
        if hasattr(getattr(row, c.name), "isoformat")
        else getattr(row, c.name)
        for c in row.__table__.columns
        if c.name not in {"user_id", "request_hash", "request_key", "lease_until"}
    }


class SupportService:
    """Keep authorization and business mutations outside model execution."""

    def __init__(self, metadata: MetadataStore) -> None:
        """Reuse the configured SQL lifecycle."""
        self.metadata = metadata

    async def owned(
        self, session: Any, model: Any, user: str, key: str, *, lock: bool = False
    ) -> Any:
        """Hide the existence of another user's record."""
        stmt = select(model).where(
            list(model.__table__.primary_key)[0] == key, model.user_id == user
        )
        if lock and model in (RunRow, ActionRow):
            snapshot = await session.scalar(stmt)
            if snapshot is not None:
                binding = snapshot.data if model is RunRow else snapshot.payload
                if binding.get("knowledge_base_id"):
                    await evidence_owner(session, user, binding)
            stmt = stmt.execution_options(populate_existing=True)
        row = await session.scalar(stmt.with_for_update() if lock else stmt)
        if row is None:
            raise AppError("NOT_FOUND", "业务记录不存在或不可访问。", 404)
        return row

    async def seed(self, user: str) -> dict[str, Any]:
        """Create one explicitly synthetic device without overwriting existing facts."""
        async with self.metadata.session() as session:
            row = await session.scalar(
                select(DeviceRow).where(
                    DeviceRow.user_id == user, DeviceRow.asset_code == "A102"
                )
            )
            if row is None:
                row = DeviceRow(
                    device_id=uuid4().hex,
                    user_id=user,
                    asset_code="A102",
                    model="TracePump-Demo",
                    knowledge_version="demo-v1",
                    synthetic=True,
                )
                session.add(row)
                await session.flush()
            if row.synthetic and row.model == "TracePump-Demo" and row.knowledge_version is None:
                row.knowledge_version = "demo-v1"
            return public(row)

    async def device(self, user: str, asset_code: str) -> dict[str, Any]:
        """Query an owned asset and attach observation time."""
        async with self.metadata.session() as session:
            row = await session.scalar(
                select(DeviceRow).where(
                    DeviceRow.user_id == user, DeviceRow.asset_code == asset_code
                )
            )
            if row is None:
                raise AppError("NOT_FOUND", "未找到可访问的设备，请核对设备编号。", 404)
            return {**public(row), "queried_at": utcnow().isoformat() + "Z"}

    async def history(self, user: str, asset_code: str) -> list[dict[str, Any]]:
        """Read at most ten actual tickets for this device."""
        device = await self.device(user, asset_code)
        async with self.metadata.session() as session:
            rows = await session.scalars(
                select(TicketRow)
                .where(
                    TicketRow.user_id == user,
                    TicketRow.device_id == device["device_id"],
                )
                .order_by(TicketRow.created_at.desc())
                .limit(10)
            )
            return [public(row) for row in rows]

    async def ticket(self, user: str, ticket_id: str) -> dict[str, Any]:
        """Return the database execution receipt."""
        async with self.metadata.session() as session:
            return public(await self.owned(session, TicketRow, user, ticket_id))

    async def start(
        self, user: str, key: str, message: str, asset: str | None, knowledge_base_id: str | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Bind each request key to one immutable input."""
        signature = digest([message, asset, knowledge_base_id]) if knowledge_base_id else digest([message, asset])

        async def existing() -> dict[str, Any] | None:
            async with self.metadata.session() as session:
                row = await session.scalar(
                    select(RunRow).where(
                        RunRow.user_id == user, RunRow.request_key == key
                    )
                )
                if row and row.request_hash != signature:
                    raise AppError(
                        "IDEMPOTENCY_CONFLICT", "相同请求键的内容已改变。", 409
                    )
                if row:
                    await evidence_owner(session, user, row.data)
                return public(row) if row else None

        prior = await existing()
        if prior:
            return prior, False
        try:
            async with self.metadata.session() as session:
                binding = {}
                if knowledge_base_id:
                    binding = {"knowledge_base_id": knowledge_base_id, "index_namespace": await library_index(session, user, knowledge_base_id)}
                row = RunRow(
                    run_id=uuid4().hex,
                    user_id=user,
                    request_key=key,
                    request_hash=signature,
                    message=message,
                    asset_code=asset,
                    data=binding,
                )
                session.add(row)
                await session.flush()
                result = public(row)
            return result, True
        except IntegrityError:
            prior = await existing()
            if prior is None:
                raise
            return prior, False

    async def run(
        self, user: str, run_id: str, *, internal: bool = False
    ) -> dict[str, Any]:
        """Read without executing another model call."""
        async with self.metadata.session() as session:
            row = await self.owned(session, RunRow, user, run_id)
            await evidence_owner(session, user, row.data)
            result = public(row)
            if (
                row.status == "running"
                and row.lease_until
                and row.lease_until < utcnow()
            ):
                result["status"] = "interrupted"
            action = await session.scalar(
                select(ActionRow).where(
                    ActionRow.run_id == run_id, ActionRow.user_id == user
                )
            )
            result["action"] = public(action) if action else None
            if not internal:
                result["data"] = json.loads(json.dumps(result["data"]))
                for observation in result["data"].get("observations", []):
                    for document in observation.get("documents", []):
                        document.pop("text", None)
            return result

    async def set_state(
        self, user: str, run_id: str, status: str, data: dict[str, Any]
    ) -> None:
        """Persist model projections without resetting cumulative budgets."""
        async with self.metadata.session() as session:
            row = await self.owned(session, RunRow, user, run_id, lock=True)
            binding = {key: row.data[key] for key in ("knowledge_base_id", "index_namespace") if key in row.data}
            row.status, row.data = status, {**data, **binding}

    async def claim(
        self, user: str, run_id: str, asset: str | None = None, message: str = ""
    ) -> bool:
        """Allow a single executor; replies cannot restart completed actions."""
        async with self.metadata.session() as session:
            row = await self.owned(session, RunRow, user, run_id, lock=True)
            if row.status not in {"pending", "needs_input"}:
                return False
            if row.status == "needs_input":
                if not (asset or message) or row.replies >= 2:
                    raise AppError("REPLY_LIMIT", "请补充缺失信息，最多补充两次。", 409)
                if asset:
                    row.asset_code = asset
                row.message += "\n补充：" + message
                row.replies += 1
            row.status, row.lease_until = "running", utcnow() + timedelta(seconds=125)
            return True

    async def wait_for_device(self, user: str, run_id: str) -> None:
        """Ask for an identifier instead of inventing equipment."""
        await self.set_state(
            user,
            run_id,
            "needs_input",
            {"answer": "请提供有权限的设备编号，例如演示设备A102。"},
        )

    async def recent(self, user: str) -> list[dict[str, Any]]:
        """Restore recent owned runs after a page reload without model execution."""
        async with self.metadata.session() as session:
            rows = await session.scalars(
                select(RunRow)
                .where(RunRow.user_id == user)
                .order_by(RunRow.created_at.desc())
                .limit(20)
            )
            return [
                {
                    "run_id": row.run_id,
                    "status": row.status,
                    "message": row.message[:100],
                }
                for row in rows
            ]

    async def reserve(self, user: str, run_id: str, kind: str) -> None:
        """Atomically reserve every attempted call before external execution."""
        field, limit = {
            "chat": ("chat_attempts", 8),
            "embedding": ("embedding_attempts", 3),
            "tool": ("tool_calls", 6),
        }[kind]
        column = getattr(RunRow, field)
        async with self.metadata.session() as session:
            result = await session.execute(
                update(RunRow)
                .where(
                    RunRow.run_id == run_id,
                    RunRow.user_id == user,
                    RunRow.status == "running",
                    column < limit,
                )
                .values({field: column + 1})
            )
            if cast(CursorResult[Any], result).rowcount != 1:
                raise AppError(
                    "SUPPORT_BUDGET", "业务运行预算已耗尽或运行已结束。", 409
                )

    async def prepare(
        self,
        user: str,
        run_id: str,
        summary: str,
        citations: list[dict[str, Any]],
        facts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Freeze a proposal; never create the actual service ticket here."""
        async with self.metadata.session() as session:
            run = await self.owned(session, RunRow, user, run_id, lock=True)
            if run.status != "running":
                raise AppError("RUN_STATE", "运行状态不允许生成草稿。", 409)
            device = await session.scalar(
                select(DeviceRow).where(
                    DeviceRow.user_id == user, DeviceRow.asset_code == run.asset_code
                )
            )
            if device is None:
                raise AppError("NOT_FOUND", "设备不可访问。", 404)
            for fact in facts:
                snapshot = fact.get("value", {})
                if fact.get("kind") == "get_device" and (
                    snapshot.get("device_id") != device.device_id
                    or snapshot.get("revision") != device.revision
                ):
                    raise AppError(
                        "ACTION_STALE", "查询后的设备记录已变化，请重新发起。", 409
                    )
            await evidence_owner(session, user, run.data)
            binding = {key: run.data[key] for key in ("knowledge_base_id", "index_namespace") if key in run.data}
            payload = {
                **binding,                "asset_code": device.asset_code,
                "model": device.model,
                "knowledge_version": device.knowledge_version,
                "summary": summary,
                "citations": citations,
                "business_facts": facts,
            }
            action = ActionRow(
                action_id=uuid4().hex,
                user_id=user,
                run_id=run_id,
                device_id=device.device_id,
                device_revision=device.revision,
                payload=payload,
                payload_hash=digest(payload),
                expires_at=utcnow() + timedelta(minutes=15),
            )
            session.add(action)
            run.status, run.data = (
                "awaiting_confirmation",
                {**binding, "answer": summary, "citations": citations, "business_facts": facts},
            )
            await session.flush()
            return public(action)

    def audit(self, session: Any, user: str, action: str, kind: str) -> None:
        """Write the audit event in the same transaction as the mutation."""
        session.add(
            EventRow(event_id=uuid4().hex, user_id=user, action_id=action, kind=kind)
        )

    async def confirm(self, user: str, action_id: str) -> dict[str, Any]:
        """Create a ticket once under an owned action row lock."""
        async with self.metadata.session() as session:
            action = await self.owned(session, ActionRow, user, action_id, lock=True)
            owner = await evidence_owner(session, user, action.payload)
            if action.status == "executed":
                return public(
                    await self.owned(session, TicketRow, user, action.ticket_id)
                )
            if (
                action.status != "pending"
                or action.expires_at < utcnow()
                or digest(action.payload) != action.payload_hash
            ):
                raise AppError(
                    "ACTION_STALE", "草稿已取消、过期或变化，请重新生成。", 409
                )
            device = await self.owned(
                session, DeviceRow, user, action.device_id, lock=True
            )
            if device.revision != action.device_revision or device.status != "active" or action.payload.get("knowledge_version") != device.knowledge_version:
                raise AppError("ACTION_STALE", "设备记录已变化，请重新生成草稿。", 409)
            for ref in action.payload["citations"]:
                chunk = await session.scalar(
                    select(ChunkRow)
                    .where(
                        ChunkRow.chunk_id == ref["chunk_id"], ChunkRow.user_id == owner
                    )
                    .with_for_update()
                )
                doc = await session.scalar(
                    select(DocumentRow)
                    .where(
                        DocumentRow.document_id == ref["document_id"],
                        DocumentRow.user_id == owner,
                    )
                    .with_for_update()
                )
                if doc is not None and (doc.knowledge_model != device.model or doc.knowledge_version != device.knowledge_version or device.knowledge_version is None):
                    raise AppError("ACTION_STALE", "资料适用型号或版本与设备不匹配，请重新准备。", 409)
                if (
                    not chunk
                    or not doc
                    or chunk.document_id != doc.document_id
                    or doc.status != "ready"
                    or chunk.generation != ref["generation"]
                    or doc.generation != ref["generation"]
                    or doc.embedding_version != self.metadata.settings.embedding_version
                    or chunk.embedding_model_version
                    != self.metadata.settings.embedding_version
                ):
                    raise AppError(
                        "ACTION_STALE", "引用来源已失效，请重新生成草稿。", 409
                    )
            ticket = TicketRow(
                ticket_id=uuid4().hex,
                user_id=user,
                action_id=action_id,
                device_id=device.device_id,
                summary=action.payload["summary"],
                status="open",
            )
            session.add(ticket)
            action.status, action.ticket_id = "executed", ticket.ticket_id
            run = await self.owned(session, RunRow, user, action.run_id, lock=True)
            run.status = "completed"
            self.audit(session, user, action_id, "ticket_created")
            await session.flush()
            return public(ticket)

    async def cancel(self, user: str, action_id: str) -> dict[str, Any]:
        """Cancel only an unexecuted action."""
        async with self.metadata.session() as session:
            action = await self.owned(session, ActionRow, user, action_id, lock=True)
            await evidence_owner(session, user, action.payload)
            if action.status == "executed":
                raise AppError("ACTION_EXECUTED", "工单已经创建，不能取消原草稿。", 409)
            action.status = "cancelled"
            run = await self.owned(session, RunRow, user, action.run_id, lock=True)
            run.status = "cancelled"
            self.audit(session, user, action_id, "cancelled")
            return public(action)
