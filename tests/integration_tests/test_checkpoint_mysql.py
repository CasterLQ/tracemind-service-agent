"""Opt in to real MySQL storage tests with zero supplier model calls."""

import os

import pytest
from pydantic import SecretStr

from retrieval_graph.settings import Settings

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("TRACEMIND_RUN_CHECKPOINT_INTEGRATION") != "1",
        reason="Enable the dedicated MySQL checkpoint integration explicitly",
    ),
]


async def test_mysql_checkpoint_and_conversation_concurrency():
    from scripts.check_checkpoint import run_probe

    dsn = os.getenv("TRACEMIND_TEST_MYSQL_DSN")
    if not dsn:
        pytest.fail("Configure TRACEMIND_TEST_MYSQL_DSN without printing credentials")
    settings = Settings().model_copy(update={"mysql_dsn": SecretStr(dsn)})
    report = await run_probe(settings)
    assert report["status"] == "passed" and report["models_called"] is False
