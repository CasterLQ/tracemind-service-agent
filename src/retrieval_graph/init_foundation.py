"""Append optional foundation settings without overwriting existing local values."""

import json
import sys
from pathlib import Path
from secrets import token_urlsafe
from typing import Any

from dotenv import dotenv_values

from retrieval_graph.settings import Settings


def initialize(path: Path) -> list[str]:
    """Generate independent MCP tokens for existing API users, never print them."""
    if not path.is_file():
        raise ValueError("Initialize the project .env first")
    existing = dotenv_values(path)
    options: dict[str, Any] = {"_env_file": path}
    settings = Settings(**options)
    if not settings.dev_auth_tokens:
        raise ValueError("Configure DEV_AUTH_TOKENS first")
    defaults = {
        "RATE_LIMIT_ENABLED": "false",
        "REDIS_URL": "",
        "REDIS_HOST": "192.168.88.128",
        "REDIS_PORT": "6379",
        "REDIS_DB": "0",
        "REDIS_USERNAME": "",
        "REDIS_PASSWORD": "",
        "REDIS_NAMESPACE": "tracemind:rate:v1",
        "RATE_LIMIT_WINDOW_SECONDS": "60",
        "RATE_LIMIT_CHAT": "20",
        "RATE_LIMIT_UPLOAD": "5",
        "MCP_READ_ENABLED": "false",
        "MCP_SERVER_URL": "http://127.0.0.1:8010/mcp",
        "MCP_TIMEOUT_SECONDS": "3",
        "MCP_AUTH_TOKENS": json.dumps(
            {
                token_urlsafe(32): user
                for user in sorted(set(settings.dev_auth_tokens.values()))
            }
        ),
    }
    added = [key for key in defaults if key not in existing]
    if added:
        with path.open("ab") as output:
            output.write(
                (
                    "\n# Optional Redis/MCP foundation. Secrets stay local.\n"
                    + "\n".join(f"{key}={defaults[key]}" for key in added)
                    + "\n"
                ).encode("utf-8")
            )
    return added


def main() -> None:
    """Report only added field names, never token or password values."""
    try:
        added = initialize(Path(".env"))
        sys.stdout.write(
            json.dumps(
                {
                    "status": "ready",
                    "added_fields": added,
                    "existing_values_overwritten": False,
                }
            )
            + "\n"
        )
    except Exception:
        sys.stdout.write('{"status":"not_ready","code":"FOUNDATION_CONFIG_REQUIRED"}\n')
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
