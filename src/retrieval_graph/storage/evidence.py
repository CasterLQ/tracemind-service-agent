"""Read owned historical summaries and revalidate only actually cited chunks."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import knowledge_owner
from retrieval_graph.schemas.models import ChatResponse
from retrieval_graph.storage.models import (
    ChunkRow,
    ConversationRow,
    DocumentRow,
    MemoryRow,
    MemorySettingsRow,
    TurnRow,
    utcnow,
)
from retrieval_graph.storage.sql import MetadataStore


def public_summary(response: ChatResponse) -> dict[str, Any]:
    """Bound scalar/list fields rather than exporting nested response dictionaries."""

    def strings(value: object) -> list[str]:
        return (
            [v[:128] for v in value[:16] if isinstance(v, str)]
            if isinstance(value, list)
            else []
        )

    mode = response.retrieval.get("requested_mode")
    status = response.memory.get("status")
    return {
        "trace_id": response.trace_id[:128],
        "tokens_in": response.tokens_in,
        "tokens_out": response.tokens_out,
        "reason": response.reason[:128] if response.reason else None,
        "outcome": response.outcome,
        "agent_steps": response.agent_steps,
        "retrieval": {
            "requested_mode": mode[:32] if isinstance(mode, str) else None,
            "effective_modes": strings(response.retrieval.get("effective_modes")),
            "fallback_reasons": strings(response.retrieval.get("fallback_reasons")),
            **({"graph_context_paths": response.retrieval["graph_context_paths"]}
               if type(response.retrieval.get("graph_context_paths")) is int and 0 <= response.retrieval["graph_context_paths"] <= 100 else {}),
        },
        "memory": {"status": status[:32] if isinstance(status, str) else None},
    }


class EvidenceStore:
    """Use short read-only transactions with no claims, leases or checkpoint reads."""

    def __init__(self, metadata: MetadataStore) -> None:
        """Reuse the existing SQL lifecycle and embedding configuration."""
        self.metadata = metadata

    async def _turn(
        self, session: AsyncSession, user: str, thread: str, turn: str
    ) -> TurnRow:
        row = await session.scalar(
            select(TurnRow)
            .join(ConversationRow)
            .where(
                ConversationRow.user_id == user,
                ConversationRow.status == "active",
                ConversationRow.thread_id == thread,
                TurnRow.user_id == user,
                TurnRow.thread_id == thread,
                TurnRow.turn_id == turn,
                TurnRow.status != "deleted",
            )
        )
        if row is None:
            raise AppError("NOT_FOUND", "轮次不存在或不可访问。", 404)
        return row

    async def _chunks(
        self, session: AsyncSession, user: str, row: TurnRow, response: ChatResponse
    ) -> dict[str, ChunkRow]:
        citations = {c.chunk_id: c for c in response.citations[:50]}
        if not citations:
            return {}
        versions = {v["chunk_id"]: v["generation"] for v in row.evidence_versions}
        chunks = (
            await session.scalars(
                select(ChunkRow)
                .join(DocumentRow)
                .where(
                    ChunkRow.user_id == knowledge_owner(user),
                    DocumentRow.user_id == knowledge_owner(user),
                    DocumentRow.status == "ready",
                    ChunkRow.generation == DocumentRow.generation,
                    DocumentRow.embedding_version
                    == self.metadata.settings.embedding_version,
                    ChunkRow.embedding_model_version
                    == self.metadata.settings.embedding_version,
                    ChunkRow.chunk_id.in_(list(citations)),
                )
            )
        ).all()
        return {
            c.chunk_id: c
            for c in chunks
            if versions.get(c.chunk_id) == c.generation
            and citations[c.chunk_id].document_id == c.document_id
        }

    async def _memory_state(self, session: AsyncSession, row: TurnRow) -> str:
        if not row.memory_active:
            return "disabled"
        settings = await session.get(MemorySettingsRow, row.user_id)
        if (
            not self.metadata.settings.memory_enabled
            or settings is None
            or not settings.enabled
            or settings.version != row.memory_version
        ):
            return "changed"
        if row.memory_refs:
            # Read only IDs, revisions and validity, never remembered values or excerpts.
            refs = (
                await session.execute(
                    select(MemoryRow.memory_id, MemoryRow.revision).where(
                        MemoryRow.user_id == row.user_id,
                        MemoryRow.memory_id.in_(
                            [r["memory_id"] for r in row.memory_refs]
                        ),
                        MemoryRow.status == "active",
                        (MemoryRow.expires_at.is_(None))
                        | (MemoryRow.expires_at > utcnow()),
                    )
                )
            ).all()
            known = set(refs)
            if any(
                (r["memory_id"], r["revision"]) not in known for r in row.memory_refs
            ):
                return "changed"
        return "current"

    async def detail(self, user: str, thread: str, turn: str) -> dict[str, Any]:
        """Project a bounded public card; invalid sources never expose cached text."""
        async with self.metadata.session() as session:
            row = await self._turn(session, user, thread, turn)
            result: dict[str, Any] = {
                "thread_id": thread,
                "turn_id": turn,
                "status": row.status,
                "historical": True,
                "summary": None,
                "citations": [],
                "memory_state": "disabled",
            }
            if row.status != "completed" or row.response is None:
                return result
            response = ChatResponse.model_validate(row.response)
            chunks = await self._chunks(session, user, row, response)
            result["summary"] = public_summary(response)
            result["memory_state"] = await self._memory_state(session, row)
            for citation in response.citations[:50]:
                current = chunks.get(citation.chunk_id)
                item = citation.model_dump(exclude={"snippet"})
                item["source_status"] = "current" if current is not None else "stale"
                if current is not None:
                    item["snippet"] = current.text[:600]
                result["citations"].append(item)
            return result

    async def citation(
        self, user: str, thread: str, turn: str, chunk: str
    ) -> dict[str, Any]:
        """Return one current full extracted block only if this turn actually used it."""
        async with self.metadata.session() as session:
            row = await self._turn(session, user, thread, turn)
            if row.status != "completed" or row.response is None:
                raise AppError("NOT_FOUND", "引用不存在或不可访问。", 404)
            response = ChatResponse.model_validate(row.response)
            if chunk not in {c.chunk_id for c in response.citations[:50]}:
                raise AppError("NOT_FOUND", "引用不存在或不可访问。", 404)
            current = (await self._chunks(session, user, row, response)).get(chunk)
            if current is None:
                raise AppError(
                    "CITATION_STALE", "该回答的来源已删除、换代或不再有效。", 409
                )
            if len(current.text) > 8000:
                raise AppError("EVIDENCE_LIMIT", "文本块超过当前读取上限。", 413)
            return {
                "thread_id": thread,
                "turn_id": turn,
                "chunk_id": current.chunk_id,
                "document_id": current.document_id,
                "filename": current.info["filename"],
                "section_path": current.info.get("section_path", []),
                "chunking_strategy": current.info.get("chunking_strategy", "chars"),
                "chunking_version": current.info.get("chunking_version"),
                "knowledge_model": current.info.get("knowledge_model"),
                "knowledge_version": current.info.get("knowledge_version"),
                "page_number": current.page_number,
                "chunk_index": current.chunk_index,
                "text": current.text,
                "source_status": "current",
            }
