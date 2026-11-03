"""Run batch A against real MySQL, Milvus and models with isolated synthetic data.

Run from the repository root after python -m retrieval_graph.bootstrap.
No configured user's documents or existing Collection are changed.
"""

import asyncio
import io
import json
import socket
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import delete, select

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


def synthetic_pdf() -> bytes:
    """Generate a text PDF containing no real business material."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): writer._add_object(font)}
            ),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 20 360 Td (PDF record: pump calibration interval is 17 days.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def checked(response: httpx.Response, expected: int = 200) -> dict:
    """Report stable API error codes without dumping requests or credentials."""
    if response.status_code != expected:
        try:
            code = response.json().get("error", {}).get("code", "HTTP_ERROR")
        except ValueError:
            code = "HTTP_ERROR"
        raise AppError(str(code), f"Live check HTTP status {response.status_code}")
    return response.json()


async def run() -> dict:
    """Serve a real loopback HTTP server and clean up only this run's resources."""
    from secrets import token_urlsafe

    base = Settings()
    base.require_storage()
    base.require_provider("chat")
    base.require_provider("embedding")
    run_id = uuid4().hex[:12]
    users = [f"live_{run_id}_a", f"live_{run_id}_b"]
    tokens = [token_urlsafe(32), token_urlsafe(32)]
    collection = f"tracemind_test_live_{run_id}"
    settings = base.model_copy(
        update={
            "dev_auth_tokens": dict(zip(tokens, users, strict=True)),
            "milvus_collection": collection,
        }
    )
    app = create_app(settings=settings)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False))
    task = asyncio.create_task(server.serve(sockets=[listener]))
    report = {
        "client_date": "2026-10-26",
        "status": "not_completed",
        "synthetic_data_only": True,
    }
    source_ids = []
    try:
        for _ in range(300):
            if server.started:
                break
            if task.done():
                await task
                raise AppError("HTTP_START_FAILED", "Live API did not start")
            await asyncio.sleep(0.1)
        else:
            raise AppError("HTTP_START_TIMEOUT", "Live API startup timed out")
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}",
            timeout=base.request_timeout_seconds + 10,
            trust_env=False,
            headers={"Authorization": f"Bearer {tokens[0]}"},
        ) as client:
            checked(await client.get("/health"))
            sources = [
                (
                    "live.md",
                    "# MD 合成验收\nA 用户机房空调温度设定为 24 摄氏度。".encode(),
                ),
                ("live.txt", "TXT 合成验收：例行巡检周期为 7 天。".encode()),
                ("live.pdf", synthetic_pdf()),
            ]
            for filename, body in sources:
                result = checked(
                    await client.post(
                        "/api/documents", files={"file": (filename, body)}
                    ),
                    201,
                )
                assert result["status"] == "ready" and result["chunk_count"] > 0
                source_ids.append(result["document_id"])
            duplicate = checked(
                await client.post("/api/documents", files={"file": sources[0]})
            )
            assert duplicate["document_id"] == source_ids[0]
            first = checked(
                await client.post(
                    "/api/chat", json={"message": "A 用户机房空调设定为多少摄氏度？"}
                )
            )
            assert "24" in first["answer"] and first["citations"]
            assert all(c["document_id"] in source_ids for c in first["citations"])
            followup = checked(
                await client.post(
                    "/api/chat",
                    json={
                        "message": "请用一句话重复这个设定温度。",
                        "thread_id": first["thread_id"],
                    },
                )
            )
            assert "24" in followup["answer"] and followup["citations"]
            pdf = checked(
                await client.post(
                    "/api/chat", json={"message": "PDF 记录中的水泵校准周期是多少天？"}
                )
            )
            assert "17" in pdf["answer"]
            assert any(
                c["filename"] == "live.pdf" and c["page_number"] == 1
                for c in pdf["citations"]
            )
            txt = checked(
                await client.post(
                    "/api/chat", json={"message": "TXT 记载的例行巡检周期是多少天？"}
                )
            )
            assert "7" in txt["answer"]
            assert any(c["filename"] == "live.txt" for c in txt["citations"])
            second_headers = {"Authorization": f"Bearer {tokens[1]}"}
            assert (
                checked(await client.get("/api/documents", headers=second_headers))[
                    "documents"
                ]
                == []
            )
            assert (
                await client.delete(
                    f"/api/documents/{source_ids[0]}", headers=second_headers
                )
            ).status_code == 404
            assert (
                await client.post(
                    "/api/chat",
                    headers=second_headers,
                    json={
                        "message": "继续",
                        "thread_id": first["thread_id"],
                    },
                )
            ).status_code == 404
            second = checked(
                await client.post(
                    "/api/documents",
                    headers=second_headers,
                    files={
                        "file": ("other.md", "B 用户机房温度为 26 摄氏度。".encode())
                    },
                ),
                201,
            )
            second_answer = checked(
                await client.post(
                    "/api/chat",
                    headers=second_headers,
                    json={"message": "B 用户机房温度是多少？"},
                )
            )
            assert "26" in second_answer["answer"]
            assert all(
                c["document_id"] == second["document_id"]
                for c in second_answer["citations"]
            )
            for document_id in source_ids:
                checked(await client.delete(f"/api/documents/{document_id}"))
            checked(await client.delete(f"/api/documents/{source_ids[0]}"))
            empty = checked(
                await client.post("/api/chat", json={"message": "机房温度是多少？"})
            )
            assert empty["reason"] == "no_evidence" and empty["citations"] == []
            assert (
                len(
                    checked(await client.get("/api/documents", headers=second_headers))[
                        "documents"
                    ]
                )
                == 1
            )
            checked(
                await client.delete(
                    f"/api/documents/{second['document_id']}", headers=second_headers
                )
            )
            report.update(
                {
                    "status": "passed",
                    "health": "passed",
                    "pdf_md_txt_real_ingestion": "passed",
                    "sha_deduplication": "passed",
                    "real_dense_answer_and_citations": "passed",
                    "followup_rewrite": "passed",
                    "pdf_page_citation": "passed",
                    "txt_chunk_citation": "passed",
                    "user_document_thread_isolation": "passed",
                    "idempotent_delete": "passed",
                    "no_evidence_after_delete": "passed",
                    "sample_answers": [
                        first["answer"],
                        pdf["answer"],
                        txt["answer"],
                        second_answer["answer"],
                    ],
                    "model_usage_chat_first": {
                        "tokens_in": first["tokens_in"],
                        "tokens_out": first["tokens_out"],
                    },
                }
            )
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(task, timeout=15)
        finally:
            listener.close()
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
                await session.execute(
                    delete(ChunkRow).where(ChunkRow.user_id.in_(users))
                )
                await session.execute(
                    delete(DocumentRow).where(DocumentRow.user_id.in_(users))
                )
                await session.execute(
                    delete(ConversationRow).where(ConversationRow.user_id.in_(users))
                )
            report["sql_test_user_cleanup"] = "completed"
            if await vectors._call("has_collection", collection_name=collection):
                info = await vectors._call(
                    "describe_collection", collection_name=collection
                )
                if (
                    info.get("description")
                    == f"tracemind:v1:{settings.embedding_version}"
                ):
                    await vectors._call("drop_collection", collection_name=collection)
                    report["temporary_collection_cleanup"] = "completed"
        finally:
            if checkpoint_adapter is not None:
                await checkpoint_adapter.close()
            await metadata.close()
            await vectors.close()
        folder = Path("private-evidence")
        folder.mkdir(exist_ok=True)
        (folder / "live-batch-a.json").write_text(
            json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
        )
    return report


def main() -> None:
    """Print safe results; evidence contains only generated synthetic answers."""
    try:
        result = asyncio.run(run())
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "status": "not_completed",
                    "code": getattr(exc, "code", type(exc).__name__),
                    "credentials_hidden": True,
                }
            )
            + "\n"
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(result, ensure_ascii=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
