"""Resolve business evidence only through current library membership."""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from retrieval_graph.knowledge_access import library_index as library_index


async def evidence_owner(session: AsyncSession, user: str, data: dict[str, Any]) -> str:
    """Retain old personal drafts, but never accept a client storage principal."""
    kb = data.get("knowledge_base_id")
    if not kb:
        return user
    return "kb:" + await library_index(session, user, kb, data["index_namespace"])
