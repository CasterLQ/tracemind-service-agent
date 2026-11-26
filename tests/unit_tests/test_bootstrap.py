"""Protect schema scope and prevent credential disclosure during provisioning."""

from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from retrieval_graph.bootstrap import database_error, ensure_database
from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings

pytestmark = pytest.mark.anyio


async def test_only_project_schema_can_be_created(monkeypatch):
    import retrieval_graph.bootstrap as module

    calls = []

    class Connection:
        async def execute(self, statement):
            calls.append(str(statement))

        async def scalar(self, statement):
            return "8.0.synthetic"

    class Engine:
        @asynccontextmanager
        async def connect(self):
            yield Connection()

        async def dispose(self):
            pass

    def factory(url, **kwargs):
        assert not url.database and kwargs["hide_parameters"] is True
        return Engine()

    monkeypatch.setattr(module, "create_async_engine", factory)
    config = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(
            "mysql+asyncmy://test:private-password@192.168.88.128:3306/tracemind_rag"
        ),
    )
    result = await ensure_database(config)
    assert result["database"] == "tracemind_rag"
    assert len(calls) == 1 and "CREATE DATABASE IF NOT EXISTS" in calls[0]
    assert "tracemind_rag" in calls[0] and "DROP" not in calls[0]
    assert "private-password" not in str(result)

    invalid = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(
            "mysql+asyncmy://test:private-password@192.168.88.128:3306/other_project"
        ),
    )
    with pytest.raises(AppError) as error:
        await ensure_database(invalid)
    assert error.value.code == "CONFIG_INVALID"
    assert len(calls) == 1


async def test_driver_auth_errors_are_safely_classified():
    class DriverError(Exception):
        pass

    exc = OperationalError("connect", {}, DriverError(1045, "secret-password"))
    error = database_error(exc)
    assert error.code == "MYSQL_AUTH_FAILED"
    assert "secret-password" not in str(error)
    denied = database_error(
        OperationalError("create", {}, DriverError(1044, "secret-password"))
    )
    assert denied.code == "MYSQL_PERMISSION_DENIED"


async def test_split_database_credentials_encode_special_characters_and_dsn_precedence():
    config = Settings(
        _env_file=None,
        db_user=SecretStr("admin"),
        db_password=SecretStr("synthetic@:/#%password"),
    )
    parsed = make_url(config.require_storage())
    assert parsed.password == "synthetic@:/#%password"
    assert parsed.database == "tracemind_rag" and parsed.host == "192.168.88.128"
    assert "synthetic@:/#%password" not in repr(config)
    config.mysql_dsn = SecretStr("mysql+asyncmy://other:x@127.0.0.1/tracemind_override")
    assert make_url(config.require_storage()).database == "tracemind_override"


async def test_bootstrap_migration_uses_frozen_shared_connection(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine

    import retrieval_graph.bootstrap as module

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bootstrap.db'}")
    config = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(
            "mysql+asyncmy://test:synthetic@192.168.88.128/tracemind_frozen"
        ),
    )

    async def ensure(settings):
        return {"database": "tracemind_frozen", "server_version": "synthetic"}

    def factory(dsn, **kwargs):
        assert make_url(dsn).database == "tracemind_frozen"
        return engine

    monkeypatch.setattr(module, "ensure_database", ensure)

    async def setup_checkpoints(settings):
        assert make_url(settings.require_storage()).database == "tracemind_frozen"
        return []

    monkeypatch.setattr(module, "setup_checkpoints", setup_checkpoints)
    monkeypatch.setattr(module, "create_async_engine", factory)
    monkeypatch.setenv(
        "MYSQL_DSN", "mysql+asyncmy://test:synthetic@127.0.0.1/tracemind_wrong"
    )
    result = await module.bootstrap(config, Path.cwd())
    assert result["status"] == "created_or_verified_and_migrated"
    assert set(result["tables"]) == {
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
