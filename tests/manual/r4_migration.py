"""Audit 0014 to 0015 using a separate populated MySQL schema and legacy IDs."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from pydantic import SecretStr

from r3_fixture_server import fixture_settings
from scripts.backfill_manifests import backfill
from retrieval_graph.storage.manifests import digest
from retrieval_graph.storage.sql import MetadataStore
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.offline.ingestion import IngestionService
from r3_fixture_server import SyntheticProvider

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "private-evidence/r4-20261113"


async def main():
    settings = fixture_settings(OUT / "real-services/fixture-config.json")
    url = make_url(settings.require_storage())
    database = (
        url.database.removesuffix("_test") + "_migration_" + uuid4().hex[:6] + "_test"
    )
    admin = create_async_engine(
        url.set(database="information_schema"), hide_parameters=True
    )
    try:
        async with admin.begin() as connection:
            await connection.execute(
                text(
                    f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                )
            )
    finally:
        await admin.dispose()
    source = MetadataStore(settings)
    vectors = MilvusStore(settings)
    personal, _ = await IngestionService(
        settings, source, vectors, SyntheticProvider()
    ).ingest(
        "r3_demo",
        "legacy-personal.md",
        b"# Legacy personal\nE07 filter private historical source.",
    )
    async with source.uow() as session:
        chunk_id = await session.scalar(
            text("SELECT chunk_id FROM tm_chunks WHERE document_id=:doc"),
            {"doc": personal["document_id"]},
        )
    values = settings.model_dump()
    values["mysql_dsn"] = SecretStr(
        url.set(database=database).render_as_string(hide_password=False)
    )
    target = MetadataStore(type(settings).model_validate(values))

    def migrate(connection, revision):
        config = Config(str(ROOT / "alembic.ini"))
        config.attributes["connection"] = connection
        command.upgrade(config, revision)

    async def inventory(connection, columns):
        result = {}
        for table, names in columns.items():
            if table == "alembic_version":
                continue
            rows = [
                list(row)
                for row in (
                    await connection.execute(
                        text(
                            "SELECT "
                            + ",".join("`" + n + "`" for n in names)
                            + " FROM `"
                            + table
                            + "`"
                        )
                    )
                ).all()
            ]
            canonical = sorted(
                json.dumps(
                    row,
                    default=lambda v: v.hex() if isinstance(v, bytes) else str(v),
                    sort_keys=True,
                )
                for row in rows
            )
            result[table] = {"count": len(rows), "sha256": digest(canonical)}
        return result

    try:
        async with target.engine.begin() as connection:
            await connection.run_sync(lambda c: migrate(c, "0014"))
            columns = await connection.run_sync(
                lambda c: {
                    t: [v["name"] for v in inspect(c).get_columns(t)]
                    for t in inspect(c).get_table_names()
                }
            )
            await connection.execute(text("SET FOREIGN_KEY_CHECKS=0"))
            async with source.engine.connect() as original:
                for table, names in columns.items():
                    if table == "alembic_version":
                        continue
                    selection = ",".join("`" + n + "`" for n in names)
                    rows = (
                        (
                            await original.execute(
                                text(f"SELECT {selection} FROM `{table}`")
                            )
                        )
                        .mappings()
                        .all()
                    )
                    if rows:
                        await connection.execute(
                            text(
                                f"INSERT INTO `{table}` ({selection}) VALUES ("
                                + ",".join(":" + n for n in names)
                                + ")"
                            ),
                            [dict(row) for row in rows],
                        )
            await connection.execute(text("SET FOREIGN_KEY_CHECKS=1"))
            before = await inventory(connection, columns)
        async with target.engine.begin() as connection:
            await connection.run_sync(lambda c: migrate(c, "head"))
            after = await inventory(connection, columns)
        assert before == after
        mapped = await backfill(target, apply=True)
        async with target.engine.connect() as connection:
            sealed = await inventory(connection, columns)
        assert before == sealed, (
            "Mapping may add facts but must not rewrite old rows/quality"
        )
        assert len(await target.evidence("r3_demo", [chunk_id])) == 1
        assert await target.evidence("r3_reader", [chunk_id]) == []
        from langgraph.checkpoint.memory import InMemorySaver
        from retrieval_graph.online.query import QueryService
        from retrieval_graph.knowledge_service import KnowledgeService
        from retrieval_graph.version_service import VersionService
        from retrieval_graph.knowledge_identity import session_owner
        from retrieval_graph.storage.evidence import EvidenceStore

        ids = json.loads((OUT / "real-ids.json").read_text())
        async with target.uow() as session:
            turn = await session.scalar(
                text(
                    "SELECT turn_id FROM tm_turns WHERE thread_id=:thread ORDER BY created_at LIMIT 1"
                ),
                {"thread": ids["old_thread"]},
            )
        runtime = QueryService(
            target.settings,
            target,
            vectors,
            SyntheticProvider(),
            checkpointer=InMemorySaver(),
        )
        async with VersionService(KnowledgeService(runtime)).scope(
            "r3_demo", ids["kb"], ids["old_thread"]
        ):
            citation = await EvidenceStore(target).citation(
                session_owner(ids["kb"], "r3_demo"),
                ids["old_thread"],
                turn,
                ids["old_citation"]["chunk_id"],
            )
        assert citation["source_status"] == "current"
        result = {
            "status": "passed",
            "database": database,
            "from": "0014",
            "to": "0015",
            "tables": before,
            "ddl_preserved_all_old_columns": before == after,
            "backfill_preserved_all_old_columns": before == sealed,
            "mapping": mapped,
            "personal_owner_read": True,
            "other_user_read": False,
            "old_thread_citation_available": True,
            "rollback": "retained-compatible reader only; no destructive downgrade",
        }
        (OUT / "migration-result.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "status": "passed",
                    "tables": len(before),
                    "mapped": len(mapped["mapped"]),
                    "pending": len(mapped["pending"]),
                }
            )
        )
    finally:
        await source.close()
        await target.close()
        await vectors.close()


if __name__ == "__main__":
    asyncio.run(main())
