"""Expose owned background upload state without granting broker access."""

from typing import Any, Callable

from fastapi import Depends, FastAPI, Form, UploadFile

from retrieval_graph.errors import AppError
from retrieval_graph.services import RagRuntime


def register_jobs(app: FastAPI, current_user: Callable[..., Any], active_runtime: Callable[..., RagRuntime]) -> None:
    """Reuse authentication, byte limits and upload quota."""

    @app.get("/api/document-jobs")
    async def listing(user: str = Depends(current_user), runtime: RagRuntime = Depends(active_runtime)) -> dict[str, Any]:
        return {"enabled": runtime.settings.async_ingest_enabled, "jobs": await runtime.ingest_jobs.store.list_owned(user) if runtime.settings.async_ingest_enabled else []}

    @app.post("/api/document-jobs", status_code=202)
    async def upload(file: UploadFile, knowledge_model: str | None = Form(default=None), knowledge_version: str | None = Form(default=None), user: str = Depends(current_user), runtime: RagRuntime = Depends(active_runtime)) -> dict[str, Any]:
        data = bytearray()
        try:
            await runtime.rate_limiter.check(user, "upload")
            while chunk := await file.read(256 * 1024):
                data.extend(chunk)
                if len(data) > runtime.settings.max_file_bytes:
                    raise AppError("FILE_TOO_LARGE", "文件超过大小限制。", 413)
            return await runtime.ingest_jobs.submit(user, file.filename or "", bytes(data), knowledge_model=knowledge_model, knowledge_version=knowledge_version)
        finally:
            await file.close()

    @app.get("/api/document-jobs/{job_id}")
    async def detail(job_id: str, user: str = Depends(current_user), runtime: RagRuntime = Depends(active_runtime)) -> dict[str, Any]:
        return await runtime.ingest_jobs.store.detail(user, job_id)

    @app.post("/api/document-jobs/{job_id}/retry", status_code=202)
    async def retry(job_id: str, user: str = Depends(current_user), runtime: RagRuntime = Depends(active_runtime)) -> dict[str, Any]:
        await runtime.rate_limiter.check(user, "upload")
        return await runtime.ingest_jobs.retry(user, job_id)
