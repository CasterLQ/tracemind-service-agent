"""Expose content-free SSE without creating another generation execution path."""

import asyncio
import json
import re
from contextlib import suppress
from time import monotonic
from typing import Any, AsyncIterator, Callable
from uuid import uuid4

from anyio import move_on_after
from fastapi import Depends, FastAPI, Header, Query, Request
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from retrieval_graph.conversation_service import ConversationService
from retrieval_graph.errors import AppError
from retrieval_graph.schemas.models import ChatRequest, ChatResponse
from retrieval_graph.services import RagRuntime


def frame(value: dict[str, Any]) -> str:
    """Encode only server-projected events, with a bounded numeric SSE identifier."""
    sequence = value.get("sequence")
    identifier = f"id: {sequence}\n" if sequence is not None else ""
    return (
        identifier
        + "event: "
        + str(value["type"])
        + "\ndata: "
        + json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        + "\n\n"
    )


class TurnStream(StreamingResponse):
    """Cancel and await the owned executor even if sending headers disconnects."""

    def __init__(
        self,
        iterator: AsyncIterator[str],
        driver: asyncio.Task[ChatResponse] | None = None,
    ) -> None:
        """Disable response buffering and retain only this stream's executor."""
        super().__init__(
            iterator,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
        self.driver = driver

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Release the driver through the normal interruption/checkpoint machinery."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self.driver is not None:
                if not self.driver.done():
                    self.driver.cancel()
                # Cancellation of the streaming task must not cancel SQL interruption cleanup.
                with (
                    move_on_after(3, shield=True),
                    suppress(asyncio.CancelledError, Exception),
                ):
                    await asyncio.shield(self.driver)


async def journal(
    runtime: RagRuntime,
    user: str,
    thread: str,
    turn: str,
    *,
    after: int = 0,
    follow: bool = True,
    driver: asyncio.Task[ChatResponse] | None = None,
    announce: dict[str, str] | None = None,
) -> AsyncIterator[str]:
    """Read progress in bounded pages; reconnects never execute or reserve a turn."""
    cursor = after
    last_heartbeat = monotonic()
    emitted_terminal = False
    try:
        if announce is not None:
            yield frame({"type": "accepted", "payload": announce})
        while True:
            page = await runtime.progress.list_after(user, thread, turn, cursor)
            for item in page["events"]:
                if item["type"] == "terminal":
                    await runtime.progress.list_after(user, thread, turn, cursor, 1)
                    emitted_terminal = True
                cursor = item["sequence"]
                if item["type"] == "accepted" and announce is not None:
                    continue
                yield frame(item)
            if page["has_more"]:
                continue
            if driver is not None and driver.done():
                await driver
                driver = None
                if page["status"] == "running":
                    continue
            if page["status"] == "completed":
                if driver is not None:
                    await asyncio.shield(driver)
                    driver = None
                    continue
                if not emitted_terminal and page["terminal_sequence"] is None:
                    # Compatibility with completed pre-journal turns; GET stays read-only.
                    await runtime.progress.list_after(user, thread, turn, cursor, 1)
                    yield frame(
                        {"type": "terminal", "payload": {"status": "completed"}}
                    )
                return
            if page["status"] != "running" or page["retry_required"]:
                yield frame(
                    {
                        "type": "error",
                        "payload": {
                            "code": "TURN_INTERRUPTED",
                            "may_resume_with_same_key": page["may_resume"],
                            "new_request_required": not page["may_resume"],
                        },
                    }
                )
                return
            if not follow:
                return
            if monotonic() - last_heartbeat >= 15:
                yield ": heartbeat\n\n"
                last_heartbeat = monotonic()
            await asyncio.sleep(0.2)
    except AppError as exc:
        yield frame(
            {"type": "error", "payload": {"code": exc.code, "status": exc.status}}
        )
    except Exception:
        yield frame(
            {"type": "error", "payload": {"code": "INTERNAL_ERROR", "status": 500}}
        )


def register_progress(
    app: FastAPI,
    current_user: Callable[..., Any],
    active_runtime: Callable[..., RagRuntime],
) -> None:
    """Register a shared-execution POST and an owned, read-only reconnect endpoint."""

    @app.post("/api/chat/stream")
    async def stream(
        body: ChatRequest,
        request: Request,
        idempotency_key: str | None = Header(default=None, pattern=r"^[a-f0-9]{32}$"),
        user: str = Depends(current_user),
        runtime: RagRuntime = Depends(active_runtime),
    ) -> StreamingResponse:
        await runtime.rate_limiter.check(user, "chat")
        service = ConversationService(runtime)
        prepared = await service.prepare(
            user, body, idempotency_key or uuid4().hex, request.state.trace_id
        )
        driver = asyncio.create_task(service.execute(prepared))
        return TurnStream(
            journal(
                runtime,
                user,
                prepared.claim.thread_id,
                prepared.claim.turn_id,
                driver=driver,
                announce={
                    "thread_id": prepared.claim.thread_id,
                    "turn_id": prepared.claim.turn_id,
                },
            ),
            driver,
        )

    @app.get("/api/conversations/{thread}/turns/{turn}/events")
    async def events(
        thread: str,
        turn: str,
        after: int = Query(default=0, ge=0, le=200),
        follow: bool = True,
        last_event_id: str | None = Header(default=None),
        user: str = Depends(current_user),
        runtime: RagRuntime = Depends(active_runtime),
    ) -> StreamingResponse:
        if last_event_id is not None:
            if (
                not re.fullmatch(r"[0-9]{1,3}", last_event_id)
                or int(last_event_id) > 200
            ):
                raise AppError("PROGRESS_CURSOR_INVALID", "进度游标无效。", 422)
            after = max(after, int(last_event_id))
        # Ownership/result freshness failures must be ordinary HTTP errors before headers.
        await runtime.progress.list_after(user, thread, turn, after, 1)
        return TurnStream(
            journal(runtime, user, thread, turn, after=after, follow=follow)
        )
