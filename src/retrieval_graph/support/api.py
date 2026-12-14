"""Expose separately authenticated support operations and explicit confirmations."""

from typing import Any, Callable

from fastapi import Depends, FastAPI, Header

from retrieval_graph.errors import AppError
from retrieval_graph.observability import span
from retrieval_graph.support.graph import drive, resume_approval
from retrieval_graph.support.schemas import ReplyRequest, RunRequest
from retrieval_graph.support.service import SupportService


def register_support(
    app: FastAPI,
    current_user: Callable[..., Any],
    active_runtime: Callable[..., Any],
) -> None:
    """Share server-owned authentication without giving the model a write token."""

    def service(active: Any = Depends(active_runtime)) -> SupportService:
        if not active.settings.support_agent_enabled:
            raise AppError(
                "SUPPORT_DISABLED", "服务助手未启用，请使用-EnableSupport启动。", 409
            )
        return SupportService(active.metadata)

    @app.post("/api/support/runs")
    async def start(
        body: RunRequest,
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
        store: SupportService = Depends(service),
        idempotency_key: str = Header(pattern=r"^[a-f0-9]{32}$"),
    ) -> dict[str, Any]:
        await active.rate_limiter.check(user, "chat")
        run, created = await store.start(
            user, idempotency_key, body.message, body.asset_code, body.knowledge_base_id
        )
        return (
            await drive(active, user, run["run_id"])
            if created or run["status"] == "pending"
            else await store.run(user, run["run_id"])
        )

    @app.post("/api/support/runs/{run_id}/reply")
    async def reply(
        run_id: str,
        body: ReplyRequest,
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
        store: SupportService = Depends(service),
    ) -> dict[str, Any]:
        await active.rate_limiter.check(user, "chat")
        return await drive(active, user, run_id, body.asset_code, body.message)

    @app.get("/api/support/runs")
    async def recent(
        user: str = Depends(current_user), store: SupportService = Depends(service)
    ) -> list[dict[str, Any]]:
        return await store.recent(user)

    @app.get("/api/support/runs/{run_id}")
    async def read(
        run_id: str,
        user: str = Depends(current_user),
        store: SupportService = Depends(service),
    ) -> dict[str, Any]:
        return await store.run(user, run_id)

    @app.post("/api/support/actions/{action_id}/confirm")
    async def confirm(
        action_id: str,
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
        _store: SupportService = Depends(service),
    ) -> dict[str, Any]:
        with span("support.confirm"):
            return await resume_approval(active, user, action_id, "confirm")

    @app.post("/api/support/actions/{action_id}/cancel")
    async def cancel(
        action_id: str,
        user: str = Depends(current_user),
        active: Any = Depends(active_runtime),
        _store: SupportService = Depends(service),
    ) -> dict[str, Any]:
        return await resume_approval(active, user, action_id, "cancel")

    @app.get("/api/support/tickets/{ticket_id}")
    async def ticket(
        ticket_id: str,
        user: str = Depends(current_user),
        store: SupportService = Depends(service),
    ) -> dict[str, Any]:
        return await store.ticket(user, ticket_id)
