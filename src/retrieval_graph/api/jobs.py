"""Expose owned background upload state without granting broker access."""

from typing import Any, Callable

from fastapi import Depends, FastAPI

from retrieval_graph.errors import AppError


def register_jobs(app: FastAPI, current_user: Callable[..., Any], active_runtime: Callable[..., Any]) -> None:
    """Reuse authentication, byte limits and upload quota."""

    @app.get("/api/document-jobs")
    async def listing(user: str = Depends(current_user), runtime: Any = Depends(active_runtime)) -> dict[str, Any]:
        return {"enabled": runtime.settings.async_ingest_enabled, "jobs": [{**job, "can_retry": False} for job in await runtime.ingest_jobs.store.list_owned(user)] if runtime.settings.async_ingest_enabled else []}

    @app.post("/api/document-jobs", status_code=410)
    async def upload(user: str = Depends(current_user)) -> dict[str, Any]:
        raise AppError("KNOWLEDGE_BASE_REQUIRED", "个人后台上传已停用，请通过知识库上传原件、预览并构建。", 410)

    @app.get("/api/document-jobs/{job_id}")
    async def detail(job_id: str, user: str = Depends(current_user), runtime: Any = Depends(active_runtime)) -> dict[str, Any]:
        return {**await runtime.ingest_jobs.store.detail(user, job_id), "can_retry": False}

    @app.post("/api/document-jobs/{job_id}/retry", status_code=202)
    async def retry(job_id: str, user: str = Depends(current_user), runtime: Any = Depends(active_runtime)) -> dict[str, Any]:
        raise AppError("KNOWLEDGE_BASE_REQUIRED", "个人导入重试已停用，请将原件上传至知识库。", 410)
