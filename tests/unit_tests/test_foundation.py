from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from retrieval_graph.errors import AppError
from retrieval_graph.rate_limit import RateLimiter
from retrieval_graph.settings import Settings
from retrieval_graph.storage.models import TurnRow
from retrieval_graph.tools.mcp_client import LimitedTransport, MCPReader, current_chunk
from retrieval_graph.tools.registry import ToolRegistry

pytestmark = pytest.mark.anyio


def quota(runtime, *, result=None, error=None):
    runtime.settings.rate_limit_enabled = True
    fake = AsyncMock()
    fake.eval.return_value = result or [1, 60000]
    fake.eval.side_effect = error
    runtime.rate_limiter = RateLimiter(runtime.settings, fake)
    return fake


async def test_rate_limit_rejects_before_turn_or_model_with_safe_retry_delay(
    client, runtime
):
    fake = quota(runtime, result=[0, 1001])
    response = await client.post("/api/chat", json={"message": "question"})
    assert response.status_code == 429
    assert response.headers["retry-after"] == "2"
    assert response.json()["error"]["code"] == "API_RATE_LIMIT"
    assert runtime.provider.chat_calls == runtime.provider.embed_calls == 0
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(TurnRow)) == 0
    assert fake.eval.await_count == 1


async def test_identity_and_interface_scoping_without_raw_user_keys(client, runtime):
    fake = quota(runtime)
    await client.post("/api/chat", json={"message": "你好"})
    await client.post(
        "/api/chat",
        json={"message": "你好"},
        headers={"Authorization": "Bearer " + "b" * 32},
    )
    kb = (await client.post("/api/knowledge-bases", json={"name":"quota"})).json()["knowledge_base_id"]
    await client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("guide.md", b"Synthetic knowledge", "text/markdown")})
    keys = [call.args[2] for call in fake.eval.await_args_list]
    assert len(set(keys)) == 3 and all(
        "alice" not in k and "bob" not in k for k in keys
    )
    assert all(k.startswith("tracemind:rate:v1:") for k in keys)


async def test_unauthorized_reads_and_deletions_do_not_consume_paid_quota(
    client, runtime
):
    fake = quota(runtime)
    assert (
        await client.post(
            "/api/chat", json={"message": "hello"}, headers={"Authorization": ""}
        )
    ).status_code == 401
    assert (await client.get("/api/documents")).status_code == 200
    assert (await client.delete("/api/documents/" + "0" * 32)).status_code == 404
    fake.eval.assert_not_awaited()


async def test_redis_failure_blocks_paid_entry_but_not_read_and_never_exposes_secrets(
    client, runtime
):
    quota(runtime, error=RuntimeError("redis://secret-password@private"))
    kb = (await client.post("/api/knowledge-bases", json={"name":"quota"})).json()["knowledge_base_id"]
    reply = await client.post(f"/api/knowledge-bases/{kb}/sources", files={"file": ("x.md", b"hello", "text/markdown")})
    assert reply.status_code == 503 and "secret-password" not in reply.text
    assert reply.json()["error"]["code"] == "RATE_LIMIT_UNAVAILABLE"
    assert (await client.get("/api/documents")).status_code == 200
    assert runtime.provider.embed_calls == 0


@pytest.mark.parametrize("value", [[2, 60], [], [1, -2]])
async def test_invalid_quota_response_fails_closed(runtime, value):
    quota(runtime, result=value or [3, 0])
    with pytest.raises(AppError) as exc:
        await runtime.rate_limiter.check("alice", "chat")
    assert exc.value.code == "RATE_LIMIT_UNAVAILABLE"


async def test_disabled_dependencies_do_not_connect(runtime):
    assert runtime.rate_limiter.client is None
    assert await runtime.rate_limiter.health() == "disabled"
    await runtime.rate_limiter.check("alice", "chat")
    with pytest.raises(AppError) as exc:
        await MCPReader(runtime.settings, runtime.metadata).read_chunk(
            "alice", "0" * 32
        )
    assert exc.value.code == "MCP_DISABLED"


async def test_optional_credentials_are_separate_and_special_redis_password_is_encoded():
    from pydantic import SecretStr
    from sqlalchemy.engine import make_url

    options = Settings(
        _env_file=None,
        redis_username=SecretStr("default"),
        redis_password=SecretStr("fake@:/#% password"),
    )
    url = make_url(options.require_redis())
    assert url.password == "fake@:/#% password" and url.username == "default"
    password_only = Settings(
        _env_file=None, redis_password=SecretStr("fake@:/#% password")
    )
    assert make_url(password_only.require_redis()).password == "fake@:/#% password"
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            dev_auth_tokens={"a" * 32: "alice"},
            mcp_auth_tokens={"a" * 32: "alice"},
        )


async def test_configuration_initializer_preserves_existing_credentials_and_is_repeatable(
    tmp_path,
):
    import json

    from dotenv import dotenv_values

    from retrieval_graph.init_foundation import initialize

    path = tmp_path / ".env"
    original = b'DEV_AUTH_TOKENS={"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa":"alice"}\nREDIS_PASSWORD=existing-private-value\n'
    path.write_bytes(original)
    initialize(path)
    once = path.read_bytes()
    assert once.startswith(original)
    assert initialize(path) == [] and path.read_bytes() == once
    data = dotenv_values(path)
    assert data["REDIS_PASSWORD"] == "existing-private-value"
    assert set(json.loads(data["MCP_AUTH_TOKENS"]).values()) == {"alice"}
    assert "a" * 32 not in json.loads(data["MCP_AUTH_TOKENS"])


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.88.128:8010/mcp",
        "https://user:password@example.com/mcp",
        "https://example.com/mcp?token=secret",
        "file:///tmp/server",
    ],
)
async def test_mcp_configuration_refuses_unapproved_plaintext_or_embedded_credentials(
    url,
):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, mcp_server_url=url)


async def seed(client, runtime):
    await runtime.ingest("alice", "guide.md", b"Synthetic retention 30 days.")
    from retrieval_graph.storage.models import ChunkRow

    async with runtime.metadata.session() as session:
        cid = await session.scalar(select(ChunkRow.chunk_id))
    return await current_chunk(runtime.metadata, "alice", cid)


async def test_mcp_remote_output_cannot_forge_or_cross_users(
    client, runtime, monkeypatch
):
    block = await seed(client, runtime)
    runtime.settings.mcp_read_enabled = True
    monkeypatch.setattr(MCPReader, "remote", AsyncMock(return_value=block))
    registry = ToolRegistry(runtime, "dense")
    result = await registry.execute(
        "read_chunk", {"chunk_id": block.chunk_id}, user="alice"
    )
    assert result.documents[0].page_content == block.text
    with pytest.raises(AppError) as exc:
        await registry.execute("read_chunk", {"chunk_id": block.chunk_id}, user="bob")
    assert exc.value.code == "TOOL_NOT_FOUND"
    monkeypatch.setattr(
        MCPReader,
        "remote",
        AsyncMock(return_value=block.model_copy(update={"text": "forged"})),
    )
    with pytest.raises(AppError) as exc:
        await registry.execute("read_chunk", {"chunk_id": block.chunk_id}, user="alice")
    assert exc.value.code == "MCP_RESPONSE_INVALID"


async def test_deleted_reimported_sources_do_not_revive_from_mcp(
    client, runtime, monkeypatch
):
    block = await seed(client, runtime)
    runtime.settings.mcp_read_enabled = True
    monkeypatch.setattr(MCPReader, "remote", AsyncMock(return_value=block))
    await client.delete("/api/documents/" + block.document_id)
    with pytest.raises(AppError) as exc:
        await MCPReader(runtime.settings, runtime.metadata).read_chunk(
            "alice", block.chunk_id
        )
    assert exc.value.code == "TOOL_NOT_FOUND"
    await runtime.ingest("alice", "guide.md", b"Synthetic retention 30 days.")
    with pytest.raises(AppError) as exc:
        await MCPReader(runtime.settings, runtime.metadata).read_chunk(
            "alice", block.chunk_id
        )
    assert exc.value.code == "MCP_RESPONSE_INVALID"


async def test_mcp_failure_is_redacted_and_does_not_fall_back_silently(
    client, runtime, monkeypatch
):
    block = await seed(client, runtime)
    runtime.settings.mcp_read_enabled = True
    monkeypatch.setattr(
        MCPReader, "remote", AsyncMock(side_effect=RuntimeError("secret-token"))
    )
    with pytest.raises(AppError) as exc:
        await MCPReader(runtime.settings, runtime.metadata).read_chunk(
            "alice", block.chunk_id
        )
    assert exc.value.code == "MCP_UNAVAILABLE" and "secret-token" not in str(exc.value)


@pytest.mark.parametrize(
    "status,headers,content",
    [
        (302, {"location": "https://other.invalid"}, b""),
        (200, {"content-encoding": "gzip"}, b"compressed"),
        (200, {}, b"x" * 65),
    ],
)
async def test_mcp_transport_blocks_redirect_compression_and_actual_oversize(
    status, headers, content
):
    inner = httpx.MockTransport(
        lambda request: httpx.Response(
            status, headers=headers, stream=httpx.ByteStream(content)
        )
    )
    async with httpx.AsyncClient(transport=LimitedTransport(64, inner)) as client:
        with pytest.raises(AppError) as exc:
            await client.get("https://mcp.invalid")
        assert exc.value.code == "MCP_RESPONSE_INVALID"
