"""Expose authenticated knowledge construction and private member conversations."""

from typing import Any, AsyncIterator, Callable
from urllib.parse import quote
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy import select

from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.handoff_service import (
    HandlerInput,
    HandoffAction,
    HandoffInput,
    HandoffService,
    decision,
)
from retrieval_graph.knowledge_identity import session_owner
from retrieval_graph.knowledge_service import (
    BuildInput,
    KnowledgeService,
    LibraryInput,
    MemberInput,
    library_view,
)
from retrieval_graph.schemas.models import ChatRequest
from retrieval_graph.storage.accounts import AuditRow
from retrieval_graph.storage.evidence import EvidenceStore
from retrieval_graph.storage.models import TurnRow
from retrieval_graph.storage.versions import VersionRow
from retrieval_graph.version_service import (
    FeedbackInput,
    PublishInput,
    ResolutionInput,
    ReviewInput,
    SolutionInput,
    VersionInput,
    VersionService,
)


def register_knowledge(app: FastAPI, current_user: Callable[..., Any], active_runtime: Callable[..., Any]) -> None:
    """Authorize every route using server identity and current library membership."""
    router = APIRouter(prefix="/api/knowledge-bases", tags=["知识库"])

    async def service(response: Response, request: Request, user: str = Depends(current_user), runtime: Any = Depends(active_runtime)) -> AsyncIterator[KnowledgeService]:
        response.headers["Cache-Control"] = "no-store"
        svc = KnowledgeService(runtime)
        kb, thread = request.path_params.get("kb"), request.path_params.get("thread")
        if kb and thread:
            async with VersionService(svc).scope(user,kb,thread):
                yield svc
        else:
            yield svc

    @router.get("")
    async def listing(user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return {"knowledge_bases": await svc.listing(user)}

    @router.post("", status_code=201)
    async def create(body: LibraryInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await svc.create(user, body)

    @router.get("/{kb}")
    async def detail(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        async with svc.metadata.uow() as session:
            row, role = await svc.access(session, user, kb)
            return library_view(row, role)

    @router.delete("/{kb}", status_code=204)
    async def remove(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> None:
        await svc.remove(user, kb)

    @router.get("/{kb}/members")
    async def members(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return {"members": await svc.members(user, kb)}

    @router.put("/{kb}/members")
    async def member(kb: str, body: MemberInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, str]:
        await svc.member(user, kb, body.user_id, body.role)
        return {"status": "saved"}

    @router.delete("/{kb}/members/{target}", status_code=204)
    async def revoke(kb: str, target: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> None:
        await svc.member(user, kb, target, None)

    @router.get("/{kb}/sources")
    async def sources(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return {"sources": await svc.sources(user, kb), "async_ingest_enabled": svc.runtime.settings.async_ingest_enabled}

    @router.post("/{kb}/sources", status_code=201)
    async def upload(kb: str, file: UploadFile, knowledge_model: str | None = Form(default=None), knowledge_version: str | None = Form(default=None), user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        try:
            await svc.authorize(user, kb, "write")
            await svc.runtime.rate_limiter.check(user, "upload")
            data = await file.read(svc.runtime.settings.max_file_bytes + 1)
            return await svc.upload(user, kb, file.filename or "", data, knowledge_model, knowledge_version)
        finally:
            await file.close()

    @router.get("/{kb}/sources/{source}/original")
    async def original(kb: str, source: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> Response:
        row = await svc.source(user, kb, source)
        return Response(row.content, media_type="application/octet-stream", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": "attachment; filename*=UTF-8''" + quote(row.filename, safe="")})

    @router.post("/{kb}/sources/{source}/preview")
    async def preview(kb: str, source: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2预览任务接口。", 410)
        await svc.runtime.rate_limiter.check(user, "upload")
        return await svc.preview(user, kb, source)

    @router.post("/{kb}/sources/{source}/build", status_code=202)
    async def build(kb: str, source: str, body: BuildInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2构建任务接口。", 410)
        await svc.runtime.rate_limiter.check(user, "upload")
        return await svc.build(user, kb, source, body.preview_hash)

    @router.post("/{kb}/jobs/{job}/retry", status_code=202)
    async def retry(kb: str, job: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2任务重试接口。", 410)
        async with svc.metadata.uow() as session:
            await svc.access(session, user, kb, "write", lock=True)
            if await session.scalar(select(VersionRow.version_id).where(VersionRow.knowledge_base_id == kb).limit(1)):
                raise AppError("VERSION_WORKFLOW_REQUIRED","请从版本界面重试构建。",409)
            return await svc.runtime.ingest_jobs.retry("kb:" + kb, job)

    @router.delete("/{kb}/documents/{document}", responses={202:{"description":"Deletion hidden in SQL; durable cleanup pending"}})
    async def delete_index(kb: str, document: str, response: Response, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, str]:
        result = await svc.delete_index(user, kb, document)
        response.status_code = 202 if result["status"] == "deleting" else 200
        return result

    @router.delete("/{kb}/sources/{source}", status_code=204)
    async def delete_source(kb: str, source: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> None:
        await svc.remove_source(user, kb, source)

    @router.post("/{kb}/chat")
    async def chat(kb: str, body: ChatRequest, request: Request,
                   idempotency_key: str | None = Header(default=None, pattern=r"^[a-f0-9]{32}$"),
                   user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        if body.memory_enabled:
            raise AppError("KB_MEMORY_DISABLED", "首批知识库会话不启用长期记忆。", 422)
        await svc.runtime.rate_limiter.check(user, "chat")
        key = idempotency_key or uuid4().hex
        original_thread = body.thread_id
        if original_thread is None:
            async with svc.metadata.uow() as session:
                original_thread = await session.scalar(select(TurnRow.thread_id).where(TurnRow.user_id == session_owner(kb,user), TurnRow.request_key == key))
        async def authorize_commit(session):
            await svc.access(session, user, kb, lock=True)
        async with VersionService(svc).scope(user,kb,original_thread):
            result = await ConversationService(svc.runtime, authorize_commit=authorize_commit).chat(session_owner(kb, user), body.model_copy(update={"memory_enabled": False}), key, request.state.trace_id)
        # Revocation during generation must not deliver a new answer to the revoked user.
        await svc.authorize(user, kb)
        await svc.runtime.conversations.check_delivery(session_owner(kb, user), result.thread_id)
        return result.model_dump() | {"decision": decision(result)}

    @router.get("/{kb}/service-access")
    async def service_access(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await HandoffService(svc).capability(user, kb)

    @router.put("/{kb}/members/{target}/service-access")
    async def service_grant(kb: str, target: str, body: HandlerInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await HandoffService(svc).grant(user, kb, target, body.enabled)

    @router.post("/{kb}/conversations", status_code=201)
    async def new_thread(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, str]:
        return await HandoffService(svc).new_thread(user, kb)

    @router.get("/{kb}/conversations/{thread}/handoff")
    async def own_handoff(kb: str, thread: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await HandoffService(svc).own(user, kb, thread)

    @router.post("/{kb}/conversations/{thread}/handoff")
    async def handoff(kb: str, thread: str, body: HandoffInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.runtime.rate_limiter.check(user, "chat")
        return await HandoffService(svc).request(user, kb, thread, body)

    @router.get("/{kb}/handoffs")
    async def handoffs(kb: str, after: str = Query(default="", max_length=32), user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await HandoffService(svc).listing(user, kb, after)

    @router.get("/{kb}/handoffs/{case}")
    async def handoff_detail(kb: str, case: str, after: int = Query(default=0, ge=0), user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await HandoffService(svc).detail(user, kb, case, after)

    @router.post("/{kb}/handoffs/{case}/actions")
    async def handoff_action(kb: str, case: str, body: HandoffAction, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.runtime.rate_limiter.check(user, "chat")
        return await HandoffService(svc).action(user, kb, case, body)

    @router.get("/{kb}/conversations")
    async def conversations(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        return await svc.runtime.conversations.list_threads(session_owner(kb, user))

    @router.get("/{kb}/conversations/{thread}/messages")
    async def messages(kb: str, thread: str, after: int = Query(default=0, ge=0),
                       user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        return await svc.runtime.conversations.list_messages(session_owner(kb, user), thread, after=after)

    @router.delete("/{kb}/conversations/{thread}")
    async def delete_thread(kb: str, thread: str, response: Response,
                            user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        result = await ConversationService(svc.runtime).delete(session_owner(kb, user), thread)
        response.status_code = 202 if result["status"] == "deleting" else 200
        return result

    @router.get("/{kb}/conversations/{thread}/turns/{turn}")
    async def turn_detail(kb: str, thread: str, turn: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        return await EvidenceStore(svc.metadata).detail(session_owner(kb, user), thread, turn)

    @router.get("/{kb}/conversations/{thread}/turns/{turn}/citations/{chunk}")
    async def citation(kb: str, thread: str, turn: str, chunk: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        await svc.authorize(user, kb)
        return await EvidenceStore(svc.metadata).citation(session_owner(kb, user), thread, turn, chunk)

    @router.get("/{kb}/versions")
    async def versions(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).listing(user,kb)

    @router.post("/{kb}/versions", status_code=201)
    async def version_create(kb: str, body: VersionInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).create(user,kb,body)

    @router.post("/{kb}/versions/{version}/preview")
    async def version_preview(kb: str, version: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2预览任务接口。", 410)
        return await VersionService(svc).preview(user,kb,version)

    @router.post("/{kb}/versions/{version}/build")
    async def version_build(kb: str, version: str, body: BuildInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2构建任务接口。", 410)
        await svc.runtime.rate_limiter.check(user,"upload")
        return await VersionService(svc).build(user,kb,version,body.preview_hash)

    @router.post("/{kb}/versions/{version}/check")
    async def version_check(kb: str, version: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        if not svc.runtime.settings.legacy_sync_enabled:
            raise AppError("ASYNC_API_REQUIRED", "请升级客户端，使用v2检查任务接口。", 410)
        await svc.runtime.rate_limiter.check(user,"chat")
        return await VersionService(svc).check(user,kb,version)

    @router.post("/{kb}/versions/{version}/review")
    async def version_review(kb: str, version: str, body: ReviewInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).review(user,kb,version,body)

    @router.post("/{kb}/versions/{version}/publish")
    async def version_publish(kb: str, version: str, body: PublishInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).publish(user,kb,version,body)

    @router.post("/{kb}/feedback", status_code=201)
    async def feedback(kb: str, body: FeedbackInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).feedback(user,kb,body)

    @router.get("/{kb}/feedback")
    async def feedback_list(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).feedback_list(user,kb)

    @router.post("/{kb}/feedback/{fid}/review")
    async def feedback_review(kb: str, fid: str, body: ResolutionInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, str]:
        return await VersionService(svc).resolve(user,kb,fid,body)

    @router.post("/{kb}/handoffs/{case}/admit")
    async def solution_admit(kb: str, case: str, body: SolutionInput, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        return await VersionService(svc).solution(user,kb,case,body)

    @router.get("/{kb}/audit")
    async def security_audit(kb: str, user: str = Depends(current_user), svc: KnowledgeService = Depends(service)) -> dict[str, Any]:
        async with svc.metadata.uow() as session:
            await svc.access(session,user,kb,"admin",lock=True)
            rows=(await session.scalars(select(AuditRow).where(AuditRow.resource_id == kb).order_by(AuditRow.created_at.desc()).limit(100))).all()
            return {"audit":[{"actor":r.actor_id,"action":r.action,"details":r.details,"created_at":r.created_at.isoformat()+"Z"} for r in rows]}

    role = getattr(app.state, "role", "combined")
    if role != "combined":
        from retrieval_graph.api.routing import route_role

        router.routes = [route for route in router.routes if any(route_role(method, route.path) == role for method in route.methods)]
    app.include_router(router)
