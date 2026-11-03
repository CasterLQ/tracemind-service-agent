"""Create only the configured project database and apply its migrations."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CHECKPOINT_TABLES, CheckpointAdapter


async def setup_checkpoints(settings: Settings) -> list[str]:
    """Initialize only the registered saver tables in this project database."""
    adapter = await CheckpointAdapter.open(settings, setup=True)
    try:
        await adapter.health()
        return sorted(CHECKPOINT_TABLES)
    finally:
        await adapter.close()


def database_error(exc: SQLAlchemyError) -> AppError:
    """Classify a few driver codes without copying driver messages or passwords."""
    original = getattr(exc, "orig", None)
    args = getattr(original, "args", ())
    number = args[0] if args and isinstance(args[0], int) else None
    if number == 1044:
        return AppError(
            "MYSQL_PERMISSION_DENIED", "MySQL 账号没有项目数据库的创建或访问权限。"
        )
    if number in {1045, 1698}:
        return AppError("MYSQL_AUTH_FAILED", "MySQL 账号认证失败或没有项目数据库权限。")
    if number == 1049:
        return AppError("MYSQL_DATABASE_MISSING", "项目数据库不存在或无法访问。")
    return AppError("MYSQL_UNAVAILABLE", "MySQL 连接或迁移失败，请检查服务和账号权限。")


async def ensure_database(settings: Settings) -> dict[str, str]:
    """Connect without selecting a database; never drop or modify other schemas."""
    url = make_url(settings.require_storage())
    if url.drivername != "mysql+asyncmy":
        raise AppError("CONFIG_INVALID", "自动建库仅支持 MySQL asyncmy 连接。")
    name = url.database
    # require_storage validates this strict identifier before any DDL interpolation.
    assert name is not None
    engine = create_async_engine(
        url.set(database=""),
        isolation_level="AUTOCOMMIT",
        hide_parameters=True,
        connect_args={"connect_timeout": max(1, int(settings.call_timeout_seconds))},
    )
    try:
        async with asyncio.timeout(settings.call_timeout_seconds):
            async with engine.connect() as connection:
                await connection.execute(
                    text(
                        f"CREATE DATABASE IF NOT EXISTS \u0060{name}\u0060 "
                        "CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                    )
                )
                version = str(await connection.scalar(text("SELECT VERSION()")))
        return {"database": name, "server_version": version}
    except SQLAlchemyError as exc:
        raise database_error(exc) from None
    except TimeoutError:
        raise AppError("MYSQL_TIMEOUT", "MySQL 建库操作超时。") from None
    finally:
        await engine.dispose()


async def bootstrap(settings: Settings, project_root: Path) -> dict[str, Any]:
    """Freeze configuration across database creation and Alembic migration."""
    ini = project_root / "alembic.ini"
    if not ini.is_file():
        raise AppError(
            "PROJECT_ROOT_REQUIRED", "请从包含 alembic.ini 的项目根目录运行。"
        )
    result: dict[str, Any] = await ensure_database(settings)
    engine = create_async_engine(
        settings.require_storage(),
        hide_parameters=True,
        connect_args={"connect_timeout": max(1, int(settings.call_timeout_seconds))},
    )
    try:
        async with asyncio.timeout(settings.call_timeout_seconds):
            async with engine.begin() as connection:

                def migrate(sync_connection: Connection) -> list[str]:
                    config = Config(str(ini))
                    config.set_main_option(
                        "script_location", str(project_root / "migrations")
                    )
                    config.attributes["connection"] = sync_connection
                    command.upgrade(config, "head")
                    expected = {
                        "tm_documents",
                        "tm_chunks",
                        "tm_conversations",
                        "tm_messages",
                        "tm_turns",
                        "tm_memories",
                        "tm_memory_settings",
                        "tm_turn_events",
                        "tm_ingest_jobs",
                        "tm_knowledge_bases",
                        "tm_knowledge_members",
                        "tm_knowledge_sources",
                        "alembic_version",
                    }
                    actual = set(inspect(sync_connection).get_table_names())
                    if not expected <= actual:
                        raise AppError(
                            "MYSQL_MIGRATION_INCOMPLETE", "项目表尚未完整创建。"
                        )
                    return sorted(expected)

                result["tables"] = await connection.run_sync(migrate)
        result["tables"] += await setup_checkpoints(settings)
        result["checkpoint_backend"] = "mysql"
        result["status"] = "created_or_verified_and_migrated"
        return result
    except SQLAlchemyError as exc:
        raise database_error(exc) from None
    except TimeoutError:
        raise AppError("MYSQL_TIMEOUT", "MySQL 迁移操作超时。") from None
    finally:
        await engine.dispose()


def main() -> None:
    """Print only safe status; take all credentials from local settings."""
    try:
        report = asyncio.run(bootstrap(Settings(), Path.cwd()))
    except AppError as exc:
        sys.stdout.write(
            json.dumps(
                {"status": "not_completed", "code": exc.code, "message": exc.message},
                ensure_ascii=True,
            )
            + "\n"
        )
        raise SystemExit(1) from None
    except Exception:
        sys.stdout.write(
            '{"status":"not_completed","code":"BOOTSTRAP_FAILED","message":"Check local configuration; credentials hidden"}\n'
        )
        raise SystemExit(1) from None
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
