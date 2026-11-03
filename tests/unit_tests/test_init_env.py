"""Protect private local configuration from accidental overwrite."""

import json

from retrieval_graph.init_env import initialize


def test_generate_private_tokens_without_overwriting(tmp_path):
    (tmp_path / ".env.example").write_text(
        "DEV_AUTH_TOKENS={}\nCHAT_API_KEY=\n", encoding="utf-8"
    )
    assert initialize(tmp_path)
    original = (tmp_path / ".env").read_bytes()
    first_line = original.decode().splitlines()[0].split("=", 1)[1]
    tokens = json.loads(first_line)
    assert len(tokens) == 2 and all(len(token) >= 24 for token in tokens)
    assert not initialize(tmp_path)
    assert (tmp_path / ".env").read_bytes() == original
