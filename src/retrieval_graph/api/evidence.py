"""Expose authenticated read-only historical cards and cited source blocks."""

from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Response

from retrieval_graph.services import RagRuntime
from retrieval_graph.storage.evidence import EvidenceStore


def register_evidence(
    app: FastAPI,
    current_user: Callable[..., Any],
    active_runtime: Callable[..., RagRuntime],
) -> None:
    """Keep authentication and ownership consistent with existing conversation APIs."""
    router = APIRouter(prefix="/api/conversations/{thread_id}/turns/{turn_id}")

    @router.get("")
    async def detail(
        thread_id: str,
        turn_id: str,
        response: Response,
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return await EvidenceStore(active.metadata).detail(user, thread_id, turn_id)

    @router.get("/citations/{chunk_id}")
    async def citation(
        thread_id: str,
        turn_id: str,
        chunk_id: str,
        response: Response,
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return await EvidenceStore(active.metadata).citation(
            user, thread_id, turn_id, chunk_id
        )

    app.include_router(router)
