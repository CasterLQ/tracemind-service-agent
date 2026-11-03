"""Opt in to real MySQL journal locking without any model or vector calls."""

import asyncio
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import delete
from sqlalchemy.engine import make_url

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings
from retrieval_graph.storage.conversations import ConversationStore
from retrieval_graph.storage.models import ConversationRow, MessageRow, TurnRow, utcnow
from retrieval_graph.storage.progress import ProgressStore
from retrieval_graph.storage.sql import MetadataStore

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("TRACEMIND_RUN_CHECKPOINT_INTEGRATION") != "1",
        reason="Explicit dedicated MySQL integration only",
    ),
]


async def test_mysql_progress_locking_fence_and_cleanup():
    dsn = os.getenv("TRACEMIND_TEST_MYSQL_DSN", "")
    if (
        not dsn
        or not (make_url(dsn).database or "").startswith("tracemind_")
        or not (make_url(dsn).database or "").endswith("_test")
    ):
        pytest.fail("Use a dedicated project test DSN; credentials hidden")
    settings = Settings().model_copy(
        update={"mysql_dsn": SecretStr(dsn), "memory_enabled": False}
    )
    metadata = MetadataStore(settings)
    conversations = ConversationStore(metadata)
    progress = ProgressStore(metadata, conversations)
    user = "progress_it_" + uuid4().hex
    try:
        await metadata.health()
        claim = await conversations.claim_turn(
            user, None, uuid4().hex, "hash", "synthetic"
        )
        await asyncio.gather(
            *(progress.append(claim, "planning", {"stage": "route"}) for _ in range(10))
        )
        page = await progress.list_after(user, claim.thread_id, claim.turn_id)
        assert [e["sequence"] for e in page["events"]] == list(range(1, 11))
        async with metadata.session() as session:
            row = await session.get(TurnRow, claim.turn_id)
            row.lease_until = utcnow() - timedelta(seconds=1)
        fresh = await conversations.claim_turn(
            user, None, claim.request_key, "hash", "synthetic"
        )
        with pytest.raises(AppError):
            await progress.append(claim, "planning", {})
        await conversations.complete_turn(
            fresh, {"answer": "synthetic", "citations": []}, []
        )
        await progress.append(fresh, "terminal", {})
        assert (await progress.list_after(user, claim.thread_id, claim.turn_id))[
            "events"
        ][-1]["type"] == "terminal"
        await conversations.begin_delete(user, claim.thread_id)
        await conversations.finish_delete(user, claim.thread_id)
    finally:
        async with metadata.session() as session:
            await session.execute(delete(MessageRow).where(MessageRow.user_id == user))
            await session.execute(delete(TurnRow).where(TurnRow.user_id == user))
            await session.execute(
                delete(ConversationRow).where(ConversationRow.user_id == user)
            )
        await metadata.close()
