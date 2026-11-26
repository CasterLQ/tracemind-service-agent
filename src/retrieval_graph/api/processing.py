"""Expose durable asynchronous work with fresh authorization on every read."""

from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from retrieval_graph.errors import AppError
from retrieval_graph.storage.graph_jobs import GraphJobs


class ProcessingBuildInput(BaseModel):
    """Bind construction to a completed immutable preview task."""

    model_config = ConfigDict(extra="forbid")
    preview_job_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def preview_view(payload, source_id):
    """Project at most twenty chunks across a potentially much larger artifact."""
    sources = []
    remaining = 20
    for source in payload["sources"]:
        view = {key: value for key, value in source.items() if key != "prepared_chunks"}
        view["chunks"] = view["chunks"][:remaining]
        remaining -= len(view["chunks"])
        sources.append(view)
    if source_id:
        return sources[0] | {"preview_hash": payload["preview_hash"]}
    return {"preview_hash": payload["preview_hash"], "sources": sources}


def register_processing(app, current_user, active_runtime):
    """Only submit/read SQL state here; processing belongs to the Worker."""
    router = APIRouter(prefix="/api/v2/knowledge-bases", tags=["异步离线任务"])

    async def store(response: Response, runtime=Depends(active_runtime)):
        response.headers["Cache-Control"] = "no-store"
        return GraphJobs(runtime.metadata)

    async def submit(kb, kind, key, request, response, jobs, user, **inputs):
        settings = jobs.metadata.settings
        if not settings.processing_submissions_enabled:
            raise AppError("PROCESSING_MAINTENANCE", "离线任务提交处于维护窗口。", 503)
        if not settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台处理未启用。", 409)
        await request.app.state.runtime.rate_limiter.check(user, "chat" if kind == "check" else "upload")
        task = await jobs.submit(user, kb, kind, key, trace_id=request.state.trace_id, **inputs)
        response.headers["Location"] = f"/api/v2/knowledge-bases/{kb}/jobs/{task['job_id']}"
        return task

    @router.post("/{kb}/sources/{source}/preview-jobs", status_code=202)
    async def source_preview(kb: str, source: str, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store), idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$")) -> dict[str, Any]:
        return await submit(kb, "preview", idempotency_key, request, response, jobs, user, source_id=source)

    @router.post("/{kb}/sources/{source}/build-jobs", status_code=202)
    async def source_build(kb: str, source: str, body: ProcessingBuildInput, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store), idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$")) -> dict[str, Any]:
        return await submit(kb, "build", idempotency_key, request, response, jobs, user, source_id=source, preview_job_id=body.preview_job_id)

    @router.post("/{kb}/versions/{version}/preview-jobs", status_code=202)
    async def version_preview(kb: str, version: str, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store), idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$")) -> dict[str, Any]:
        return await submit(kb, "preview", idempotency_key, request, response, jobs, user, version_id=version)

    @router.post("/{kb}/versions/{version}/build-jobs", status_code=202)
    async def version_build(kb: str, version: str, body: ProcessingBuildInput, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store), idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$")) -> dict[str, Any]:
        return await submit(kb, "build", idempotency_key, request, response, jobs, user, version_id=version, preview_job_id=body.preview_job_id)

    @router.post("/{kb}/versions/{version}/check-jobs", status_code=202)
    async def version_check(kb: str, version: str, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store), idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$")) -> dict[str, Any]:
        return await submit(kb, "check", idempotency_key, request, response, jobs, user, version_id=version)

    @router.get("/{kb}/jobs")
    async def listing(kb: str, user: str = Depends(current_user), jobs=Depends(store)) -> dict[str, Any]:
        return {"jobs": await jobs.listing(user, kb)}

    @router.get("/{kb}/jobs/{job}")
    async def detail(kb: str, job: str, user: str = Depends(current_user), jobs=Depends(store)) -> dict[str, Any]:
        return await jobs.detail(user, kb, job)

    @router.get("/{kb}/jobs/{job}/result")
    async def result(kb: str, job: str, user: str = Depends(current_user), jobs=Depends(store)) -> dict[str, Any]:
        task = await jobs.detail(user, kb, job)
        payload = await jobs.result(user, kb, job)
        return preview_view(payload, task["source_id"]) if task["kind"] == "preview" else payload

    @router.post("/{kb}/jobs/{job}/retry", status_code=202)
    async def retry(kb: str, job: str, request: Request, response: Response, user: str = Depends(current_user), jobs=Depends(store)) -> dict[str, Any]:
        if not jobs.metadata.settings.processing_submissions_enabled:
            raise AppError("PROCESSING_MAINTENANCE", "离线任务提交处于维护窗口。", 503)
        if not jobs.metadata.settings.async_ingest_enabled:
            raise AppError("ASYNC_INGEST_DISABLED", "后台处理未启用。", 409)
        state = await jobs.detail(user, kb, job)
        await request.app.state.runtime.rate_limiter.check(user, "chat" if state["kind"] == "check" else "upload")
        task = await jobs.retry(user, kb, job)
        response.headers["Location"] = f"/api/v2/knowledge-bases/{kb}/jobs/{job}"
        return task

    app.include_router(router)
    from retrieval_graph.api.graph_management import register_graph_management
    register_graph_management(app, current_user, active_runtime)
