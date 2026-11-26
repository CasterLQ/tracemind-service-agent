"""Expose scoped business reads and existing knowledge tools to the support graph."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_identity import index_scope, session_owner
from retrieval_graph.support.knowledge import evidence_owner
from retrieval_graph.support.schemas import DeviceArguments, TicketArguments
from retrieval_graph.support.service import SupportService
from retrieval_graph.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from retrieval_graph.online.query import QueryService


class SupportTools:
    """Validate each allowed operation before injecting the authenticated owner."""

    def __init__(self, runtime: QueryService, binding: dict[str, Any] | None = None) -> None:
        """Reuse runtime connections and retrieval permissions."""
        self.runtime, self.service = runtime, SupportService(runtime.metadata)
        self.binding = binding or {}

    async def execute(
        self, user: str, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Return separate business projections and authoritative document evidence."""
        if name in {"get_device", "get_device_history"}:
            args = DeviceArguments.model_validate(arguments)
            value = (
                await self.service.device(user, args.asset_code)
                if name == "get_device"
                else await self.service.history(user, args.asset_code)
            )
            return {"kind": name, "value": value}
        if name == "get_ticket_status":
            ticket = TicketArguments.model_validate(arguments)
            return {
                "kind": name,
                "value": await self.service.ticket(user, ticket.ticket_id),
            }
        if not self.binding.get("knowledge_base_id"):
            raise AppError("KNOWLEDGE_BASE_REQUIRED", "请重新发起并选择知识库。", 409)
        async with self.runtime.metadata.session() as session:
            owner = await evidence_owner(session, user, self.binding)
        normalized = ToolRegistry.normalize(name, arguments)
        kb = self.binding["knowledge_base_id"]
        token = index_scope.set((kb, owner.removeprefix("kb:")))
        try:
            result = await ToolRegistry(self.runtime, "dense").execute(
                name, normalized, user=session_owner(kb, user)
            )
        finally:
            index_scope.reset(token)
        async with self.runtime.metadata.session() as session:
            await evidence_owner(session, user, self.binding)
        return {
            "kind": name,
            "documents": [
                {
                    "chunk_id": doc.metadata["chunk_id"],
                    "document_id": doc.metadata["document_id"],
                    "generation": doc.metadata["generation"],
                    "filename": doc.metadata["filename"],
                    "section_path": doc.metadata.get("section_path", []),
                    "chunking_strategy": doc.metadata.get("chunking_strategy", "chars"),
                    "chunking_version": doc.metadata.get("chunking_version"),
                    "knowledge_model": doc.metadata.get("knowledge_model"),
                    "knowledge_version": doc.metadata.get("knowledge_version"),
                    "text": doc.page_content[:4000],
                }
                for doc in result.documents[:5]
            ],
        }
