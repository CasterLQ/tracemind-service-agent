"""Verify C1/C2 across independent local HTTP processes and real configured services."""

import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
import uvicorn
from pydantic import SecretStr
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url

from retrieval_graph.api.app import create_app
from retrieval_graph.bootstrap import bootstrap
from retrieval_graph.errors import AppError
from retrieval_graph.graph import build_graph
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CheckpointAdapter
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import (
    ChunkRow,
    ConversationRow,
    DocumentRow,
    MessageRow,
    TurnRow,
)
from retrieval_graph.storage.sql import MetadataStore


def serve(port: int) -> None:
    """Install a test-only graph interruption without a production feature flag."""
    app = create_app()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            if (
                os.getenv("C12_TEST_PAUSE") in {"act", "verify"}
                and app.state.runtime is not None
            ):
                r = app.state.runtime
                r.app_graph = build_graph(
                    r.checkpoints,
                    interrupt_after=["agent_" + os.environ["C12_TEST_PAUSE"]],
                )
            yield

    app.router.lifespan_context = lifespan
    uvicorn.run(
        app, host="127.0.0.1", port=port, log_level="critical", access_log=False
    )


def checked(response: httpx.Response, expected: int = 200) -> dict:
    """Fail with safe API codes, never raw HTTP requests or credentials."""
    if response.status_code != expected:
        raise AppError(
            response.json().get("error", {}).get("code", "HTTP_ERROR"),
            "C12 HTTP acceptance failed.",
        )
    return response.json()


async def run(report_dir: Path | None = None) -> dict:
    """Reuse only project test resources and clean this run's synthetic records."""
    base = Settings()
    run_id = uuid4().hex[:12]
    users = ["c12_" + run_id + x for x in ("_a", "_b")]
    tokens = [token_urlsafe(32), token_urlsafe(32)]
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(base.require_storage())
                .set(database="tracemind_rag_test")
                .render_as_string(hide_password=False)
            ),
            "dev_auth_tokens": dict(zip(tokens, users, strict=True)),
            "milvus_collection": "tracemind_test_c12_" + run_id,
            "memory_enabled": False,
        }
    )
    await bootstrap(settings, Path.cwd())
    env = os.environ.copy()
    env.update(
        MYSQL_DSN=settings.require_storage(),
        DEV_AUTH_TOKENS=json.dumps(settings.dev_auth_tokens),
        MILVUS_COLLECTION=settings.milvus_collection,
        LANGSMITH_TRACING="false",
        MEMORY_ENABLED="false",
    )
    processes: list[subprocess.Popen] = []
    logs = []
    folder = report_dir or Path("private-evidence")
    folder.mkdir(exist_ok=True)
    report = {
        "status": "not_completed",
        "synthetic_only": True,
        "phase": "startup",
        "checks": [],
    }
    active = None
    client = None

    async def stop():
        nonlocal active, client
        if client is not None:
            await client.aclose()
            client = None
        if active is not None:
            if active.poll() is None:
                active.terminate()
                try:
                    await asyncio.to_thread(active.wait, 10)
                except subprocess.TimeoutExpired:
                    active.kill()
                    await asyncio.to_thread(active.wait, 5)
            active = None

    async def start(pause=False):
        nonlocal active, client
        await stop()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        log = (folder / f"c12-http-process-{len(processes)}.log").open("wb")
        logs.append(log)
        child_env = {**env, "C12_TEST_PAUSE": "act" if pause is True else pause or ""}
        active = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--serve",
                "--port",
                str(port),
            ],
            env=child_env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        processes.append(active)
        client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            trust_env=False,
            timeout=settings.request_timeout_seconds + 10,
            headers={"Authorization": "Bearer " + tokens[0]},
        )
        for _ in range(200):
            if active.poll() is not None:
                raise AppError("STARTUP_FAILED", "C12 child process exited.")
            try:
                health = await client.get("/health")
                if health.status_code == 200:
                    assert health.json()["checkpoint_backend"] == "mysql"
                    return
            except httpx.ConnectError:
                pass
            await asyncio.sleep(0.1)
        raise AppError("STARTUP_TIMEOUT", "C12 child did not become ready.")

    try:
        await start()
        report["phase"] = "initial_turn"
        source = checked(
            await client.post(
                "/api/documents",
                files={
                    "file": (
                        "c12.md",
                        "# 合成资料\n机房空调设定为24摄氏度。设备校准周期为17天。".encode(),
                    )
                },
            ),
            201,
        )
        key = uuid4().hex
        oversized = await client.post("/api/chat", json={"message": "界" * 3000})
        assert (
            oversized.status_code == 413
            and oversized.json()["error"]["code"] == "CONTEXT_LIMIT"
        )
        metadata = MetadataStore(settings)
        try:
            async with metadata.session() as session:
                assert not any(
                    (
                        await session.scalars(
                            select(TurnRow.chat_calls).where(
                                TurnRow.user_id == users[0]
                            )
                        )
                    ).all()
                )
        finally:
            await metadata.close()
        report["checks"].append("mandatory_context_limit_before_model_call")
        body = {
            "message": "机房空调设定为多少摄氏度？",
            "retrieval_mode": "hybrid_rerank",
        }
        first = checked(
            await client.post("/api/chat", json=body, headers={"Idempotency-Key": key})
        )
        assert "24" in first["answer"] and first["citations"]
        replay = checked(
            await client.post("/api/chat", json=body, headers={"Idempotency-Key": key})
        )
        assert replay == first
        report["checks"].append("idempotent_committed_response")
        thread = first["thread_id"]
        assert (
            len(
                checked(await client.get(f"/api/conversations/{thread}/messages"))[
                    "messages"
                ]
            )
            == 2
        )
        await start()
        report["phase"] = "restart_followup"
        followup = checked(
            await client.post(
                "/api/chat",
                json={"message": "用一句话重复这个设定温度。", "thread_id": thread},
            )
        )
        assert "24" in followup["answer"] and followup["citations"]
        assert (
            len(
                checked(await client.get(f"/api/conversations/{thread}/messages"))[
                    "messages"
                ]
            )
            == 4
        )
        report["checks"].append("original_thread_followup_after_process_restart")
        headers_b = {"Authorization": "Bearer " + tokens[1]}
        assert (
            await client.get(f"/api/conversations/{thread}/messages", headers=headers_b)
        ).status_code == 404
        assert (
            await client.delete(f"/api/conversations/{thread}", headers=headers_b)
        ).status_code == 404
        report["checks"].append("user_thread_message_delete_isolation")
        await start(pause=True)
        report["phase"] = "safe_interrupt"
        paused_key = uuid4().hex
        paused_body = {"message": "设备校准周期是多少天？", "retrieval_mode": "hybrid"}
        paused = await client.post(
            "/api/chat", json=paused_body, headers={"Idempotency-Key": paused_key}
        )
        assert (
            paused.status_code == 409
            and paused.json()["error"]["code"] == "TURN_INTERRUPTED"
        )
        metadata = MetadataStore(settings)
        try:
            async with metadata.session() as session:
                turn = await session.scalar(
                    select(TurnRow).where(
                        TurnRow.user_id == users[0], TurnRow.request_key == paused_key
                    )
                )
                assert turn.step_count == 1
                key_cp = turn.checkpoint_key
                row = (
                    await session.execute(
                        text("SELECT metadata FROM checkpoints WHERE thread_id=:key"),
                        {"key": key_cp},
                    )
                ).first()
                assert row is not None
                serialized = json.dumps(row[0], default=str)
                assert all(
                    s not in serialized
                    for s in (
                        "rag_runtime",
                        "chat_budget",
                        "api_key",
                        "__pregel_runtime",
                    )
                )
        finally:
            await metadata.close()
        await start()
        report["phase"] = "checkpoint_resume"
        resumed = checked(
            await client.post(
                "/api/chat", json=paused_body, headers={"Idempotency-Key": paused_key}
            )
        )
        assert (
            "17" in resumed["answer"]
            and resumed["citations"]
            and resumed["agent_steps"] == 1
        )
        assert (
            len(
                checked(
                    await client.get(
                        f"/api/conversations/{resumed['thread_id']}/messages"
                    )
                )["messages"]
            )
            == 2
        )
        report["checks"] += [
            "mysql_checkpoint_resume_in_fresh_process",
            "action_count_not_reset",
            "no_duplicate_messages",
            "checkpoint_metadata_has_no_live_dependencies",
        ]
        await start(pause="verify")
        stale_key = uuid4().hex
        assert (
            await client.post(
                "/api/chat", json=paused_body, headers={"Idempotency-Key": stale_key}
            )
        ).status_code == 409
        metadata = MetadataStore(settings)
        try:
            async with metadata.session() as session:
                before_calls = await session.scalar(
                    select(TurnRow.chat_calls).where(
                        TurnRow.user_id == users[0], TurnRow.request_key == stale_key
                    )
                )
        finally:
            await metadata.close()
        checked(await client.delete("/api/documents/" + source["document_id"]))
        await start()
        report["phase"] = "stale_evidence_recovery"
        stale = checked(
            await client.post(
                "/api/chat", json=paused_body, headers={"Idempotency-Key": stale_key}
            )
        )
        assert not stale["citations"] and stale["reason"] in {
            "no_evidence",
            "invalid_or_stale_citation",
        }
        metadata = MetadataStore(settings)
        try:
            async with metadata.session() as session:
                after_calls = await session.scalar(
                    select(TurnRow.chat_calls).where(
                        TurnRow.user_id == users[0], TurnRow.request_key == stale_key
                    )
                )
            assert before_calls == after_calls
        finally:
            await metadata.close()
        report["checks"].append(
            "deleted_evidence_not_resent_to_models_after_verify_resume"
        )
        replay_stale = await client.post(
            "/api/chat", json=body, headers={"Idempotency-Key": key}
        )
        assert (
            replay_stale.status_code == 409
            and replay_stale.json()["error"]["code"] == "RESULT_STALE"
        )
        report["checks"].append(
            "deleted_evidence_not_revived_by_checkpoint_or_response_cache"
        )
        for item in checked(await client.get("/api/conversations"))["conversations"]:
            checked(await client.delete("/api/conversations/" + item["thread_id"]))
        report["checks"].append("conversation_messages_and_checkpoints_delete")
        report.update(
            status="passed",
            phase="completed",
            process_count=len(processes),
            distinct_processes=len({p.pid for p in processes}),
        )
    except BaseException as exc:
        report["failure_code"] = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        await stop()
        for log in logs:
            log.close()
        metadata, vectors = MetadataStore(settings), MilvusStore(settings)
        adapter = None
        try:
            async with metadata.session() as session:
                keys = list(
                    (
                        await session.scalars(
                            select(TurnRow.checkpoint_key).where(
                                TurnRow.user_id.in_(users)
                            )
                        )
                    ).all()
                )
            adapter = await CheckpointAdapter.open(settings)
            await adapter.delete_owned(keys)
            async with metadata.session() as session:
                for model in (
                    MessageRow,
                    TurnRow,
                    ChunkRow,
                    DocumentRow,
                    ConversationRow,
                ):
                    await session.execute(delete(model).where(model.user_id.in_(users)))
            report["sql_checkpoint_cleanup"] = "completed"
            if await vectors._call(
                "has_collection", collection_name=settings.milvus_collection
            ):
                info = await vectors._call(
                    "describe_collection", collection_name=settings.milvus_collection
                )
                assert (
                    info.get("description")
                    == f"tracemind:v1:{settings.embedding_version}"
                )
                await vectors._call(
                    "drop_collection", collection_name=settings.milvus_collection
                )
            report["collection_cleanup"] = "completed"
        finally:
            if adapter is not None:
                await adapter.close()
            await metadata.close()
            await vectors.close()
            (folder / "live-c12.json").write_text(
                json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
            )
    return report


def main() -> None:
    """Run only a loopback worker or the explicit real-service acceptance."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    if args.serve:
        serve(args.port)
        return
    try:
        result = asyncio.run(run())
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "status": "not_completed",
                    "code": getattr(exc, "code", type(exc).__name__),
                }
            )
            + "\n"
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
