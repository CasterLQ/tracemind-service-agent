"""Management-only graph operations backed by SQL tasks and immutable snapshots."""

from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from retrieval_graph.contracts.graph_management import GraphBuildInput
from retrieval_graph.errors import AppError
from retrieval_graph.storage.graph_jobs import GraphJobs
from retrieval_graph.storage.graph_snapshots import GraphSnapshots


def register_graph_management(app, current_user, active_runtime):
    """Register bounded management routes on the knowledge API role."""
    router = APIRouter(prefix="/api/v2/knowledge-bases", tags=["图谱管理"])

    async def runtime(response: Response, value=Depends(active_runtime)):
        response.headers["Cache-Control"] = "no-store"
        return value

    @router.post("/{kb}/versions/{version}/graph-build-jobs", status_code=202)
    async def build(
        kb: str,
        version: str,
        body: GraphBuildInput,
        request: Request,
        response: Response,
        user: str = Depends(current_user),
        active=Depends(runtime),
        idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$"),
    ) -> dict[str, Any]:
        if not active.settings.processing_submissions_enabled:
            raise AppError("PROCESSING_MAINTENANCE", "离线任务提交处于维护窗口。", 503)
        if not active.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台处理未启用。", 409)
        await active.rate_limiter.check(user, "upload")
        task = await GraphJobs(active.metadata).submit_graph(
            user, kb, version, idempotency_key, body, trace_id=request.state.trace_id
        )
        response.headers["Location"] = (
            f"/api/v2/knowledge-bases/{kb}/jobs/{task['job_id']}"
        )
        return task

    @router.get("/{kb}/versions/{version}/graph")
    async def summary(
        kb: str,
        version: str,
        user: str = Depends(current_user),
        active=Depends(runtime),
    ) -> dict[str, Any]:
        return await GraphSnapshots(active.metadata).summary(user, kb, version)

    @router.get("/{kb}/versions/{version}/graph/entities")
    async def entities(
        kb: str,
        version: str,
        offset: int = Query(default=0, ge=0, le=100000),
        limit: int = Query(default=50, ge=1, le=100),
        entity_type: str | None = Query(default=None, max_length=32),
        model: str | None = Query(default=None, max_length=128),
        knowledge_version: str | None = Query(default=None, max_length=64),
        user: str = Depends(current_user),
        active=Depends(runtime),
    ) -> dict[str, Any]:
        return await GraphSnapshots(active.metadata).listing(
            user,
            kb,
            version,
            "entities",
            offset=offset,
            limit=limit,
            entity_type=entity_type,
            model=model,
            knowledge_version=knowledge_version,
        )

    @router.get("/{kb}/versions/{version}/graph/assertions")
    async def assertions(
        kb: str,
        version: str,
        offset: int = Query(default=0, ge=0, le=100000),
        limit: int = Query(default=50, ge=1, le=100),
        predicate: str | None = Query(default=None, max_length=32),
        model: str | None = Query(default=None, max_length=128),
        knowledge_version: str | None = Query(default=None, max_length=64),
        user: str = Depends(current_user),
        active=Depends(runtime),
    ) -> dict[str, Any]:
        return await GraphSnapshots(active.metadata).listing(
            user,
            kb,
            version,
            "assertions",
            offset=offset,
            limit=limit,
            predicate=predicate,
            model=model,
            knowledge_version=knowledge_version,
        )

    @router.get("/{kb}/versions/{version}/graph/quality-report")
    async def quality(
        kb: str,
        version: str,
        user: str = Depends(current_user),
        active=Depends(runtime),
    ) -> dict[str, Any]:
        return await GraphSnapshots(active.metadata).quality(user, kb, version)

    app.include_router(router)
