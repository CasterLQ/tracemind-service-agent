"""Call one configured read-only MCP tool without trusting remote evidence."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import perf_counter

import httpx
from langchain_core.documents import Document
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_scope import scope_conditions
from retrieval_graph.settings import Settings
from retrieval_graph.storage.models import ChunkRow, DocumentRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.telemetry import event


class MCPChunk(BaseModel):
    """Accept only a bounded extracted block and its versioned identity."""

    model_config = ConfigDict(extra="forbid", strict=True)
    chunk_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    document_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    generation: str = Field(pattern=r"^[a-f0-9]{32}$")
    embedding_version: str = Field(max_length=24)
    filename: str = Field(max_length=255)
    page_number: int | None
    chunk_index: int = Field(ge=0)
    text: str = Field(max_length=8000)

    def document(self, user: str) -> Document:
        """Construct evidence only from a freshly verified SQL block."""
        return Document(
            page_content=self.text,
            metadata={
                **self.model_dump(exclude={"text", "embedding_version"}),
                "user_id": user,
            },
        )


async def current_chunk(
    metadata: MetadataStore, user: str, cid: str
) -> MCPChunk | None:
    """Read current ownership and both embedding versions in one SQL snapshot."""
    async with metadata.session() as session:
        row = await session.scalar(
            select(ChunkRow)
            .join(DocumentRow)
            .where(
                ChunkRow.user_id == user,
                DocumentRow.user_id == user,
                ChunkRow.chunk_id == cid,
                DocumentRow.status == "ready",
                *scope_conditions(DocumentRow, include_scoped_when_unbound=True),
                ChunkRow.generation == DocumentRow.generation,
                DocumentRow.embedding_version == metadata.settings.embedding_version,
                ChunkRow.embedding_model_version == metadata.settings.embedding_version,
            )
        )
        if row is None:
            return None
        return MCPChunk(
            chunk_id=row.chunk_id,
            document_id=row.document_id,
            generation=row.generation,
            embedding_version=row.embedding_model_version,
            filename=row.info["filename"],
            page_number=row.page_number,
            chunk_index=row.chunk_index,
            text=row.text,
        )


class LimitedStream(httpx.AsyncByteStream):
    """Bound actual wire bytes even when Content-Length is absent."""

    def __init__(self, stream: httpx.AsyncByteStream, limit: int) -> None:
        """Wrap one streamed response without buffering it first."""
        self.stream, self.limit = stream, limit

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Stop before a response can grow beyond the configured boundary."""
        total = 0
        async for data in self.stream:
            total += len(data)
            if total > self.limit:
                raise AppError("MCP_RESPONSE_INVALID", "MCP响应超过读取上限。")
            yield data

    async def aclose(self) -> None:
        """Close the underlying network response."""
        await self.stream.aclose()


class LimitedTransport(httpx.AsyncBaseTransport):
    """Reject redirects/compression and cap each MCP transport response."""

    def __init__(
        self, limit: int, inner: httpx.AsyncBaseTransport | None = None
    ) -> None:
        """Allow transport injection for offline protocol/size tests."""
        self.limit, self.inner = limit, inner or httpx.AsyncHTTPTransport(retries=0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Keep discovery, initialization and tool results within the same boundary."""
        response = await self.inner.handle_async_request(request)
        if (
            300 <= response.status_code < 400
            or response.headers.get("content-encoding", "identity").lower()
            != "identity"
        ):
            await response.aclose()
            raise AppError(
                "MCP_RESPONSE_INVALID", "MCP响应的重定向或压缩格式不受支持。"
            )
        response.stream = LimitedStream(response.stream, self.limit)  # type: ignore[arg-type]
        return response

    async def aclose(self) -> None:
        """Release the owned connection pool."""
        await self.inner.aclose()


def safe_error(exc: BaseException) -> AppError:
    """Preserve safe internal codes through SDK task groups, never raw exceptions."""
    if isinstance(exc, AppError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for nested in exc.exceptions:
            found = safe_error(nested)
            if found.code != "MCP_UNAVAILABLE":
                return found
    return AppError("MCP_UNAVAILABLE", "只读MCP服务不可用或操作超时。")


class MCPReader:
    """Use per-call authenticated sessions; never share identities across users."""

    def __init__(self, settings: Settings, metadata: MetadataStore) -> None:
        """Bind a fixed endpoint and trusted token-to-user mapping."""
        self.settings, self.metadata = settings, metadata

    @asynccontextmanager
    async def session(self, user: str) -> AsyncIterator[ClientSession]:
        """Discover only the fixed tool contract; ignore remote instructions/prompts."""
        token = next(
            (
                key
                for key, owner in self.settings.mcp_auth_tokens.items()
                if owner == user
            ),
            None,
        )
        if token is None:
            raise AppError(
                "MCP_IDENTITY_UNAVAILABLE", "当前用户未配置MCP访问身份。", 403
            )

        async with (
            asyncio.timeout(self.settings.mcp_timeout_seconds),
            httpx.AsyncClient(
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept-Encoding": "identity",
                },
                timeout=self.settings.mcp_timeout_seconds,
                follow_redirects=False,
                trust_env=False,
                transport=LimitedTransport(self.settings.mcp_max_response_bytes),
            ) as client,
            streamable_http_client(
                self.settings.mcp_server_url,
                http_client=client,
                terminate_on_close=False,
            ) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            listing = await session.list_tools()
            tool = next((t for t in listing.tools if t.name == "read_chunk"), None)
            if (
                listing.nextCursor
                or tool is None
                or set(tool.inputSchema.get("properties", {})) != {"chunk_id"}
                or tool.inputSchema.get("required") != ["chunk_id"]
                or tool.inputSchema.get("additionalProperties") is not False
            ):
                raise AppError("MCP_CONTRACT", "MCP工具不符合只读白名单契约。")
            yield session

    async def remote(self, user: str, cid: str) -> MCPChunk:
        """Call one source read within the same bounded authenticated session."""
        async with self.session(user) as session:
            result = await session.call_tool("read_chunk", {"chunk_id": cid})
            if result.isError:
                raise AppError("MCP_TOOL_ERROR", "MCP未返回当前用户可访问的原文。", 404)
            return MCPChunk.model_validate(result.structuredContent)

    async def health(self) -> str:
        """Check handshake/discovery without reading source text or invoking a model."""
        if not self.settings.mcp_read_enabled:
            return "disabled"
        try:
            user = next(iter(self.settings.mcp_auth_tokens.values()))
            async with self.session(user):
                return "ok"
        except Exception:
            raise AppError("MCP_UNAVAILABLE", "只读MCP服务不可用。") from None

    async def read_chunk(self, user: str, cid: str) -> Document:
        """Recheck SQL after the external call and reject stale or forged results."""
        if not self.settings.mcp_read_enabled:
            raise AppError("MCP_DISABLED", "MCP原文读取未启用。", 409)
        started = perf_counter()
        try:
            remote = await self.remote(user, cid)
            local = await current_chunk(self.metadata, user, cid)
            if local is None:
                raise AppError("TOOL_NOT_FOUND", "来源不存在或不可访问。", 404)
            if remote.chunk_id != cid or remote.model_dump() != local.model_dump():
                raise AppError(
                    "MCP_RESPONSE_INVALID", "MCP来源与当前有效原文不一致。", 409
                )
            event(
                "mcp_tool_finished",
                tool="read_chunk",
                success=True,
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )
            documents = await self.metadata.evidence(user, [cid])
            if not documents or documents[0].metadata["generation"] != local.generation:
                raise AppError("TOOL_NOT_FOUND", "来源已失效或超出资料适用范围。", 404)
            return documents[0]
        except Exception as exc:
            failure = safe_error(exc)
            event(
                "mcp_tool_finished",
                tool="read_chunk",
                success=False,
                code=failure.code,
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )
            raise failure from None
