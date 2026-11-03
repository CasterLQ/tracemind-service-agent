"""Initialize private local configuration without overwriting existing secrets."""

import json
import secrets
import sys
from pathlib import Path


def initialize(directory: Path) -> bool:
    """Create .env exclusively; keep an existing file byte-for-byte unchanged."""
    target = directory / ".env"
    if target.exists():
        return False
    text = (directory / ".env.example").read_text(encoding="utf-8")
    tokens = {
        secrets.token_urlsafe(32): "local-user",
        secrets.token_urlsafe(32): "second-user",
    }
    text = text.replace("DEV_AUTH_TOKENS={}", "DEV_AUTH_TOKENS=" + json.dumps(tokens))
    try:
        with target.open("x", encoding="utf-8") as stream:
            stream.write(text)
    except FileExistsError:
        return False
    return True


def main() -> None:
    """Print status only; never print the generated tokens."""
    try:
        created = initialize(Path.cwd())
        sys.stdout.write(
            "Created private .env; fill credentials locally.\n"
            if created
            else "Existing .env preserved; no values printed.\n"
        )
    except OSError:
        sys.stderr.write(
            "Run this command from the project root containing .env.example.\n"
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
