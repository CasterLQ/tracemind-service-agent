"""Probe real MySQL checkpoints and conversation concurrency without model calls."""

import asyncio
import json
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic
from uuid import uuid4

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.base import empty_checkpoint
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from retrieval_graph.bootstrap import bootstrap
from retrieval_graph.context.calls import CallBudget
from retrieval_graph.errors import AppError
from retrieval_graph.graph import build_graph
from retrieval_graph.graph_context import GraphContext, current_execution
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import ConversationRow, MessageRow, TurnRow
from retrieval_graph.storage.sql import MetadataStore


class NoModels:
    """Make accidental supplier calls fail in this explicit storage-only probe."""

    async def embed(self, texts):
        """Disallow vectorization in a checkpoint compatibility probe."""
        raise AssertionError("Storage probe must not call models")

    async def complete(self, messages, *, json_output=False, max_output_tokens=None):
        """Disallow chat in a checkpoint compatibility probe."""
        raise AssertionError("Storage probe must not call models")

    async def close(self):
        """Own no external resources."""


async def run_probe(settings: Settings) -> dict:
    """Use a dedicated test DB, unique user and scoped cleanup."""
    url = make_url(settings.require_storage())
    if not (
        url.drivername == "mysql+asyncmy"
        and (url.database or "").startswith("tracemind_")
        and (url.database or "").endswith("_test")
    ):
        raise AppError(
            "TEST_DB_REQUIRED", "Probe requires a tracemind_*_test database."
        )
    await bootstrap(settings, Path.cwd())
    metadata = MetadataStore(settings)
    runtime = RagRuntime(settings, metadata, MilvusStore(settings), NoModels())
    user = "cp_probe_" + uuid4().hex
    checks = []
    try:
        await runtime.open()
        store = runtime.conversations
        first = await store.claim_turn(user, None, uuid4().hex, "digest", "hello")
        cfg = {"configurable": {"thread_id": first.checkpoint_key, "checkpoint_ns": ""}}
        ctx = GraphContext(
            runtime, user, "dense", CallBudget(12), monotonic() + 120, first
        )
        token = current_execution.set(ctx)
        try:
            cp = empty_checkpoint()
            cp["channel_values"] = {
                "probe": [HumanMessage(content="synthetic payload")]
            }
            cp["channel_versions"] = {"probe": "1"}
            written = await runtime.checkpoints.aput(
                cfg, cp, {"source": "input", "step": 0, "parents": {}}, {"probe": "1"}
            )
            await runtime.checkpoints.aput_writes(
                written, [("probe", "synthetic pending write")], "probe-task"
            )
            found = await runtime.checkpoints.aget_tuple(written)
            assert (
                found.pending_writes
                and found.checkpoint["channel_values"]["probe"][0].content
                == "synthetic payload"
            )
            assert len([x async for x in runtime.checkpoints.alist(cfg)]) == 1
            checks += ["message_serialization", "pending_writes", "list"]
            await runtime.checkpoints.delete_owned([first.checkpoint_key])
            assert await runtime.checkpoints.aget_tuple(cfg) is None
            graph = build_graph(runtime.checkpoints, interrupt_after=["agent_route"])
            await graph.ainvoke(
                {
                    "messages": [
                        HumanMessage(
                            content="hello",
                            id=sha256((first.turn_id + ":human").encode()).hexdigest()[
                                :32
                            ],
                        )
                    ]
                },
                cfg,
                context=ctx,
            )
            assert (await graph.aget_state(cfg)).next == ("agent_answer",)
            await runtime.checkpoints.close()
            runtime.checkpoints = None
            await runtime.open()
            result = await runtime.app_graph.ainvoke(None, cfg, context=ctx)
            assert result["reason"] == "direct"
            await store.complete_turn(
                first, {"answer": str(result["messages"][-1].content)}, []
            )
            checks += ["application_graph_resume_after_reconnect", "zero_model_calls"]
        finally:
            current_execution.reset(token)
        races = await asyncio.gather(
            store.claim_turn(user, first.thread_id, uuid4().hex, "one", "one"),
            store.claim_turn(user, first.thread_id, uuid4().hex, "two", "two"),
            return_exceptions=True,
        )
        winners = [r for r in races if not isinstance(r, BaseException)]
        losers = [r for r in races if isinstance(r, AppError) and r.code == "TURN_BUSY"]
        assert len(winners) == len(losers) == 1, str(
            [getattr(r, "code", type(r).__name__) for r in races]
        )
        winner = winners[0]
        await store.complete_turn(winner, {"answer": "😀" * 20000}, [])
        replay = await store.claim_turn(
            user, first.thread_id, winner.request_key, winner.request_hash, "unused"
        )
        assert replay.replay and len(replay.response["answer"]) == 20000
        checks += [
            "mysql_concurrent_turn_claim",
            "mediumtext_80000_utf8_bytes",
            "committed_replay",
        ]
        return {"status": "passed", "checks": checks, "models_called": False}
    finally:
        async with metadata.session() as session:
            keys = list(
                (
                    await session.scalars(
                        select(TurnRow.checkpoint_key).where(TurnRow.user_id == user)
                    )
                ).all()
            )
        if runtime.checkpoints is not None:
            await runtime.checkpoints.delete_owned(keys)
        async with metadata.session() as session:
            for model in (MessageRow, TurnRow, ConversationRow):
                await session.execute(delete(model).where(model.user_id == user))
        await runtime.close()


def main() -> None:
    """Read credentials locally and print only safe compatibility results."""
    settings = Settings()
    settings = settings.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(settings.require_storage())
                .set(database="tracemind_rag_test")
                .render_as_string(hide_password=False)
            )
        }
    )
    try:
        report = asyncio.run(run_probe(settings))
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "failed", "code": getattr(exc, "code", type(exc).__name__)}
            ) + "\n"
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(report) + "\n")


if __name__ == "__main__":
    main()
