"""Prepare isolated real-service resources for R3 acceptance without model calls."""

import argparse
import asyncio
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph.settings import Settings


async def prepare(output, identity=None):
    """Create a dedicated database, namespace and protected fixture config."""
    from alembic import command
    from alembic.config import Config
    from redis.asyncio import Redis

    from retrieval_graph.auth_service import AuthService
    from retrieval_graph.storage.milvus import MilvusStore
    from retrieval_graph.storage.sql import MetadataStore

    output = output.resolve()
    root = Path(__file__).resolve().parents[2]
    assert output.is_relative_to(root / "private-evidence")
    output.mkdir(parents=True, exist_ok=identity is not None)
    resume = identity is not None
    identity = identity or uuid4().hex[:12]
    assert re.fullmatch(r"[a-f0-9]{12}", identity)
    database = "tracemind_r3_" + identity + "_test"
    original = Settings()
    url = make_url(original.require_storage())
    assert url.drivername == "mysql+asyncmy"
    admin = create_async_engine(url.set(database="information_schema"), hide_parameters=True, connect_args={"connect_timeout": 5})
    try:
        async with admin.begin() as connection:
            if resume:
                assert await connection.scalar(text("SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME=:name"), {"name": database})
            else:
                await connection.execute(text(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"))
    finally:
        await admin.dispose()
    values = original.model_dump()
    values.update(mysql_dsn=SecretStr(url.set(database=database).render_as_string(hide_password=False)), auth_mode="session", app_environment="development", dev_auth_tokens={}, legacy_sync_enabled=False, async_ingest_enabled=True, processing_submissions_enabled=True, support_agent_enabled=False, mcp_read_enabled=False, mcp_auth_tokens={}, rate_limit_enabled=False, metrics_enabled=True, observability_enabled=False, chat_api_key=SecretStr("synthetic"), chat_model="synthetic", chat_base_url="http://127.0.0.1:18187/v1", embedding_api_key=SecretStr("synthetic"), embedding_model="synthetic", embedding_base_url="http://127.0.0.1:18187/v1", embedding_dimension=4, processing_queue="tracemind_r3_" + identity + "_v2", ingest_redis_prefix="tracemind:r3:" + identity + ":", metrics_redis_prefix="tracemind:r3metrics:" + identity + ":", milvus_collection="tracemind_r3_" + identity, call_timeout_seconds=10, processing_lease_seconds=90)
    settings = Settings.model_validate(values)
    data = {name: value.get_secret_value() if isinstance(value, SecretStr) else value for name, value in settings.model_dump().items()}
    config_path = output / "fixture-config.json"
    config_path.write_text(json.dumps(data), encoding="utf-8")
    os.chmod(config_path, 0o600)
    result = {"identity": identity, "database": database, "collection": settings.milvus_collection, "queue": settings.processing_queue, "migration": "0013", "model": "explicit synthetic Chat and loopback HTTP embedding fixture", "remote_directory": "/home/lqtoday/tracemind-r3-test-" + identity}
    (output / "setup.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    metadata = MetadataStore(settings)
    vectors = MilvusStore(settings)
    redis = Redis.from_url(settings.require_redis(), socket_connect_timeout=5, socket_timeout=5)
    try:
        async with metadata.engine.begin() as connection:
            def migrate(sync_connection):
                config = Config(str(root / "alembic.ini"))
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")
            await connection.run_sync(migrate)
        await AuthService(metadata).provision("r3_demo", "R3-Synthetic-Only-2026!")
        await AuthService(metadata).provision("r3_reader", "R3-Synthetic-Reader-2026!")
        await vectors.ensure()
        await redis.ping()
        assert not await redis.llen(settings.ingest_redis_prefix + settings.processing_queue)
        print(json.dumps(result))
    finally:
        await redis.aclose()
        await vectors.close()
        await metadata.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume-identity")
    args = parser.parse_args()
    asyncio.run(prepare(args.output, args.resume_identity))
