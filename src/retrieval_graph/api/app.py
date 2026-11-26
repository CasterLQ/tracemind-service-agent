"""FastAPI app with bounded request bodies and server-owned identities."""

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager, nullcontext
from hashlib import sha256
from time import perf_counter
from typing import Any, AsyncIterator, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from retrieval_graph.api.workbench import register_workbench
from retrieval_graph.auth_service import AuthService, auth_context
from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.metrics import Metrics
from retrieval_graph.observability import span
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.rate_limit import RateLimitError
from retrieval_graph.schemas.models import ChatRequest, ChatResponse
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.telemetry import configure_logging, event, trace_id_var

logger = logging.getLogger("tracemind")
bearer = HTTPBearer(auto_error=False)


def error_body(code: str, message: str, trace_id: str) -> dict[str, Any]:
    """Never echo request values or dependency exception messages."""
    return {"error": {"code": code, "message": message, "trace_id": trace_id}}


class RequestBoundary:
    """Cap actual received bytes before multipart parsing, including chunked bodies."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        """Wrap an ASGI application with an actual received-byte limit."""
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Measure every HTTP result without reading URL values into metric labels."""
        metrics = getattr(getattr(scope.get("app"),"state",None),"metrics",None)
        if scope["type"] != "http" or metrics is None or not metrics.enabled:
            return await self._run(scope,receive,send)
        started, status = perf_counter(), 500

        async def observed(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        with metrics.activate():
            try:
                await self._run(scope,receive,observed)
            finally:
                route = getattr(scope.get("route"),"path","")
                metrics.http(scope["method"],route,status,perf_counter()-started)

    async def _run(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Assign a trace ID and reject oversized requests before parsing."""
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        trace_id = uuid4().hex
        scope.setdefault("state", {})["trace_id"] = trace_id
        chunks = []
        received = 0
        started = perf_counter()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            received += len(chunk)
            if received > self.max_bytes:
                response = JSONResponse(
                    error_body("FILE_TOO_LARGE", "请求超过大小限制。", trace_id),
                    413,
                    headers={"x-trace-id": trace_id},
                )
                return await response(scope, receive, send)
            chunks.append(chunk)
            if not message.get("more_body", False):
                break
        pending = True
        status = 500

        async def replay() -> Message:
            nonlocal pending
            if pending:
                pending = False
                return {
                    "type": "http.request",
                    "body": b"".join(chunks),
                    "more_body": False,
                }
            return await receive()

        async def traced_send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message["headers"] = [
                    *message.get("headers", []),
                    (b"x-trace-id", trace_id.encode()),
                ]
            await send(message)

        token = trace_id_var.set(trace_id)
        active = getattr(getattr(scope.get("app"), "state", None), "runtime", None)
        try:
            with active.observability.activate() if active is not None else nullcontext():
                with span("request", attributes={"request_id": trace_id, "method": scope["method"]}) as trace:
                    try:
                        await self.app(scope, replay, traced_send)
                    finally:
                        trace.set(status=status)
                        event(
                            "request_finished", method=scope["method"], status=status,
                            latency_ms=round((perf_counter() - started) * 1000, 2),
                        )
        finally:
            trace_id_var.reset(token)


def create_app(
    settings: Settings | None = None, runtime: Any = None,
    *, role: Literal["combined", "query", "knowledge"] = "combined",
) -> FastAPI:
    """Allow dependency injection without a hidden production Mock mode."""
    if settings is None:
        try:
            settings = runtime.settings if runtime else Settings()
        except Exception:
            raise RuntimeError(
                "本地配置格式无效，请检查 .env；不要在聊天或日志中输出凭据。"
            ) from None

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        app.state.metrics.start(settings)
        active = runtime
        app.state.configuration_error = None
        if active is None:
            try:
                if role == "knowledge":
                    from retrieval_graph.apps.management import ManagementRuntime

                    active = ManagementRuntime(settings)
                else:
                    if role == "query":
                        from retrieval_graph.online.query import QueryService as Runtime
                    else:
                        from retrieval_graph.services import RagRuntime as Runtime
                    active = Runtime(settings, MetadataStore(settings), MilvusStore(settings), CompatibleProvider(settings))
            except AppError as exc:
                app.state.configuration_error = exc
            except Exception:
                app.state.configuration_error = AppError(
                    "CONFIG_INVALID", "本地服务配置无效。"
                )
        if active is not None:
            try:
                await active.open()
            except AppError as exc:
                app.state.configuration_error = exc
                await active.close()
                active = None
        app.state.runtime = active
        try:
            yield
        finally:
            await app.state.metrics.close()
            if active is not None:
                await active.close()

    app = FastAPI(title="知迹服务助手 · TraceMind Service Agent", version="0.0.1", lifespan=lifespan)
    app.state.metrics = Metrics(settings.metrics_enabled, "api" if role == "combined" else role + "-api")
    app.state.role = role
    if settings.legacy_web_enabled:
        register_workbench(app)
    app.add_middleware(RequestBoundary, max_bytes=settings.max_file_bytes + 65536)

    @app.exception_handler(AppError)
    async def application_error(request: Request, exc: AppError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
        if isinstance(exc, RateLimitError):
            headers["Retry-After"] = str(exc.retry_after)
        return JSONResponse(
            error_body(exc.code, exc.message, request.state.trace_id),
            exc.status,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            error_body(
                "INVALID_REQUEST", "请求参数或文件格式无效。", request.state.trace_id
            ),
            422,
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            error_body("HTTP_ERROR", "请求无法处理。", request.state.trace_id),
            exc.status_code,
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        logger.error(
            "request_failed trace_id=%s type=%s",
            request.state.trace_id,
            type(exc).__name__,
        )
        return JSONResponse(
            error_body(
                "INTERNAL_ERROR",
                "服务处理失败，请使用 trace_id 排查。",
                request.state.trace_id,
            ),
            500,
        )

    async def resolve_user(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ) -> str:
        if settings.app_environment == "production" and request.url.scheme != "https":
            raise AppError("HTTPS_REQUIRED","正式环境需要HTTPS。",426)
        if settings.auth_mode == "session":
            if credentials is None:
                raise AppError("UNAUTHENTICATED","请先登录。",401)
            return await AuthService(active_runtime(request).metadata).authenticate(credentials.credentials)
        if credentials is not None:
            for token, user in settings.dev_auth_tokens.items():
                if hmac.compare_digest(
                    credentials.credentials.encode(), token.encode()
                ):
                    if user.startswith(("kb:", "kbs:")):
                        raise AppError("INVALID_IDENTITY", "登录身份使用了保留命名空间。", 401)
                    return user
        raise AppError("UNAUTHENTICATED", "需要有效的本地开发令牌。", 401)

    async def current_user(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> AsyncIterator[str]:
        user=await resolve_user(request,credentials)
        token=auth_context.set((user,sha256(credentials.credentials.encode()).hexdigest()) if settings.auth_mode == "session" and credentials else None)
        try:
            yield user
        finally:
            auth_context.reset(token)

    def active_runtime(request: Request) -> Any:
        active = request.app.state.runtime
        if active is None:
            raise request.app.state.configuration_error or AppError(
                "CONFIG_REQUIRED", "请完成本地配置。"
            )
        return active

    class LoginInput(BaseModel):
        model_config = ConfigDict(extra="forbid")
        username: str = Field(pattern=r"^[a-z0-9_-]{1,128}$")
        password: str = Field(min_length=1,max_length=256)

    @app.get("/api/auth/config")
    async def auth_config() -> JSONResponse:
        return JSONResponse({"mode":settings.auth_mode},headers={"Cache-Control":"no-store"})

    @app.post("/api/auth/login")
    async def login(body: LoginInput, request: Request) -> JSONResponse:
        if settings.auth_mode != "session":
            raise AppError("LOGIN_DISABLED","当前为开发令牌模式。",409)
        if settings.app_environment == "production" and request.url.scheme != "https":
            raise AppError("HTTPS_REQUIRED","正式登录需要HTTPS。",426)
        active=active_runtime(request)
        peer=request.client.host if request.client else "unknown"
        await active.rate_limiter.check("auth:"+sha256(peer.encode()).hexdigest()[:32],"chat")
        result=await AuthService(active.metadata).login(body.username,body.password)
        return JSONResponse(result,headers={"Cache-Control":"no-store","Pragma":"no-cache"})

    @app.post("/api/auth/logout")
    async def logout(request: Request, user: str = Depends(current_user), credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict[str,str]:
        if settings.auth_mode == "session" and credentials:
            await AuthService(active_runtime(request).metadata).logout(user,credentials.credentials)
        return {"status":"logged_out"}

    @app.get("/health")
    async def health(request: Request) -> JSONResponse:
        active = request.app.state.runtime
        if active is None:
            return JSONResponse(
                {"status": "not_configured", "history_persistence": "mysql"}, 503
            )
        if role == "knowledge":
            async def processing_schema_health():
                from sqlalchemy import select

                from retrieval_graph.storage.processing_models import (
                    ArtifactRow,
                    ProcessingJobRow,
                )

                async with active.metadata.session() as session:
                    await session.execute(select(ProcessingJobRow).limit(0))
                    await session.execute(select(ArtifactRow).limit(0))

            checks = await asyncio.gather(active.metadata.health(), active.rate_limiter.health(), processing_schema_health(), return_exceptions=True)
            valid = all(not isinstance(check, BaseException) for check in checks)
            return JSONResponse({"status": "ok" if valid else "degraded", "role": role, "mysql": "ok" if valid else "unavailable"}, 200 if valid else 503)
        checks = await asyncio.gather(
            active.metadata.health(),
            active.vectors.health(),
            active.checkpoints.health(),
            active.rate_limiter.health(),
            active.mcp_reader.health(),
            return_exceptions=True,
        )
        valid = all(not isinstance(check, BaseException) for check in checks)
        return JSONResponse(
            {
                "status": "ok" if valid else "degraded",
                "mysql": "ok"
                if not isinstance(checks[0], BaseException)
                else "unavailable",
                "milvus": str(checks[1])
                if not isinstance(checks[1], BaseException)
                else "unavailable",
                "history_persistence": "mysql",
                "checkpoint_backend": "mysql"
                if active.checkpoints.pool is not None
                else "injected_test",
                "checkpoint": "ok"
                if not isinstance(checks[2], BaseException)
                else "unavailable",
                "redis_rate_limit": checks[3]
                if not isinstance(checks[3], BaseException)
                else "unavailable",
                "mcp_read": checks[4]
                if not isinstance(checks[4], BaseException)
                else "unavailable",
            },
            200 if valid else 503,
        )

    @app.post("/api/documents")
    async def upload(user: str = Depends(current_user)) -> dict[str, Any]:
        raise AppError("KNOWLEDGE_BASE_REQUIRED", "个人资料上传已停用，请通过知识库上传原件、预览并构建。", 410)

    @app.get("/api/documents")
    async def documents(
        user: str = Depends(current_user), active: Any = Depends(active_runtime)
    ) -> dict[str, Any]:
        return {"documents": await active.metadata.list_documents(user)}

    @app.delete("/api/documents/{document_id}", responses={202:{"description":"Deletion hidden in SQL; durable cleanup pending"}})
    async def delete_document(
        document_id: str,
        response: Response,
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
    ) -> dict[str, str]:
        if not active.settings.legacy_sync_enabled:
            result = await active.metadata.schedule_cleanup(user, document_id)
            response.status_code = 202 if result["status"] == "deleting" else 200
            return result
        return await active.delete_document(user, document_id)

    if role != "knowledge":
        from retrieval_graph.api.conversations import register_conversations
        from retrieval_graph.api.evidence import register_evidence
        from retrieval_graph.api.memories import register_memories
        from retrieval_graph.api.progress import register_progress
        from retrieval_graph.api.graph_query import register_graph_query
        from retrieval_graph.support.api import register_support

        register_conversations(app, current_user, active_runtime)
        register_evidence(app, current_user, active_runtime)
        register_memories(app, current_user, active_runtime)
        register_progress(app, current_user, active_runtime)
        register_graph_query(app, current_user, active_runtime)
        register_support(app, current_user, active_runtime)
    if role != "query":
        from retrieval_graph.api.jobs import register_jobs
        from retrieval_graph.api.processing import register_processing

        register_jobs(app, current_user, active_runtime)
        register_processing(app, current_user, active_runtime)
    from retrieval_graph.api.knowledge import register_knowledge

    register_knowledge(app, current_user, active_runtime)

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(
        body: ChatRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, pattern=r"^[a-f0-9]{32}$"),
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
    ) -> ChatResponse:
        await active.rate_limiter.check(user, "chat")
        return await ConversationService(active).chat(
            user, body, idempotency_key or uuid4().hex, request.state.trace_id
        )

    if role != "combined":
        from retrieval_graph.api.routing import route_role

        app.router.routes = [route for route in app.router.routes if not getattr(route, "methods", None) or not route.path.startswith("/api") or any(route_role(method, route.path) == role for method in route.methods)]
    return app


app = create_app()
