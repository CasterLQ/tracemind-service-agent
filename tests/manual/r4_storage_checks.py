"""Verify restricted MySQL grants and stale turn fences on R4-only resources."""

import asyncio
import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import update, text
from sqlalchemy.exc import SQLAlchemyError

from r3_fixture_server import fixture_settings
from retrieval_graph.errors import AppError
from retrieval_graph.storage.conversations import ConversationStore
from retrieval_graph.storage.models import TurnRow, utcnow
from retrieval_graph.storage.sql import MetadataStore

OUT = Path(__file__).resolve().parents[2] / "private-evidence/r4-20261113"


async def main():
    metadata = {
        role: MetadataStore(fixture_settings(OUT / (role + "-config.json")))
        for role in ("query", "knowledge", "worker")
    }
    admin = MetadataStore(fixture_settings(OUT / "real-services/fixture-config.json"))
    results = {}
    try:
        for role, statement in (
            ("query", "UPDATE tm_documents SET status=status WHERE 1=0"),
            (
                "worker",
                "UPDATE tm_knowledge_releases SET target_id=target_id WHERE 1=0",
            ),
            ("worker", "UPDATE tm_knowledge_sources SET content=content WHERE 1=0"),
            ("knowledge", "CREATE TABLE tm_r4_denied_probe (id INT)"),
        ):
            try:
                async with metadata[role].engine.begin() as connection:
                    await connection.execute(text(statement))
            except SQLAlchemyError as exc:
                errno = getattr(exc.orig, "args", [None])[0]
                assert errno in {1142, 1143}, errno
                results[role + "_" + statement.split()[1]] = "denied"
            else:
                raise AssertionError("Role exceeded its declared storage authority")
        # Independent engines, in addition to the HTTP two-process rehearsal.
        other = MetadataStore(metadata["query"].settings)
        try:
            a, b = ConversationStore(metadata["query"]), ConversationStore(other)
            key = uuid4().hex
            first = await a.claim_turn(
                "r4_lease_probe", None, key, "a" * 64, "synthetic fence probe"
            )
            async with admin.uow() as session:
                await session.execute(
                    update(TurnRow)
                    .where(TurnRow.turn_id == first.turn_id)
                    .values(lease_until=utcnow() - timedelta(seconds=1))
                )
            second = await b.claim_turn(
                "r4_lease_probe",
                first.thread_id,
                key,
                "a" * 64,
                "synthetic fence probe",
            )
            assert second.resumed and second.fence != first.fence
            try:
                async with metadata["query"].uow() as session:
                    await a._guard(session, first)
            except AppError as exc:
                assert exc.code == "TURN_FENCED"
            else:
                raise AssertionError("Old fence retained write authority")
            await b.interrupt(second, terminal=True)
            results.update(stale_fence_rejected=True, lease_takeover=True)
        finally:
            await other.close()
        (OUT / "storage-checks.json").write_text(
            json.dumps(results, indent=2), encoding="utf-8"
        )
        print(json.dumps(results))
    finally:
        for value in [*metadata.values(), admin]:
            await value.close()


if __name__ == "__main__":
    asyncio.run(main())
