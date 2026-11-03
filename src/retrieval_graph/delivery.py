"""Validate local launch prerequisites without model calls or implicit migrations."""

import argparse
import asyncio
import json
import socket
import sys
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from pydantic import ValidationError

from retrieval_graph.errors import AppError
from retrieval_graph.rate_limit import RateLimiter
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CheckpointAdapter
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.tools.mcp_client import MCPReader


def configuration_report(settings: Settings) -> dict[str, Any]:
    """Report field names and effective features, never configured secret values."""
    missing: list[str] = []
    invalid: list[str] = []
    if (
        not settings.mysql_dsn.get_secret_value()
        and not settings.db_user.get_secret_value()
    ):
        missing.append("DB_USER or MYSQL_DSN")
    else:
        try:
            settings.require_storage()
        except AppError:
            invalid.append("MYSQL_DSN or DB_* configuration")
    for kind in ("chat", "embedding"):
        for suffix in ("base_url", "model", "api_key"):
            value = getattr(settings, kind + "_" + suffix)
            if hasattr(value, "get_secret_value"):
                value = value.get_secret_value()
            if not value or value == "replace-me":
                missing.append((kind + "_" + suffix).upper())
        if not any(field.startswith(kind.upper() + "_") for field in missing):
            try:
                settings.require_provider(kind)
            except AppError:
                invalid.append(kind.upper() + " configuration")
    if not settings.dev_auth_tokens:
        missing.append("DEV_AUTH_TOKENS")
    if settings.observability_enabled:
        for package in ("opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"):
            try:
                version(package)
            except PackageNotFoundError:
                missing.append("observability extra: " + package)
    if not settings.embedding_dimension:
        missing.append("EMBEDDING_DIMENSION")
    if settings.mcp_read_enabled and not set(
        settings.dev_auth_tokens.values()
    ).issubset(set(settings.mcp_auth_tokens.values())):
        invalid.append("MCP_AUTH_TOKENS must cover enabled API users")
    return {
        "status": "ready" if not missing and not invalid else "not_ready",
        "missing_fields": missing,
        "invalid_fields": invalid,
        "memory_enabled": settings.memory_enabled,
        "rate_limit_enabled": settings.rate_limit_enabled,
        "mcp_read_enabled": settings.mcp_read_enabled,
        "agent_policy": settings.agent_policy,
        "observability_enabled": settings.observability_enabled,
        "workers": 1,
        "model_calls": 0,
    }


def port_available(host: str, port: int) -> bool:
    """Try binding the requested local address without contacting or stopping its owner."""
    try:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        with socket.socket(family, socket.SOCK_STREAM) as listener:
            listener.bind((host, port))
        return True
    except OSError:
        return False


async def dependencies(settings: Settings) -> dict[str, str]:
    """Check project schemas and live storage without creating tables or collections."""

    async def sql() -> str:
        store = MetadataStore(settings)
        try:
            await store.health()
            return "ready"
        except AppError as exc:
            return exc.code
        finally:
            await store.close()

    async def checkpoint() -> str:
        adapter = None
        try:
            adapter = await CheckpointAdapter.open(settings)
            await adapter.health()
            return "ready"
        except AppError as exc:
            return exc.code
        finally:
            if adapter is not None:
                await adapter.close()

    async def vector() -> str:
        store = MilvusStore(settings)
        try:
            await store.health()
            return "ready"
        except AppError as exc:
            return exc.code
        finally:
            await store.close()

    results = await asyncio.gather(
        sql(), checkpoint(), vector(), return_exceptions=True
    )
    report = {
        key: value if isinstance(value, str) else "DEPENDENCY_UNAVAILABLE"
        for key, value in zip(("mysql", "checkpoint", "milvus"), results)
    }
    if settings.rate_limit_enabled:
        limiter = RateLimiter(settings)
        try:
            await limiter.health()
            report["redis"] = "ready"
        except AppError as exc:
            report["redis"] = exc.code
        finally:
            await limiter.close()
    if settings.mcp_read_enabled:
        metadata = MetadataStore(settings)
        try:
            await MCPReader(settings, metadata).health()
            report["mcp"] = "ready"
        except AppError as exc:
            report["mcp"] = exc.code
        finally:
            await metadata.close()
    return report


def main() -> None:
    """Exit nonzero with redacted actionable configuration or dependency failures."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host", choices=["127.0.0.1", "0.0.0.0", "::1", "::"], default="127.0.0.1"
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    try:
        settings = Settings()
        result = configuration_report(settings)
        if not port_available(args.host, args.port):
            result.update(status="not_ready", port_status="PORT_IN_USE")
        if result["status"] == "ready":
            result["dependencies"] = asyncio.run(dependencies(settings))
            if any(value != "ready" for value in result["dependencies"].values()):
                result["status"] = "not_ready"
    except ValidationError as exc:
        fields = {
            str(error["loc"][0]).upper()
            for error in exc.errors(include_input=False, include_url=False)
            if error["loc"] and error["loc"][0] in Settings.model_fields
        }
        result = {
            "status": "not_ready",
            "code": "CONFIG_INVALID",
            "invalid_fields": sorted(fields),
            "model_calls": 0,
        }
    except Exception:
        result = {"status": "not_ready", "code": "PREFLIGHT_FAILED", "model_calls": 0}
    sys.stdout.write(json.dumps(result, ensure_ascii=True) + "\n")
    if result["status"] != "ready":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
