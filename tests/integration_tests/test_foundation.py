"""Explicit Redis and real MCP HTTP checks; never contact model suppliers."""

import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import select

from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
from retrieval_graph.providers.base import Completion
from retrieval_graph.rate_limit import RateLimiter, RateLimitError
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.models import Base, ChunkRow
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.tools.mcp_client import MCPReader
from retrieval_graph.tools.mcp_server import make_server

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("TRACEMIND_RUN_FOUNDATION_INTEGRATION") != "1",
        reason="Explicit foundation integration only",
    ),
]


@asynccontextmanager
async def serving(app, sock):
    server = uvicorn.Server(
        uvicorn.Config(app, access_log=False, log_level="critical", ws="none")
    )
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("MCP startup failed")
                await asyncio.sleep(0.01)
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


async def test_real_redis_atomic_limit_expiry_isolation_and_reconnect():
    base = Settings()
    options = base.model_copy(
        update={
            "rate_limit_enabled": True,
            "redis_namespace": "tracemind:test:rate:" + uuid4().hex,
            "rate_limit_chat": 5,
            "rate_limit_window_seconds": 3,
        }
    )
    first, second = RateLimiter(options), RateLimiter(options)
    keys = [first.key("synthetic_a", "chat"), first.key("synthetic_b", "chat")]
    try:

        async def attempt(index):
            try:
                await (first if index % 2 else second).check("synthetic_a", "chat")
                return True
            except RateLimitError:
                return False

        decisions = await asyncio.gather(*(attempt(i) for i in range(20)))
        assert sum(decisions) == 5
        assert 0 < await first.client.pttl(keys[0]) <= 3000
        await second.check("synthetic_b", "chat")
        await first.close()
        first = RateLimiter(options)
        with pytest.raises(RateLimitError):
            await first.check("synthetic_a", "chat")
        await asyncio.sleep(3.1)
        await first.check("synthetic_a", "chat")
        assert await first.client.get(keys[0]) == "1"
        Path("private-evidence").mkdir(exist_ok=True)
        Path("private-evidence/e-redis-integration.json").write_text(
            json.dumps(
                {
                    "status": "passed",
                    "attempts": 20,
                    "allowed": sum(decisions),
                    "independent_clients": 2,
                    "ttl_expiry": "passed",
                    "user_isolation": "passed",
                    "reconnect": "counter_preserved",
                    "supplier_calls": 0,
                }
            ),
            encoding="utf-8",
        )
    finally:
        client = Redis.from_url(
            options.require_redis(), socket_connect_timeout=2, socket_timeout=2
        )
        try:
            await client.delete(*keys)
        finally:
            await client.aclose()
            await first.close()
            await second.close()


async def test_real_mcp_http_authenticated_tool_chain(tmp_path, monkeypatch):
    from unit_tests.conftest import FakeProvider, FakeVectors

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    options = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(f"sqlite+aiosqlite:///{tmp_path / 'metadata.db'}"),
        embedding_model="synthetic",
        embedding_dimension=4,
        embedding_base_url="https://embedding.invalid/v1",
        embedding_api_key=SecretStr("synthetic"),
        chat_model="synthetic",
        chat_base_url="https://chat.invalid/v1",
        chat_api_key=SecretStr("synthetic"),
        dev_auth_tokens={"a" * 32: "alice", "b" * 32: "bob"},
        mcp_read_enabled=True,
        rate_limit_enabled=False,
        memory_enabled=False,
        mcp_server_url=f"http://127.0.0.1:{port}/mcp",
        mcp_auth_tokens={"c" * 32: "alice", "d" * 32: "bob"},
    )
    metadata = MetadataStore(options)
    async with metadata.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    provider = FakeProvider()
    runtime = RagRuntime(
        options, metadata, FakeVectors(), provider, checkpointer=InMemorySaver()
    )
    app = create_app(runtime=runtime)
    service = make_server(options, metadata).streamable_http_app()
    try:
        async with app.router.lifespan_context(app), serving(service, sock):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://app",
                headers={"Authorization": "Bearer " + "a" * 32},
            ) as client:
                source = (
                    await client.post(
                        "/api/documents",
                        files={
                            "file": (
                                "synthetic.md",
                                b"Retention is 30 days.",
                                "text/markdown",
                            )
                        },
                    )
                ).json()
                async with metadata.session() as session:
                    cid = await session.scalar(select(ChunkRow.chunk_id))
                result = await runtime.mcp_reader.read_chunk("alice", cid)
                assert result.page_content == "Retention is 30 days."
                with pytest.raises(AppError) as denied:
                    await runtime.mcp_reader.read_chunk("bob", cid)
                assert denied.value.code == "MCP_TOOL_ERROR"
                async with runtime.mcp_reader.session("alice") as session:
                    listing = await session.list_tools()
                    assert [t.name for t in listing.tools] == ["read_chunk"]
                    assert (
                        await session.call_tool(
                            "read_chunk", {"chunk_id": cid, "user_id": "bob"}
                        )
                    ).isError
                    assert (
                        await session.call_tool("shell", {"command": "whoami"})
                    ).isError
                invalid = options.model_copy(
                    update={"mcp_auth_tokens": {"z" * 32: "alice"}}
                )
                with pytest.raises(AppError) as denied:
                    await MCPReader(invalid, metadata).read_chunk("alice", cid)
                assert denied.value.code == "MCP_UNAVAILABLE"
                base_complete = provider.complete
                verify_calls = 0

                async def complete(messages, **kwargs):
                    nonlocal verify_calls
                    if "阶段 verify" in messages[0]["content"]:
                        verify_calls += 1
                        if verify_calls == 1:
                            return Completion(
                                json.dumps(
                                    {
                                        "sufficient": False,
                                        "next_action": {
                                            "name": "read_chunk",
                                            "arguments": {"chunk_id": cid},
                                        },
                                    }
                                ),
                                1,
                                1,
                            )
                    return await base_complete(messages, **kwargs)

                provider.complete = complete
                answer = await client.post(
                    "/api/chat", json={"message": "What is retention?"}
                )
                assert answer.status_code == 200 and answer.json()["agent_steps"] == 2
                assert answer.json()["citations"][0]["chunk_id"] == cid
                await client.delete("/api/documents/" + source["document_id"])
                with pytest.raises(AppError):
                    await runtime.mcp_reader.read_chunk("alice", cid)
                assert await runtime.mcp_reader.health() == "ok"
                import retrieval_graph.tools.mcp_server as source_server

                original_read = source_server.current_chunk

                async def slow_read(*args):
                    await asyncio.sleep(0.3)
                    return await original_read(*args)

                monkeypatch.setattr(source_server, "current_chunk", slow_read)
                options.mcp_timeout_seconds = 0.05
                async with asyncio.timeout(1):
                    with pytest.raises(AppError) as timeout:
                        await runtime.mcp_reader.read_chunk("alice", cid)
                assert timeout.value.code == "MCP_UNAVAILABLE"
                monkeypatch.setattr(source_server, "current_chunk", original_read)
                options.mcp_timeout_seconds = 3
                Path("private-evidence/e-mcp-integration.json").write_text(
                    json.dumps(
                        {
                            "status": "passed",
                            "transport": "Streamable HTTP",
                            "authenticated_users": 2,
                            "cross_user": "denied",
                            "extra_identity": "denied",
                            "unknown_tool": "denied",
                            "wrong_token": "denied",
                            "agent_steps": 2,
                            "actual_mcp_read": True,
                            "deleted_source": "denied",
                            "actual_timeout": "bounded",
                            "supplier_calls": 0,
                        }
                    ),
                    encoding="utf-8",
                )
        with pytest.raises(AppError):
            await runtime.mcp_reader.read_chunk("alice", cid)
    finally:
        sock.close()
