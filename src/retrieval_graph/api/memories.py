"""Expose authenticated opt-in memory controls using server-owned identity."""

from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Query
from pydantic import BaseModel, ConfigDict, StrictBool

from retrieval_graph.services import RagRuntime


class MemorySettingsInput(BaseModel):
    """Allow only an explicit user consent boolean."""

    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def register_memories(
    app: FastAPI,
    current_user: Callable[..., Any],
    active_runtime: Callable[..., RagRuntime],
) -> None:
    """Reuse the existing auth and runtime dependencies."""
    router = APIRouter(prefix="/api/memories")

    @router.get("/settings")
    async def settings(
        user: str = Depends(current_user), active: RagRuntime = Depends(active_runtime)
    ) -> dict[str, Any]:
        return await active.memories.get_settings(user)

    @router.put("/settings")
    async def configure(
        body: MemorySettingsInput,
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        return await active.memories.set_enabled(user, body.enabled)

    @router.get("")
    async def memories(
        after: str | None = Query(default=None, pattern=r"^[a-f0-9]{32}$"),
        limit: int = Query(default=50, ge=1, le=100),
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, Any]:
        return await active.memories.list_memories(user, after, limit)

    @router.delete("/{memory_id}")
    async def delete(
        memory_id: str,
        user: str = Depends(current_user),
        active: RagRuntime = Depends(active_runtime),
    ) -> dict[str, str]:
        return await active.memories.delete(user, memory_id)

    app.include_router(router)
