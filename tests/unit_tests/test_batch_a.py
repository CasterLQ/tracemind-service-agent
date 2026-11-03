"""Exercise actual graph/API/repository code with SQLite and fake external boundaries."""

import asyncio
import io
from datetime import timedelta
from hashlib import sha256

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import select

from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import load_pages, make_chunks
from retrieval_graph.services import INSUFFICIENT
from retrieval_graph.storage.models import ChunkRow, DocumentRow, utcnow

pytestmark = pytest.mark.anyio
BOB_HEADERS = {"Authorization": "Bearer " + "b" * 32}


def pdf_bytes(text="Synthetic PDF source."):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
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
    stream.set_data(f"BT /F1 12 Tf 20 280 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize(
    "filename,content,page",
    [
        ("guide.txt", "机房空调设为 24 度。".encode(), None),
        ("guide.md", "# Guide\n机房空调设为 24 度。".encode(), None),
        ("guide.pdf", pdf_bytes(), 1),
    ],
)
async def test_import_chat_citations_dedup_delete(
    client, runtime, filename, content, page
):
    response = await client.post("/api/documents", files={"file": (filename, content)})
    assert response.status_code == 201, response.text
    document = response.json()
    assert document["status"] == "ready" and document["chunk_count"] >= 1
    calls = runtime.provider.embed_calls
    duplicate = await client.post("/api/documents", files={"file": (filename, content)})
    assert (
        duplicate.status_code == 200
        and duplicate.json()["document_id"] == document["document_id"]
    )
    assert runtime.provider.embed_calls == calls
    response = await client.post("/api/chat", json={"message": "资料说了什么？"})
    assert response.status_code == 200, response.text
    answer = response.json()
    assert answer["citations"][0]["document_id"] == document["document_id"]
    assert answer["citations"][0]["page_number"] == page
    assert answer["tokens_in"] == 10
    assert answer["trace_id"] == response.headers["x-trace-id"]
    followup = await client.post(
        "/api/chat", json={"message": "请再解释一下", "thread_id": answer["thread_id"]}
    )
    assert followup.status_code == 200
    assert runtime.provider.rewrites == 1
    assert followup.json()["tokens_in"] == 15
    delete = await client.delete("/api/documents/" + document["document_id"])
    assert delete.status_code == 200
    assert (
        await client.delete("/api/documents/" + document["document_id"])
    ).status_code == 200
    empty = await client.post("/api/chat", json={"message": "现在有资料吗？"})
    assert empty.json()["answer"] == INSUFFICIENT and empty.json()["citations"] == []
    assert (await client.get("/api/documents")).json()["documents"] == []


async def test_user_identity_and_thread_isolation(client):
    assert (
        await client.get("/api/documents", headers={"Authorization": ""})
    ).status_code == 401
    uploaded = (
        await client.post(
            "/api/documents", files={"file": ("a.txt", b"Private source")}
        )
    ).json()
    thread = (await client.post("/api/chat", json={"message": "source?"})).json()[
        "thread_id"
    ]
    assert (await client.get("/api/documents", headers=BOB_HEADERS)).json()[
        "documents"
    ] == []
    assert (
        await client.delete(
            "/api/documents/" + uploaded["document_id"], headers=BOB_HEADERS
        )
    ).status_code == 404
    assert (
        await client.post(
            "/api/chat",
            headers=BOB_HEADERS,
            json={"message": "source?", "thread_id": thread},
        )
    ).status_code == 404
    empty = await client.post(
        "/api/chat", headers=BOB_HEADERS, json={"message": "source?"}
    )
    assert empty.json()["reason"] == "no_evidence"
    assert (
        await client.post("/api/chat", json={"message": "x", "user_id": "bob"})
    ).status_code == 422
    assert (
        await client.post(
            "/api/chat", json={"message": "x", "retrieval_mode": "invalid_mode"}
        )
    ).status_code == 422


async def test_no_evidence_skips_chat_and_embedding(client, runtime):
    response = await client.post("/api/chat", json={"message": "不存在的资料"})
    assert response.json()["reason"] == "no_evidence"
    assert runtime.provider.chat_calls == 0 and runtime.provider.embed_calls == 0


async def test_failed_new_chat_does_not_exhaust_session_capacity(
    client, runtime, monkeypatch
):
    runtime.settings.max_threads_per_process = 1
    await runtime.ingest("alice", "a.txt", b"Known source")
    original = runtime.provider.complete

    async def fail(*args, **kwargs):
        raise AppError("MODEL_UNAVAILABLE", "Synthetic chat failure")

    monkeypatch.setattr(runtime.provider, "complete", fail)
    failed = await client.post("/api/chat", json={"message": "source?"})
    assert failed.status_code == 503
    assert not runtime.thread_locks
    monkeypatch.setattr(runtime.provider, "complete", original)
    successful = await client.post("/api/chat", json={"message": "source?"})
    assert successful.status_code == 200


async def test_forged_and_deleted_during_generation_citations(client, runtime):
    doc = (
        await client.post("/api/documents", files={"file": ("a.txt", b"Known source")})
    ).json()
    runtime.provider.bad_citation = True
    response = await client.post("/api/chat", json={"message": "source?"})
    assert response.json()["reason"] == "invalid_or_stale_citation"
    assert response.json()["citations"] == []
    runtime.provider.bad_citation = False

    async def delete_during_answer():
        await runtime.delete_document("alice", doc["document_id"])

    runtime.provider.before_answer = delete_during_answer
    response = await client.post("/api/chat", json={"message": "source?"})
    assert (
        response.json()["citations"] == [] and response.json()["answer"] == INSUFFICIENT
    )


async def test_partial_vector_failure_is_hidden_and_recoverable(runtime):
    runtime.vectors.fail_upsert = True
    with pytest.raises(AppError):
        await runtime.ingest("alice", "a.txt", b"Recoverable content")
    row = (await runtime.metadata.list_documents("alice"))[0]
    assert row["status"] == "failed"
    assert await runtime.retrieve("alice", "content") == []
    doc, duplicate = await runtime.ingest("alice", "a.txt", b"Recoverable content")
    assert doc["document_id"] == row["document_id"] and not duplicate
    evidence = await runtime.retrieve("alice", "content")
    assert len(evidence) == 1
    assert evidence[0].metadata["document_id"] == row["document_id"]


async def test_delete_failure_is_immediately_invisible_and_retryable(runtime):
    doc, _ = await runtime.ingest("alice", "a.txt", b"Delete source")
    runtime.vectors.fail_delete = True
    with pytest.raises(AppError):
        await runtime.delete_document("alice", doc["document_id"])
    assert (
        await runtime.metadata.owned("alice", doc["document_id"])
    ).status == "deleting"
    assert await runtime.retrieve("alice", "source") == []
    runtime.vectors.fail_delete = False
    assert (await runtime.delete_document("alice", doc["document_id"]))[
        "status"
    ] == "deleted"


async def test_concurrent_duplicate_and_delete_fence(runtime):
    entered, release = asyncio.Event(), asyncio.Event()

    async def blocked_write():
        entered.set()
        await release.wait()

    runtime.vectors.before_upsert = blocked_write
    task = asyncio.create_task(runtime.ingest("alice", "a.txt", b"Concurrent source"))
    await entered.wait()
    with pytest.raises(AppError) as conflict:
        await runtime.ingest("alice", "a.txt", b"Concurrent source")
    assert conflict.value.code == "DOCUMENT_BUSY"
    doc = (await runtime.metadata.list_documents("alice"))[0]
    await runtime.delete_document("alice", doc["document_id"])
    release.set()
    with pytest.raises(AppError):
        await task
    assert (
        await runtime.metadata.owned("alice", doc["document_id"])
    ).status == "deleted"
    assert await runtime.retrieve("alice", "source") == []
    runtime.vectors.before_upsert = None
    reimported, _ = await runtime.ingest("alice", "a.txt", b"Concurrent source")
    assert reimported["status"] == "ready"
    assert len(await runtime.retrieve("alice", "source")) == 1


async def test_expired_pending_lease_can_be_reclaimed(runtime):
    content = b"Interrupted import"
    old, _ = await runtime.metadata.claim(
        "alice", sha256(content).hexdigest(), "a.txt", "txt"
    )
    async with runtime.metadata.session() as session:
        row = await session.get(DocumentRow, old.document_id)
        row.lease_until = utcnow() - timedelta(seconds=1)
    recovered, _ = await runtime.ingest("alice", "a.txt", content)
    assert (
        recovered["status"] == "ready" and recovered["document_id"] == old.document_id
    )
    with pytest.raises(AppError):
        await runtime.metadata.verify_lease("alice", old.document_id, old.generation)


async def test_runtime_identity_change_keeps_durable_history(client, runtime):
    thread = (await client.post("/api/chat", json={"message": "hello"})).json()[
        "thread_id"
    ]
    runtime.instance_id = "f" * 32
    result = await client.post(
        "/api/chat", json={"message": "continue", "thread_id": thread}
    )
    assert result.status_code == 200
    messages = await client.get(f"/api/conversations/{thread}/messages")
    assert len(messages.json()["messages"]) == 4


@pytest.mark.parametrize(
    "name,content,code",
    [
        ("x.exe", b"binary", "INVALID_FILE"),
        ("empty.txt", b"", "EMPTY_FILE"),
        ("x.txt", b"\xff\xff", "INVALID_FILE"),
        ("x.pdf", b"not a pdf", "INVALID_PDF"),
        ("x.txt", b"\x00bad", "INVALID_TEXT"),
    ],
)
async def test_invalid_uploads(client, name, content, code):
    response = await client.post("/api/documents", files={"file": (name, content)})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code


async def test_pdf_empty_encrypted_limits_and_stable_chunking(runtime):
    blank = PdfWriter()
    blank.add_blank_page(width=100, height=100)
    data = io.BytesIO()
    blank.write(data)
    with pytest.raises(AppError) as error:
        load_pages(data.getvalue(), "pdf", runtime.settings)
    assert error.value.code == "NO_EXTRACTABLE_TEXT"
    blank.encrypt("synthetic")
    data = io.BytesIO()
    blank.write(data)
    with pytest.raises(AppError) as error:
        load_pages(data.getvalue(), "pdf", runtime.settings)
    assert error.value.code == "ENCRYPTED_PDF"
    pages = [(1, "a" * 2100), (2, "Second page")]
    a = make_chunks(pages, "d" * 32, "alice", "a.pdf", "1" * 32, runtime.settings)
    b = make_chunks(pages, "d" * 32, "alice", "a.pdf", "2" * 32, runtime.settings)
    assert [d.metadata["chunk_id"] for d in a] == [d.metadata["chunk_id"] for d in b]
    assert a[-1].metadata["page_number"] == 2
    assert all(len(d.page_content) <= runtime.settings.chunk_size for d in a)


async def test_actual_body_limit_including_chunked_upload(runtime):
    settings = runtime.settings.model_copy(update={"max_file_bytes": 16})
    app = create_app(settings=settings, runtime=runtime)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": "Bearer " + "a" * 32},
        ) as client,
    ):
        response = await client.post(
            "/api/documents", files={"file": ("big.txt", b"x" * 17)}
        )
        assert response.status_code == 413

        async def body():
            yield b"x" * 40000
            yield b"x" * 40000

        response = await client.post(
            "/api/documents",
            content=body(),
            headers={"Content-Type": "application/octet-stream"},
        )
        assert response.status_code == 413


async def test_model_failure_does_not_leak_secret_values(client, runtime):
    runtime.provider.fail_embed = True
    response = await client.post("/api/documents", files={"file": ("a.txt", b"Source")})
    assert response.status_code == 503
    assert "trace_id" in response.json()["error"]
    assert "Traceback" not in response.text and "MYSQL_DSN" not in response.text


async def test_db_rows_contain_deterministic_sources(runtime):
    doc, _ = await runtime.ingest("alice", "../../a.md", b"# source")
    assert doc["filename"] == "a.md"
    async with runtime.metadata.session() as session:
        chunks = list((await session.scalars(select(ChunkRow))).all())
        assert len(chunks) == 1 and chunks[0].user_id == "alice"
        assert chunks[0].embedding_model_version == runtime.settings.embedding_version


async def test_json_answer_keeps_plain_history_as_data_and_uses_standalone_query(
    runtime, monkeypatch
):
    import json

    from langchain_core.messages import AIMessage, HumanMessage

    from retrieval_graph.providers.base import Completion

    await runtime.ingest("alice", "a.txt", b"Room temperature is 24 degrees.")
    docs = await runtime.retrieve("alice", "temperature")
    captured = []

    async def complete(messages, *, json_output=False, max_output_tokens=None):
        captured.extend(messages)
        assert json_output is True
        return Completion(
            json.dumps(
                {"answer": "24 degrees", "chunk_ids": [docs[0].metadata["chunk_id"]]}
            )
        )

    monkeypatch.setattr(runtime.provider, "complete", complete)
    await runtime.answer(
        "alice",
        docs,
        [
            HumanMessage(content="temperature?"),
            AIMessage(content="24 degrees"),
            HumanMessage(content="repeat in one sentence"),
        ],
        query="What is the room temperature?",
    )
    assert [m["role"] for m in captured] == ["system", "user"]
    data = json.loads(captured[-1]["content"])
    assert data["standalone_question"] == "What is the room temperature?"
    assert data["history"][-1]["content"] == "24 degrees"
