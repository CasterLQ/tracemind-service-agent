"""Expose bounded, source-grounded graph reads on the query API role."""

from typing import Any

from fastapi import APIRouter, Depends, Response

from retrieval_graph.contracts.graph_query import GraphEvidenceInput, GraphQueryInput
from retrieval_graph.storage.graph_reader import GraphReader


def register_graph_query(app, current_user, active_runtime):
    """Register explicit version/snapshot reads with fresh user authentication."""
    router = APIRouter(
        prefix="/api/knowledge-bases/{kb}/versions/{version}/graph",
        tags=["图谱关系查询"],
    )

    @router.post("/query")
    async def query(
        kb: str,
        version: str,
        body: GraphQueryInput,
        response: Response,
        user: str = Depends(current_user),
        active=Depends(active_runtime),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        await active.rate_limiter.check(user, "chat")
        return await GraphReader(active.metadata).query(user, kb, version, body)

    @router.post("/evidence")
    async def evidence(
        kb: str,
        version: str,
        body: GraphEvidenceInput,
        response: Response,
        user: str = Depends(current_user),
        active=Depends(active_runtime),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        await active.rate_limiter.check(user, "chat")
        return await GraphReader(active.metadata).evidence(user, kb, version, body)

    app.include_router(router)
