"""Accept C3 using isolated synthetic users and real MySQL/model HTTP processes."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import delete, func, select
from sqlalchemy.engine import make_url

from retrieval_graph.bootstrap import bootstrap
from retrieval_graph.errors import AppError
from retrieval_graph.memory_policy import Candidate
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CheckpointAdapter
from retrieval_graph.storage.conversations import ConversationStore
from retrieval_graph.storage.memories import MemoryStore
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import (
    ChunkRow,
    ConversationRow,
    DocumentRow,
    MemoryRow,
    MemorySettingsRow,
    MessageRow,
    TurnRow,
)
from retrieval_graph.storage.sql import MetadataStore
from scripts.live_c12 import checked


async def run(report_dir: Path | None = None) -> dict:
    """Run bounded live checks; clean only resources belonging to this invocation."""
    base = Settings()
    run_id = uuid4().hex[:12]
    users = ["c3_" + run_id + suffix for suffix in ("_a", "_b", "_race")]
    tokens = [token_urlsafe(32), token_urlsafe(32)]
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(base.require_storage())
                .set(database="tracemind_rag_test")
                .render_as_string(hide_password=False)
            ),
            "dev_auth_tokens": dict(zip(tokens, users[:2], strict=True)),
            "milvus_collection": "tracemind_test_c3_" + run_id,
            "memory_enabled": True,
        }
    )
    metadata = MetadataStore(settings)
    vectors = MilvusStore(settings)
    adapter = None
    active = None
    client = None
    logs = []
    processes = []
    folder = report_dir or Path("private-evidence")
    folder.mkdir(exist_ok=True)
    receipt = folder / f"live-c3-{run_id}.json"
    report = {
        "status": "not_completed",
        "phase": "migration",
        "synthetic_only": True,
        "checks": [],
        "receipt": str(receipt),
    }
    env = {
        **os.environ,
        "MYSQL_DSN": settings.require_storage(),
        "DEV_AUTH_TOKENS": json.dumps(settings.dev_auth_tokens),
        "MILVUS_COLLECTION": settings.milvus_collection,
        "MEMORY_ENABLED": "true",
        "LANGSMITH_TRACING": "false",
    }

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

    async def start(pause=""):
        nonlocal active, client
        await stop()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        log = (folder / f"c3-{run_id}-process-{len(processes)}.log").open("wb")
        logs.append(log)
        active = subprocess.Popen(
            [sys.executable, "-m", "scripts.live_c12", "--serve", "--port", str(port)],
            env={**env, "C12_TEST_PAUSE": pause},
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
                raise AppError("STARTUP_FAILED", "C3 child process exited.")
            try:
                if (await client.get("/health")).status_code == 200:
                    return
            except httpx.ConnectError:
                pass
            await asyncio.sleep(0.1)
        raise AppError("STARTUP_TIMEOUT", "C3 child process did not become ready.")

    try:
        await bootstrap(settings, Path.cwd())
        # Actual InnoDB locking: only one of two equally old consent snapshots may write.
        report["phase"] = "mysql_concurrency"
        store = ConversationStore(metadata)
        memories = MemoryStore(metadata)
        await memories.set_enabled(users[2], True)
        claims = [
            await store.claim_turn(
                users[2], None, uuid4().hex, "synthetic", "请记住：回答简洁"
            )
            for _ in range(2)
        ]
        for claim in claims:
            await store.prepare_memory(claim, None, "回答简洁")
        item = Candidate(
            type="preference", key="response_style", value="简洁", confidence=0.95
        )
        outcomes = await asyncio.gather(
            *[
                store.complete_turn(
                    c,
                    {"answer": "pending"},
                    [],
                    memories=[item],
                    memory_source="回答简洁",
                    memory_only=True,
                )
                for c in claims
            ],
            return_exceptions=True,
        )
        assert sum(o is None for o in outcomes) == 1
        assert (
            sum(
                isinstance(o, AppError) and o.code == "MEMORY_CHANGED" for o in outcomes
            )
            == 1
        )
        report["checks"].append("mysql_concurrent_memory_write_fences_old_version")
        await start()
        report["phase"] = "explicit_memory"
        assert not checked(await client.get("/api/memories/settings"))["enabled"]
        checked(await client.put("/api/memories/settings", json={"enabled": True}))
        unsafe = checked(
            await client.post(
                "/api/chat", json={"message": "请记住：密码为 synthetic-pass"}
            )
        )
        assert unsafe["memory"]["status"] == "rejected" and unsafe["tokens_in"] == 0
        body = {"message": "请记住：默认使用简体中文，回答简洁，数据库使用 MySQL 8.0。"}
        key = uuid4().hex
        first = checked(
            await client.post("/api/chat", json=body, headers={"Idempotency-Key": key})
        )
        assert (
            first["memory"]["status"] == "saved"
            and len(first["memory"]["saved_ids"]) == 3
        )
        assert (
            checked(
                await client.post(
                    "/api/chat", json=body, headers={"Idempotency-Key": key}
                )
            )
            == first
        )
        records = checked(await client.get("/api/memories"))["memories"]
        assert {r["key"] for r in records} == {"language", "response_style", "database"}
        assert all(r["source_message_id"] and r["source_hash"] for r in records)
        report["checks"].extend(
            [
                "real_deepseek_structured_extraction_three_keys",
                "idempotent_memory_save_and_provenance",
                "secret_rejected_before_model",
            ]
        )
        source = checked(
            await client.post(
                "/api/documents",
                files={
                    "file": (
                        "c3.md",
                        "# 合成资料\n机房温度设置为24摄氏度。校准周期为17天。".encode(),
                    )
                },
            ),
            201,
        )
        await start()
        report["phase"] = "restart_recall"
        body = {"message": "资料中机房温度设置为多少摄氏度？"}
        answer_key = uuid4().hex
        answer = checked(
            await client.post(
                "/api/chat", json=body, headers={"Idempotency-Key": answer_key}
            )
        )
        assert (
            answer["citations"]
            and "24" in answer["answer"]
            and answer["memory"]["recalled_ids"]
        )
        assert answer["thread_id"] != first["thread_id"]
        bob = {"Authorization": "Bearer " + tokens[1]}
        assert checked(await client.get("/api/memories", headers=bob))["memories"] == []
        checked(
            await client.delete(
                "/api/memories/" + records[0]["memory_id"], headers=bob
            ),
            404,
        )
        report["checks"].extend(
            [
                "cross_process_cross_thread_recall_with_cited_answer",
                "cross_user_memory_read_delete_isolation",
            ]
        )
        mixed = checked(
            await client.post(
                "/api/chat",
                json={"message": "请记住：回答简洁，资料中机房温度设置为多少摄氏度"},
            )
        )
        assert (
            mixed["citations"] and "24" in mixed["answer"] and mixed["agent_steps"] >= 1
        )
        assert mixed["memory"]["status"] == "saved"
        report["checks"].append(
            "mixed_memory_and_fact_without_question_mark_still_retrieves"
        )
        checked(await client.put("/api/memories/settings", json={"enabled": False}))
        assert checked(await client.get("/api/memories"))["memories"] == []
        off = checked(
            await client.post(
                "/api/chat", json={"message": "你好", "memory_enabled": True}
            )
        )
        assert (
            off["memory"]["status"] == "disabled"
            and off["memory"]["recalled_ids"] == []
        )
        stale = checked(
            await client.post(
                "/api/chat", json=body, headers={"Idempotency-Key": answer_key}
            ),
            409,
        )
        assert stale["error"]["code"] == "RESULT_STALE"
        checked(await client.put("/api/memories/settings", json={"enabled": True}))
        assert len(checked(await client.get("/api/memories"))["memories"]) == 3
        report["checks"].append(
            "disable_retains_values_blocks_request_override_and_old_replay"
        )
        await start("verify")
        report["phase"] = "revoked_checkpoint"
        paused_key = uuid4().hex
        paused_body = {"message": "资料中的校准周期是多少天？"}
        interrupted = checked(
            await client.post(
                "/api/chat", json=paused_body, headers={"Idempotency-Key": paused_key}
            ),
            409,
        )
        assert interrupted["error"]["code"] == "TURN_INTERRUPTED"
        async with metadata.session() as session:
            before = await session.scalar(
                select(TurnRow.chat_calls).where(
                    TurnRow.user_id == users[0], TurnRow.request_key == paused_key
                )
            )
        for record in records:
            checked(await client.delete("/api/memories/" + record["memory_id"]))
            checked(await client.delete("/api/memories/" + record["memory_id"]))
        await start()
        denied = checked(
            await client.post(
                "/api/chat", json=paused_body, headers={"Idempotency-Key": paused_key}
            ),
            409,
        )
        assert denied["error"]["code"] == "MEMORY_CHANGED"
        async with metadata.session() as session:
            after = await session.scalar(
                select(TurnRow.chat_calls).where(
                    TurnRow.user_id == users[0], TurnRow.request_key == paused_key
                )
            )
            rows = (
                await session.scalars(
                    select(MemoryRow).where(MemoryRow.user_id == users[0])
                )
            ).all()
            assert all(
                r.status == "deleted" and r.value == "" and not r.sources for r in rows
            )
        assert after == before
        report["checks"].append(
            "deleted_memory_checkpoint_denied_before_extra_model_call"
        )
        checked(await client.delete("/api/documents/" + source["document_id"]))
        report["status"] = "passed"
        report["phase"] = "accepted"
        report["independent_processes"] = len(processes)
        async with metadata.session() as session:
            report["logical_chat_calls"] = int(
                (
                    await session.scalar(
                        select(func.sum(TurnRow.chat_calls)).where(
                            TurnRow.user_id.in_(users)
                        )
                    )
                )
                or 0
            )
    except BaseException as exc:
        report["failure_code"] = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        await stop()
        for log in logs:
            log.close()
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
                    MemoryRow,
                    MemorySettingsRow,
                    MessageRow,
                    TurnRow,
                    ChunkRow,
                    DocumentRow,
                    ConversationRow,
                ):
                    await session.execute(delete(model).where(model.user_id.in_(users)))
                for model in (
                    MemoryRow,
                    MemorySettingsRow,
                    MessageRow,
                    TurnRow,
                    ConversationRow,
                ):
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(model)
                            .where(model.user_id.in_(users))
                        )
                        == 0
                    )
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
            receipt.write_text(
                json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
            )
    return report


def main() -> None:
    """Print only safe statuses; keep credentials in the local environment."""
    try:
        report = asyncio.run(run())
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
    sys.stdout.write(json.dumps(report) + "\n")


if __name__ == "__main__":
    main()
