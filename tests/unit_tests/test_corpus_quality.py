import json

import pytest

from retrieval_graph.errors import AppError
from retrieval_graph.ingestion.loaders import make_chunks
from retrieval_graph.ingestion.profiling import profile_files
from retrieval_graph.settings import Settings


def config(**kwargs):
    return Settings(
        _env_file=None,
        chunk_strategy="structure",
        chunk_size=150,
        chunk_overlap=20,
        **kwargs,
    )


def test_headings_and_page_boundaries():
    text = "# 手册\n\n概述。\n\n## E07\n\n" + "滤网堵塞，请按流程检查。" * 25
    docs = make_chunks(
        [(1, text), (2, "下一页内容")], "d" * 32, "alice", "demo.md", "g" * 32, config()
    )
    assert all(len(d.page_content) <= 150 for d in docs)
    fault = [d for d in docs if "E07" in d.metadata["section_path"]]
    assert fault and all("手册 / E07" in d.page_content for d in fault)
    assert docs[-1].metadata["page_number"] == 2
    again = make_chunks(
        [(1, text), (2, "下一页内容")], "d" * 32, "alice", "demo.md", "g" * 32, config()
    )
    assert [d.metadata["chunk_id"] for d in docs] == [
        d.metadata["chunk_id"] for d in again
    ]


def test_code_and_table_are_atomic():
    code = "```python\n# 不是章节\nprint(1)\n```"
    table = "| 错误 | 原因 |\n| --- | --- |\n| E07 | 滤网 |"
    docs = make_chunks(
        [(None, "# 手册\n" + code + "\n\n" + table)],
        "d" * 32,
        "alice",
        "demo.md",
        "g" * 32,
        config(),
    )
    assert any(code in d.page_content for d in docs)
    assert any(table in d.page_content for d in docs)
    assert all(d.metadata["section_path"] == ["手册"] for d in docs)
    with pytest.raises(AppError) as exc:
        make_chunks(
            [(None, "```\n" + "x" * 200 + "\n```")],
            "d" * 32,
            "alice",
            "demo.md",
            "g" * 32,
            config(),
        )
    assert exc.value.code == "STRUCTURE_BLOCK_TOO_LARGE"


def test_byte_limits_and_legacy_ids():
    settings = Settings(
        _env_file=None,
        chunk_strategy="structure",
        chunk_size=150,
        chunk_overlap=5,
        embedding_max_input_bytes=100,
    )
    docs = make_chunks(
        [(None, "中文。" * 100)], "d" * 32, "alice", "demo.txt", "g" * 32, settings
    )
    assert docs and len(docs) < 100
    assert all(len(d.page_content.encode()) <= 100 for d in docs)
    legacy = Settings(_env_file=None, chunk_size=150, chunk_overlap=20)
    from hashlib import sha256

    piece = "x" * 150
    docs = make_chunks([(None, piece)], "d" * 32, "alice", "demo.txt", "g" * 32, legacy)
    identity = f"{'d' * 32}:chars-v1:150:20:0:None:{sha256(piece.encode()).hexdigest()}"
    assert docs[0].metadata["chunk_id"] == sha256(identity.encode()).hexdigest()[:32]


def test_profile_duplicates_and_errors(tmp_path):
    one = tmp_path / "one.md"
    two = tmp_path / "two.txt"
    bad = tmp_path / "bad.txt"
    one.write_text("# 手册\nE07滤网堵塞。", encoding="utf-8")
    two.write_bytes(one.read_bytes())
    bad.write_bytes(b"\xff\xfe")
    report = profile_files([one, two, bad], Settings(_env_file=None))
    assert report["summary"]["duplicate_files"] == 1
    assert report["summary"]["parsed_files"] == 2
    assert report["files"][2]["error"] == "INVALID_FILE"
    assert "E07滤网堵塞" not in json.dumps(report, ensure_ascii=False)
    assert "手册" not in json.dumps(report, ensure_ascii=False)
    assert report["model_calls"] == 0


@pytest.mark.anyio
async def test_chunking_version_prevents_silent_reuse(runtime):
    doc, _ = await runtime.ingest("alice", "demo.md", "# 手册\nE07滤网堵塞。".encode())
    runtime.settings.chunk_strategy = "structure"
    with pytest.raises(AppError) as exc:
        await runtime.ingest("alice", "demo.md", "# 手册\nE07滤网堵塞。".encode())
    assert exc.value.code == "REINDEX_REQUIRED"
    await runtime.delete_document("alice", doc["document_id"])
    fresh, _ = await runtime.ingest(
        "alice", "demo.txt", "# 手册\nE07滤网堵塞。".encode()
    )
    from sqlalchemy import select

    from retrieval_graph.storage.models import ChunkRow

    async with runtime.metadata.session() as session:
        chunk = await session.scalar(
            select(ChunkRow).where(ChunkRow.document_id == fresh["document_id"])
        )
        chunk_id = chunk.chunk_id
    assert (await runtime.metadata.evidence("alice", [chunk_id]))[0].metadata[
        "chunking_strategy"
    ] == "structure"
    with pytest.raises(AppError) as exc:
        await runtime.ingest("alice", "demo.md", "# 手册\nE07滤网堵塞。".encode())
    assert exc.value.code == "REINDEX_REQUIRED"

    assert Settings(_env_file=None, chunk_strategy="structure", async_ingest_enabled=True).async_ingest_enabled
    structured, _ = await runtime.ingest(
        "alice", "another.md", "# 别册\n## E09\n另一种合成故障。".encode()
    )
    async with runtime.metadata.session() as session:
        rows = (
            await session.scalars(
                select(ChunkRow).where(
                    ChunkRow.document_id == structured["document_id"]
                )
            )
        ).all()
        ids = [row.chunk_id for row in rows]
    restored = await runtime.metadata.evidence("alice", ids)
    assert any(doc.metadata["section_path"] == ["别册", "E09"] for doc in restored)
    assert all(
        doc.metadata["chunking_version"] == runtime.settings.chunking_version_for("md")
        for doc in restored
    )
