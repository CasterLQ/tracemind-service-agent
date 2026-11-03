"""Back up authoritative SQL and restore into a dedicated empty database.

Archives contain data and a descriptive schema, never executable DDL. MySQL
schema creation uses only the locally installed migrations and checkpoint saver.
"""

import argparse
import asyncio
import base64
import csv
import gzip
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import SecretStr
from sqlalchemy import MetaData, UniqueConstraint, inspect, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncEngine

FORMAT = "tracemind-sql-jsonl-v1"


class RecoveryError(ValueError):
    """Report a recovery failure without connection strings or row contents."""


def _private_file(path: Path) -> BinaryIO:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if os.name == "nt":
        flags |= os.O_BINARY
    descriptor = os.open(path, flags, 0o600)
    try:
        if os.name == "nt":
            system = Path(os.environ["SYSTEMROOT"]) / "System32"
            user = subprocess.run([str(system / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                capture_output=True, text=True, check=True, timeout=10)
            sid = next(csv.reader(user.stdout.strip().splitlines()))[1]
            if not re.fullmatch(r"S-[0-9-]+", sid):
                raise RecoveryError("BACKUP_ACL_FAILED")
            subprocess.run([str(system / "icacls.exe"), str(path), "/inheritance:r", "/grant:r", f"*{sid}:(F)"],
                capture_output=True, check=True, timeout=10)
        return os.fdopen(descriptor, "wb")
    except BaseException:
        os.close(descriptor)
        path.unlink(missing_ok=True)
        raise RecoveryError("BACKUP_ACL_FAILED") from None


def _encode(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"type": "bytes", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, (datetime, date, time)):
        return {"type": type(value).__name__, "value": value.isoformat()}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, dict):
        return {"type": "dict", "value": [[key, _encode(item)] for key, item in value.items()]}
    if isinstance(value, (list, tuple)):
        return {"type": "list", "value": [_encode(item) for item in value]}
    raise RecoveryError("UNSUPPORTED_VALUE_TYPE")


def _decode(value: Any) -> Any:
    if not isinstance(value, dict):
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        raise RecoveryError("INVALID_VALUE")
    kind, payload = value["type"], value["value"]
    if kind == "bytes":
        return base64.b64decode(payload, validate=True)
    if kind == "datetime":
        return datetime.fromisoformat(payload)
    if kind == "date":
        return date.fromisoformat(payload)
    if kind == "time":
        return time.fromisoformat(payload)
    if kind == "decimal":
        return Decimal(payload)
    if kind == "dict":
        result = {}
        for key, item in payload:
            if not isinstance(key, str) or key in result:
                raise RecoveryError("INVALID_VALUE")
            result[key] = _decode(item)
        return result
    if kind == "list":
        return [_decode(item) for item in payload]
    raise RecoveryError("INVALID_VALUE_TYPE")


def _line(record: dict[str, Any]) -> bytes:
    return (json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _identity(engine: AsyncEngine) -> str:
    url = engine.url
    value: list[Any]
    if url.get_backend_name() == "sqlite":
        value = ["sqlite", str(Path(url.database or "").resolve()).casefold()]
    else:
        value = [url.get_backend_name(), (url.host or "localhost").lower(), url.port or 3306, url.database]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


def _schema(metadata: MetaData, dialect: Any) -> dict[str, Any]:
    return {
        table.name: {
            "columns": [
                {"name": column.name, "type": column.type.compile(dialect=dialect),
                 "nullable": column.nullable, "primary_key": column.primary_key}
                for column in table.columns
            ],
            "foreign_keys": sorted(
                [[foreign.parent.name, foreign.target_fullname, foreign.ondelete or "", foreign.onupdate or ""]
                 for foreign in table.foreign_keys]
            ),
            "unique_constraints": sorted(
                [column.name for column in constraint.columns]
                for constraint in table.constraints if isinstance(constraint, UniqueConstraint)
            ),
            "indexes": sorted(
                [index.name, bool(index.unique), [column.name for column in index.columns]]
                for index in table.indexes
            ),
        }
        for table in metadata.sorted_tables
    }


def _reflect(connection: Connection) -> MetaData:
    inspector = inspect(connection)
    if inspector.get_view_names():
        raise RecoveryError("VIEWS_UNSUPPORTED")
    metadata = MetaData()
    metadata.reflect(bind=connection)
    return metadata


async def backup_database(engine: AsyncEngine, archive: Path) -> dict[str, Any]:
    """Stream every reflected table through one repeatable-read snapshot.

    Stop application workers and schema changes for a coordinated checkpoint
    snapshot. MySQL tables must all use InnoDB. Never replace an existing archive.
    """
    archive = Path(archive)
    digest = hashlib.sha256()
    counts: dict[str, int] = {}
    created = False
    try:
        async with engine.connect() as connection:
            if engine.dialect.name == "mysql":
                connection = await connection.execution_options(isolation_level="REPEATABLE READ")
            async with connection.begin():
                if engine.dialect.name == "mysql":
                    await connection.execute(text("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY"))
                    engines = await connection.execute(text(
                        "SELECT ENGINE FROM information_schema.TABLES "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_TYPE = 'BASE TABLE'"
                    ))
                    if any(str(row[0]).upper() != "INNODB" for row in engines):
                        raise RecoveryError("NON_TRANSACTIONAL_TABLE")
                elif engine.dialect.name != "sqlite":
                    raise RecoveryError("DIALECT_UNSUPPORTED")
                metadata = await connection.run_sync(_reflect)
                header = {"kind": "header", "format": FORMAT, "dialect": engine.dialect.name,
                          "source_identity": _identity(engine),
                          "created_at": datetime.now(UTC).isoformat(),
                          "schema": _schema(metadata, engine.dialect)}
                with _private_file(archive) as raw:
                    created = True
                    with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as stream:
                        def write(record: dict[str, Any]) -> None:
                            line = _line(record)
                            digest.update(line)
                            stream.write(line)
                        write(header)
                        for table in metadata.sorted_tables:
                            counts[table.name] = 0
                            result = await connection.stream(select(table))
                            try:
                                async for row in result.mappings():
                                    write({"kind": "row", "table": table.name, "data": _encode(dict(row))})
                                    counts[table.name] += 1
                            finally:
                                await result.close()
                        stream.write(_line({"kind": "footer", "sha256": digest.hexdigest(), "counts": counts}))
        return {"tables": len(counts), "rows": sum(counts.values()), "sha256": digest.hexdigest(),
                "vector_restore_required": True}
    except BaseException:
        if created:
            archive.unlink(missing_ok=True)
        raise


def _validate_archive(stream: BinaryIO) -> tuple[dict[str, Any], dict[str, Any], dict[str, list[Any]]]:
    stream.seek(0)
    digest = hashlib.sha256()
    with gzip.GzipFile(fileobj=stream, mode="rb") as content:
        first = content.readline()
        header = json.loads(first)
        if header.get("kind") != "header" or header.get("format") != FORMAT:
            raise RecoveryError("ARCHIVE_FORMAT")
        digest.update(first)
        counts = dict.fromkeys(header["schema"], 0)
        seeds: dict[str, list[Any]] = {"alembic_version": [], "checkpoint_migrations": []}
        for line in content:
            record = json.loads(line)
            if record.get("kind") == "footer":
                if content.read(1) or record.get("sha256") != digest.hexdigest():
                    raise RecoveryError("CHECKSUM_MISMATCH")
                if record.get("counts") != counts:
                    raise RecoveryError("ROW_COUNTS_MISMATCH")
                return header, record, seeds
            if record.get("kind") != "row" or record.get("table") not in counts:
                raise RecoveryError("ARCHIVE_ROW")
            data = _decode(record["data"])
            names = {column["name"] for column in header["schema"][record["table"]]["columns"]}
            if not isinstance(data, dict) or set(data) != names:
                raise RecoveryError("ARCHIVE_COLUMNS")
            counts[record["table"]] += 1
            if record["table"] in seeds:
                seeds[record["table"]].append(record["data"])
            digest.update(line)
    raise RecoveryError("CHECKSUM_MISSING")


def _migrate(connection: Connection, project_root: Path) -> None:
    from alembic import command
    from alembic.config import Config

    if not (project_root / "alembic.ini").is_file():
        raise RecoveryError("PROJECT_ROOT_REQUIRED")
    config = Config(str(project_root / "alembic.ini"))
    config.set_main_option("script_location", str(project_root / "migrations"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


async def restore_database(
    engine: AsyncEngine, archive: Path, *, sqlite_schema: MetaData | None = None,
    project_root: Path | None = None,
) -> dict[str, Any]:
    """Reject existing schemas and derive target DDL only from trusted local code.

    sqlite_schema is a caller-owned schema for offline tests only; it is never
    accepted for MySQL. MySQL DDL may persist after a failure: use a fresh empty
    restore database for the next attempt, never retry by deleting data here.
    """
    dialect = engine.dialect.name
    if dialect == "mysql":
        if not re.fullmatch(r"tracemind_restore_[a-z0-9_]+", engine.url.database or ""):
            raise RecoveryError("TARGET_NAME_REQUIRES_TRACEMIND_RESTORE_PREFIX")
        if sqlite_schema is not None:
            raise RecoveryError("MYSQL_SCHEMA_MUST_USE_MIGRATIONS")
    elif dialect != "sqlite" or sqlite_schema is None:
        raise RecoveryError("SQLITE_REQUIRES_TRUSTED_TEST_SCHEMA")
    with Path(archive).open("rb") as raw:
        try:
            header, footer, seeds = _validate_archive(raw)
        except RecoveryError:
            raise
        except (ValueError, KeyError, TypeError, OSError, EOFError):
            raise RecoveryError("ARCHIVE_INVALID") from None
        if header["source_identity"] == _identity(engine):
            raise RecoveryError("SOURCE_TARGET_SAME")
        if header["dialect"] != dialect:
            raise RecoveryError("DIALECT_MISMATCH")
        async with engine.connect() as connection:
            locked = False
            try:
                if dialect == "mysql":
                    locked = await connection.scalar(text("SELECT GET_LOCK(:name, 0)"),
                        {"name": "tm_restore_" + _identity(engine)[:40]}) == 1
                    if not locked:
                        raise RecoveryError("TARGET_LOCKED")
                    collation=await connection.scalar(text("SELECT DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=DATABASE()"))
                    if collation != "utf8mb4_bin":
                        raise RecoveryError("TARGET_REQUIRES_UTF8MB4_BIN_COLLATION")
                existing = await connection.run_sync(_reflect)
                if existing.tables:
                    raise RecoveryError("TARGET_NOT_EMPTY")
                await connection.commit()
                if dialect == "sqlite":
                    assert sqlite_schema is not None
                    if header["schema"] != _schema(sqlite_schema, engine.dialect):
                        raise RecoveryError("SCHEMA_MISMATCH")
                    await connection.run_sync(sqlite_schema.create_all)
                    await connection.commit()
                else:
                    root = project_root or Path.cwd()
                    async with connection.begin():
                        await connection.run_sync(_migrate, root)
                    from retrieval_graph.bootstrap import setup_checkpoints
                    from retrieval_graph.settings import Settings
                    await setup_checkpoints(Settings(
                        mysql_dsn=SecretStr(engine.url.render_as_string(hide_password=False))))
                metadata = await connection.run_sync(_reflect)
                if _schema(metadata, engine.dialect) != header["schema"]:
                    raise RecoveryError("SCHEMA_MISMATCH_REQUIRES_MATCHING_MIGRATIONS")
                # Only these tables have trusted initializer seed rows. They did
                # not exist at the initial emptiness check; business rows are never deleted.
                for name in ("alembic_version", "checkpoint_migrations"):
                    if name in metadata.tables:
                        if dialect == "mysql":
                            current = await connection.execute(select(metadata.tables[name]))
                            actual = [_encode(dict(row)) for row in current.mappings()]
                            def canonical(values: list[Any]) -> list[str]:
                                return sorted(json.dumps(value, sort_keys=True) for value in values)
                            if canonical(actual) != canonical(seeds[name]):
                                raise RecoveryError("MIGRATION_VERSION_MISMATCH")
                        await connection.execute(metadata.tables[name].delete())
                raw.seek(0)
                restored = dict.fromkeys(metadata.tables, 0)
                skipped_auth_sessions = 0
                with gzip.GzipFile(fileobj=raw, mode="rb") as content:
                    next(content)
                    for line in content:
                        record = json.loads(line)
                        if record["kind"] == "footer":
                            break
                        table = metadata.tables[record["table"]]
                        if table.name == "tm_auth_sessions":
                            skipped_auth_sessions += 1
                        else:
                            await connection.execute(table.insert(), _decode(record["data"]))
                        restored[table.name] += 1
                if restored != footer["counts"]:
                    raise RecoveryError("ROW_COUNTS_MISMATCH")
                # Revalidate bytes before committing to detect changes to the
                # already-open archive while the restore was in progress.
                _validate_archive(raw)
                await connection.commit()
                return {"tables": len(restored), "rows": sum(restored.values()) - skipped_auth_sessions,
                        "sha256": footer["sha256"], "vector_restore_required": True,
                        "skipped_auth_sessions": skipped_auth_sessions, "all_users_must_login": True}
            except BaseException:
                await connection.rollback()
                raise
            finally:
                if locked:
                    await connection.execute(text("SELECT RELEASE_LOCK(:name)"),
                        {"name": "tm_restore_" + _identity(engine)[:40]})
                    await connection.commit()


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    from sqlalchemy.engine import make_url

    from retrieval_graph.settings import Settings
    from retrieval_graph.storage.sql import MetadataStore

    settings = Settings()
    if args.target_database:
        if args.command != "restore" or not re.fullmatch(r"tracemind_restore_[a-z0-9_]+", args.target_database):
            raise RecoveryError("TARGET_NAME_REQUIRES_TRACEMIND_RESTORE_PREFIX")
        target_url = make_url(settings.require_storage()).set(database=args.target_database)
        settings = settings.model_copy(update={"mysql_dsn": SecretStr(target_url.render_as_string(hide_password=False))})
    store = MetadataStore(settings)
    try:
        if args.command == "backup":
            return await backup_database(store.engine, args.archive)
        return await restore_database(store.engine, args.archive, project_root=Path.cwd())
    finally:
        await store.engine.dispose()


def main() -> None:
    """Run secret-safe backup/restore using environment-based SQL settings."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("backup", "restore"))
    parser.add_argument("archive", type=Path)
    parser.add_argument("--target-database", help="Restore database name; connection credentials stay in settings")
    args = parser.parse_args()
    try:
        result = asyncio.run(_run(args))
    except RecoveryError as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "RECOVERY_FAILED_CONNECTION_AND_DATA_HIDDEN"}
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    if "error" in result:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
