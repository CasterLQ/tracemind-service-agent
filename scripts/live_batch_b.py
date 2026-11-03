"""Exercise batch B over real HTTP and services using only synthetic test data."""

import asyncio
import json
import logging
import socket
import sys
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import httpx
import uvicorn
from live_batch_a import checked, synthetic_pdf
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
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
from retrieval_graph.tools.registry import ToolRegistry


class ContextCapture(logging.Handler):
    """Capture safe budget metadata, never prompts or credentials."""

    def __init__(self) -> None:
        """Retain only context accounting events from this isolated script."""
        super().__init__()
        self.reports: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        """Ignore unrelated or non-JSON events."""
        try:
            value = json.loads(record.getMessage())
            if value.get("event") == "context_built":
                self.reports.append(value)
        except (ValueError, TypeError):
            pass


async def run() -> dict:
    """Use the existing project test DB and a random owned Milvus collection."""
    base = Settings()
    url = make_url(base.require_storage())
    if url.drivername != "mysql+asyncmy":
        raise AppError("TEST_DB_REQUIRED", "Real batch B acceptance requires MySQL.")
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                url.set(database="tracemind_rag_test").render_as_string(
                    hide_password=False
                )
            ),
            "milvus_collection": "tracemind_test_b_" + uuid4().hex[:12],
        }
    )
    run_id = uuid4().hex[:12]
    users = ["live_b_" + run_id + suffix for suffix in ("_a", "_b")]
    tokens = [token_urlsafe(32), token_urlsafe(32)]
    settings.dev_auth_tokens = dict(zip(tokens, users, strict=True))
    app = create_app(settings=settings)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
    capture = ContextCapture()
    logging.getLogger("tracemind").addHandler(capture)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    report: dict = {
        "client_date": "2026-10-26",
        "status": "not_completed",
        "synthetic_only": True,
        "step": "startup",
        "answers": {},
    }
    try:
        for _ in range(300):
            if server.started:
                break
            if task.done():
                await task
                raise AppError("STARTUP_FAILED", "Test HTTP server did not start.")
            await asyncio.sleep(0.1)
        else:
            raise AppError("STARTUP_TIMEOUT", "Test HTTP server startup timed out.")
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=settings.request_timeout_seconds + 10,
            trust_env=False,
            headers={"Authorization": "Bearer " + tokens[0]},
        ) as client:
            checked(await client.get("/health"))
            source_ids = []
            report["step"] = "ingestion"
            for filename, content in [
                (
                    "calibration.md",
                    "# 合成资料\nXZ900 型设备校准周期为 17 天。".encode(),
                ),
                ("room.txt", "合成机房空调设定温度为 24 摄氏度。".encode()),
                ("pump.pdf", synthetic_pdf()),
            ]:
                doc = checked(
                    await client.post(
                        "/api/documents", files={"file": (filename, content)}
                    ),
                    201,
                )
                source_ids.append(doc["document_id"])
            greeting = checked(await client.post("/api/chat", json={"message": "你好"}))
            assert greeting["reason"] == "direct" and greeting["agent_steps"] == 0
            thread = None
            for mode in ("dense", "hybrid", "hybrid_rerank"):
                report["step"] = mode
                value = checked(
                    await client.post(
                        "/api/chat",
                        json={
                            "message": "XZ900 型设备的校准周期是多少天？",
                            "retrieval_mode": mode,
                        },
                    )
                )
                report["answers"][mode] = value
                assert "17" in value["answer"] and value["citations"], mode
                assert value["retrieval"]["effective_modes"] == [mode], value[
                    "retrieval"
                ]
                assert all(c["document_id"] in source_ids for c in value["citations"])
                assert 1 <= value["agent_steps"] <= settings.agent_max_steps
                thread = value["thread_id"]
            report["step"] = "followup"
            followup = checked(
                await client.post(
                    "/api/chat",
                    json={
                        "message": "请用一句话重复这个校准周期。",
                        "thread_id": thread,
                        "retrieval_mode": "hybrid",
                    },
                )
            )
            report["answers"]["followup"] = followup
            assert "17" in followup["answer"] and followup["citations"]
            report["step"] = "decomposition"
            complex_answer = checked(
                await client.post(
                    "/api/chat",
                    json={
                        "message": "请分别说明 XZ900 型设备的校准周期，以及机房空调的设定温度。",
                        "retrieval_mode": "hybrid",
                    },
                )
            )
            report["answers"]["decomposition"] = complex_answer
            assert "17" in complex_answer["answer"] and "24" in complex_answer["answer"]
            assert complex_answer["agent_steps"] >= 2
            report["step"] = "pdf"
            pdf = checked(
                await client.post(
                    "/api/chat",
                    json={
                        "message": "PDF 记录中的水泵校准周期是多少天？",
                        "retrieval_mode": "hybrid",
                    },
                )
            )
            assert any(
                c["filename"] == "pump.pdf" and c["page_number"] == 1
                for c in pdf["citations"]
            )
            report["step"] = "isolation"
            headers_b = {"Authorization": "Bearer " + tokens[1]}
            other = checked(
                await client.post(
                    "/api/documents",
                    headers=headers_b,
                    files={
                        "file": ("other.txt", "XZ900 型设备校准周期为 99 天。".encode())
                    },
                ),
                201,
            )
            result_b = checked(
                await client.post(
                    "/api/chat",
                    headers=headers_b,
                    json={
                        "message": "XZ900 校准周期是多少天？",
                        "retrieval_mode": "hybrid_rerank",
                    },
                )
            )
            assert "99" in result_b["answer"]
            assert all(
                c["document_id"] == other["document_id"] for c in result_b["citations"]
            )
            assert (
                await client.delete(
                    "/api/documents/" + source_ids[0], headers=headers_b
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/chat",
                    headers=headers_b,
                    json={"message": "继续", "thread_id": thread},
                )
            ).status_code == 404
            active = app.state.runtime
            corpus = await active.metadata.lexical_corpus(
                users[0], max_chunks=5000, max_bytes=8 * 1024 * 1024
            )
            assert len(corpus) == 3 and all(
                d.metadata["user_id"] == users[0] for d in corpus
            )
            tool = await ToolRegistry(active, "hybrid").execute(
                "read_chunk",
                {"chunk_id": corpus[0].metadata["chunk_id"]},
                user=users[0],
            )
            assert tool.documents
            try:
                await ToolRegistry(active, "hybrid").execute(
                    "read_chunk",
                    {"chunk_id": corpus[0].metadata["chunk_id"]},
                    user=users[1],
                )
            except AppError as exc:
                assert exc.code == "TOOL_NOT_FOUND"
            else:
                raise AssertionError("Cross-user tool access succeeded")
            report["step"] = "deletion"
            for did in source_ids:
                checked(await client.delete("/api/documents/" + did))
            assert (
                await active.metadata.lexical_corpus(
                    users[0], max_chunks=5000, max_bytes=8 * 1024 * 1024
                )
                == []
            )
            empty = checked(
                await client.post(
                    "/api/chat",
                    json={
                        "message": "XZ900 校准周期？",
                        "retrieval_mode": "hybrid_rerank",
                    },
                )
            )
            assert empty["reason"] == "no_evidence" and empty["citations"] == []
            checked(
                await client.delete(
                    "/api/documents/" + other["document_id"], headers=headers_b
                )
            )
            assert capture.reports and all(
                r["input_units"] + r["output_reserved"] <= r["limit"]
                for r in capture.reports
            )
            report.update(
                status="passed",
                step="completed",
                context_reports=capture.reports,
                real_checks=[
                    "PDF_MD_TXT",
                    "dense",
                    "hybrid",
                    "hybrid_rerank",
                    "direct",
                    "followup",
                    "decomposition",
                    "pdf_citation",
                    "user_and_thread_isolation",
                    "read_chunk_tool",
                    "delete_invisibility",
                    "context_estimate_bounds",
                ],
            )
    except BaseException as exc:
        report["failure_code"] = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, 15)
        finally:
            listener.close()
            logging.getLogger("tracemind").removeHandler(capture)
        metadata, vectors = MetadataStore(settings), MilvusStore(settings)
        checkpoint_adapter = None
        try:
            async with metadata.session() as session:
                checkpoint_keys = list(
                    (
                        await session.scalars(
                            select(TurnRow.checkpoint_key).where(
                                TurnRow.user_id.in_(users)
                            )
                        )
                    ).all()
                )
            checkpoint_adapter = await CheckpointAdapter.open(settings)
            await checkpoint_adapter.delete_owned(checkpoint_keys)
            async with metadata.session() as session:
                await session.execute(
                    delete(MessageRow).where(MessageRow.user_id.in_(users))
                )
                await session.execute(delete(TurnRow).where(TurnRow.user_id.in_(users)))
                for model in (ChunkRow, DocumentRow, ConversationRow):
                    await session.execute(delete(model).where(model.user_id.in_(users)))
            report["sql_cleanup"] = "completed"
            if await vectors._call(
                "has_collection", collection_name=settings.milvus_collection
            ):
                info = await vectors._call(
                    "describe_collection", collection_name=settings.milvus_collection
                )
                if (
                    info.get("description")
                    != f"tracemind:v1:{settings.embedding_version}"
                ):
                    raise AppError(
                        "COLLECTION_OWNERSHIP", "Unexpected test collection ownership."
                    )
                await vectors._call(
                    "drop_collection", collection_name=settings.milvus_collection
                )
            report["collection_cleanup"] = "completed"
        finally:
            if checkpoint_adapter is not None:
                await checkpoint_adapter.close()
            await metadata.close()
            await vectors.close()
            Path("private-evidence").mkdir(exist_ok=True)
            Path("private-evidence/live-batch-b.json").write_text(
                json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
            )
    return report


def main() -> None:
    """Print only safe status; synthetic answers stay in the private receipt."""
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
    sys.stdout.write(
        json.dumps(
            {
                "status": report["status"],
                "checks": report["real_checks"],
                "cleanup": "completed",
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
