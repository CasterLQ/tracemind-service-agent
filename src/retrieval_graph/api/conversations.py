"""Expose owned original messages and retryable conversation deletion."""

from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Query
from fastapi.responses import JSONResponse

from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.services import RagRuntime


def register_conversations(
    app: FastAPI,
    current_user: Callable[..., Any],
    active_runtime: Callable[..., RagRuntime],
) -> None:
    """Reuse existing server authentication dependencies."""
    router = APIRouter(prefix="/api/conversations")

    @router.get("")
    async def conversations(
        after: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
        limit: int = Query(default=50, ge=1, le=100),
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        return await active.conversations.list_threads(user, after=after, limit=limit)

    @router.get("/{thread_id}/messages")
    async def messages(
        thread_id: str,
        after: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=100),
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        return await active.conversations.list_messages(
            user, thread_id, after=after, limit=limit
        )

    @router.delete("/{thread_id}")
    async def delete(
        thread_id: str,
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> JSONResponse:
        result = await ConversationService(active).delete(user, thread_id)
        return JSONResponse(result, 202 if result["status"] == "deleting" else 200)

    app.include_router(router)
