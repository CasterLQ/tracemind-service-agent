"""Expose one authenticated read-only block tool as a separate MCP service."""

import argparse
import hmac
import json
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Any
from urllib.parse import urlsplit

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ContentBlock, Tool, ToolAnnotations
from pydantic import AnyHttpUrl, Field, ValidationError

from retrieval_graph.settings import Settings
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.tools.mcp_client import MCPChunk, current_chunk
from retrieval_graph.tools.registry import ReadArguments


class ReadOnlyServer(FastMCP[Any]):
    """Enforce closed argument schemas through the SDK's public extension methods."""

    async def list_tools(self) -> list[Tool]:
        """Advertise one closed schema rather than silently ignoring extra identity fields."""
        return [
            tool.model_copy(
                update={
                    "inputSchema": {**tool.inputSchema, "additionalProperties": False}
                }
            )
            for tool in await super().list_tools()
        ]

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> Sequence[ContentBlock] | dict[str, Any]:
        """Reject unknown tools and extra parameters before any source read."""
        if name != "read_chunk":
            raise ToolError("TOOL_NOT_ALLOWED")
        try:
            args = ReadArguments.model_validate(arguments).model_dump()
        except ValidationError:
            raise ToolError("TOOL_ARGUMENTS") from None
        return await super().call_tool(name, args)


class ProjectTokens:
    """Accept only separately provisioned MCP credentials for this resource."""

    def __init__(self, settings: Settings) -> None:
        """Retain trusted server configuration, not model-provided identities."""
        self.settings = settings

    async def verify_token(self, token: str) -> AccessToken | None:
        """Bind the request context to the token's configured owner."""
        for expected, user in self.settings.mcp_auth_tokens.items():
            if hmac.compare_digest(token.encode(), expected.encode()):
                return AccessToken(
                    token=token,
                    client_id=user,
                    scopes=["read:chunk"],
                    resource=self.settings.mcp_server_url,
                )
        return None


def make_server(
    settings: Settings, metadata: MetadataStore | None = None
) -> FastMCP[Any]:
    """Construct a stateless service with no model, vector or write dependencies."""
    if not settings.mcp_auth_tokens:
        raise ValueError("MCP_AUTH_TOKENS is required")
    owned = metadata is None
    store = metadata or MetadataStore(settings)
    endpoint = urlsplit(settings.mcp_server_url)

    @asynccontextmanager
    async def lifespan(server: FastMCP[Any]) -> AsyncIterator[dict[str, Any]]:
        try:
            await store.health()
            yield {}
        finally:
            if owned:
                await store.close()

    server: FastMCP[Any] = ReadOnlyServer(
        "TraceMind read-only sources",
        host=endpoint.hostname if endpoint.hostname in {"127.0.0.1", "::1"} else "127.0.0.1",
        port=endpoint.port or 8010,
        streamable_http_path=endpoint.path or "/mcp",
        stateless_http=True,
        json_response=True,
        max_request_body_size=16384,
        log_level="WARNING",
        token_verifier=ProjectTokens(settings),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(settings.mcp_server_url),
            resource_server_url=AnyHttpUrl(settings.mcp_server_url),
            required_scopes=["read:chunk"],
            validate_token_resource=True,
        ),
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[endpoint.netloc],
            allowed_origins=[f"{endpoint.scheme}://{endpoint.netloc}"],
        ),
        lifespan=lifespan,
    )

    @server.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    async def read_chunk(
        chunk_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")],
    ) -> MCPChunk:
        """Read one current extracted block belonging to the authenticated user."""
        access = get_access_token()
        if access is None:
            raise ToolError("SOURCE_UNAVAILABLE")
        try:
            chunk = await current_chunk(store, access.client_id, chunk_id)
            if chunk is None:
                raise ToolError("SOURCE_UNAVAILABLE")
            return chunk
        except Exception:
            raise ToolError("SOURCE_UNAVAILABLE") from None

    return server


def main() -> None:
    """Run only an explicitly started loopback MCP process; never mutate schemas."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    try:
        make_server(Settings()).run(transport="streamable-http")
    except Exception:
        sys.stdout.write(
            json.dumps({"status": "not_ready", "code": "MCP_CONFIG_OR_STORAGE"}) + "\n"
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
