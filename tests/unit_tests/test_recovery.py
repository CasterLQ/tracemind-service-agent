"""Exercise actual SQL archives offline without contacting service dependencies."""

import asyncio
import gzip
import json
from datetime import datetime

import pytest
from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    inspect,
    select,
)
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph import recovery


def schema():
    metadata = MetaData()
    Table("authoritative", metadata, Column("id", Integer, primary_key=True),
          Column("blob", LargeBinary), Column("at", DateTime), Column("payload", JSON))
    Table("checkpoint_extra", metadata, Column("id", Integer, primary_key=True), Column("blob", LargeBinary))
    Table("tm_auth_sessions", metadata, Column("id", Integer, primary_key=True), Column("blob", LargeBinary))
    return metadata


@pytest.mark.anyio
async def test_vector_rebuild_keeps_generation_and_defaults_to_no_model_calls(runtime):
    from retrieval_graph.restore_vectors import rebuild

    await runtime.ingest('alice','recovery.txt',b'Maintenance interval is 30 days.')
    vectors=type(runtime.vectors)()
    before=runtime.provider.embed_calls
    preview=await rebuild(runtime.metadata,runtime.provider,vectors,execute=False,limit=100)
    assert preview['eligible_chunks'] == 1 and runtime.provider.embed_calls == before
    result=await rebuild(runtime.metadata,runtime.provider,vectors,execute=True,limit=100)
    assert result['rebuilt'] == 1
    assert set(vectors.records) == set(runtime.vectors.records)


def test_backup_restore_preserves_all_tables_and_typed_values(tmp_path):
    async def run():
        source = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'source.db'}")
        target = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'restore.db'}")
        metadata = schema()
        row = {"id": 1, "blob": b"\x00\xfforiginal", "at": datetime(2026, 11, 3, 12, 1, 2, 123456),
               "payload": {"$type": "bytes", "value": "ordinary JSON", "nested": [None, True, {"x": 3}]}}
        try:
            async with source.begin() as connection:
                await connection.run_sync(metadata.create_all)
                await connection.execute(metadata.tables["authoritative"].insert(), row)
                await connection.execute(metadata.tables["checkpoint_extra"].insert(), {"id": 2, "blob": b"checkpoint"})
                await connection.execute(metadata.tables["tm_auth_sessions"].insert(), {"id": 3, "blob": b"revoked-after-backup"})
            archive = tmp_path / "backup.jsonl.gz"
            report = await recovery.backup_database(source, archive)
            assert report["tables"] == 3 and report["rows"] == 3
            restored = await recovery.restore_database(target, archive, sqlite_schema=metadata)
            assert restored["vector_restore_required"] is True
            assert restored["skipped_auth_sessions"] == 1 and restored["all_users_must_login"] is True
            async with target.connect() as connection:
                assert dict((await connection.execute(select(metadata.tables["authoritative"]))).mappings().one()) == row
                assert await connection.scalar(select(metadata.tables["checkpoint_extra"].c.blob)) == b"checkpoint"
                assert (await connection.execute(select(metadata.tables["tm_auth_sessions"]))).first() is None
            with pytest.raises(recovery.RecoveryError, match="TARGET_NOT_EMPTY"):
                await recovery.restore_database(target, archive, sqlite_schema=metadata)
            with pytest.raises(recovery.RecoveryError, match="SOURCE_TARGET_SAME"):
                await recovery.restore_database(source, archive, sqlite_schema=metadata)
        finally:
            await source.dispose()
            await target.dispose()
    asyncio.run(run())


def test_tampered_archive_is_rejected_before_target_schema_creation(tmp_path):
    async def run():
        source = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'source.db'}")
        target = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'target.db'}")
        try:
            async with source.begin() as connection:
                await connection.run_sync(schema().create_all)
            archive = tmp_path / "backup.gz"
            await recovery.backup_database(source, archive)
            lines = gzip.decompress(archive.read_bytes()).splitlines(keepends=True)
            header = json.loads(lines[0])
            header["created_at"] = "tampered"
            lines[0] = json.dumps(header).encode() + b"\n"
            archive.write_bytes(gzip.compress(b"".join(lines)))
            with pytest.raises(recovery.RecoveryError, match="CHECKSUM"):
                await recovery.restore_database(target, archive, sqlite_schema=schema())
            async with target.connect() as connection:
                assert await connection.run_sync(lambda conn: inspect(conn).get_table_names()) == []
        finally:
            await source.dispose()
            await target.dispose()
    asyncio.run(run())


def test_restore_rejects_untrusted_schema_and_unsafe_mysql_target(tmp_path):
    async def run():
        source = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'source.db'}")
        target = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'target.db'}")
        unsafe = create_async_engine("mysql+asyncmy://user:hidden@invalid/tracemind_live")
        try:
            async with source.begin() as connection:
                await connection.run_sync(schema().create_all)
            archive = tmp_path / "backup.gz"
            await recovery.backup_database(source, archive)
            with pytest.raises(recovery.RecoveryError, match="SCHEMA_MISMATCH"):
                await recovery.restore_database(target, archive, sqlite_schema=MetaData())
            with pytest.raises(recovery.RecoveryError, match="TARGET_NAME"):
                await recovery.restore_database(unsafe, archive)
            with pytest.raises(FileExistsError):
                await recovery.backup_database(source, archive)
        finally:
            await source.dispose()
            await target.dispose()
            await unsafe.dispose()
    asyncio.run(run())
