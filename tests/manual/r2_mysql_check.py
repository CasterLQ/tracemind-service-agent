"""Explicit R2 MySQL transaction check in a newly created isolated database.

Reads connection credentials locally, never prints them. Retains its tiny test
database for review; uses no real model, vectors, broker or container runtime.
"""

import argparse
import asyncio
import importlib.util
import json
import os
from pathlib import Path
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from retrieval_graph.settings import Settings


async def run(output: Path, *, sqlite: bool = False):
    """Exercise real account locks and the version API without real inference."""
    database = "tracemind_r2_" + uuid4().hex[:12] + "_test"
    output = output.resolve()
    assert output.is_relative_to(
        Path(__file__).resolve().parents[2] / "private-evidence"
    )
    output.mkdir(parents=True, exist_ok=True)
    if sqlite:
        url = make_url(
            "sqlite+aiosqlite:///" + (output / (database + ".sqlite3")).as_posix()
        )
    else:
        url = make_url(Settings().require_storage())
        assert url.drivername == "mysql+asyncmy"
        admin = create_async_engine(
            url.set(database="information_schema"),
            hide_parameters=True,
            connect_args={"connect_timeout": 5},
        )
        try:
            async with admin.begin() as conn:
                assert not await conn.scalar(
                    text(
                        "SELECT SCHEMA_NAME FROM INFORMATION_SCHEMA.SCHEMATA WHERE SCHEMA_NAME=:name"
                    ),
                    {"name": database},
                )
                await conn.execute(
                    text(
                        f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_bin"
                    )
                )
        finally:
            await admin.dispose()
        url = url.set(database=database)
    for field in Settings.model_fields:
        os.environ.pop(field.upper(), None)
    Settings.model_config["env_file"] = None
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    import httpx
    from langgraph.checkpoint.memory import InMemorySaver

    from retrieval_graph.api.app import create_app
    from retrieval_graph.auth_service import AuthService
    from retrieval_graph.services import RagRuntime
    from retrieval_graph.storage.models import Base
    from retrieval_graph.storage.sql import MetadataStore

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "r2_fakes", root / "tests/unit_tests/conftest.py"
    )
    fakes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fakes)
    settings = Settings(
        _env_file=None,
        mysql_dsn=SecretStr(url.render_as_string(hide_password=False)),
        auth_mode="session",
        call_timeout_seconds=3,
        embedding_model="synthetic",
        embedding_dimension=4,
        support_agent_enabled=True,
    )
    metadata = MetadataStore(settings)
    async with metadata.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    runtime = RagRuntime(
        settings,
        metadata,
        fakes.FakeVectors(),
        fakes.FakeProvider(),
        checkpointer=InMemorySaver(),
    )
    password = "R2-Synthetic-" + uuid4().hex
    await AuthService(metadata).provision("r2_owner", password)
    app = create_app(runtime=runtime)
    report = {
        "database": database,
        "storage": (
            "SQLite fixture only; no MySQL lock acceptance"
            if sqlite
            else "real MySQL, dedicated new database; SQLAlchemy declared schema"
        ),
        "provider": "FakeProvider",
        "vectors": "FakeVectors",
        "checkpoint": "InMemorySaver",
        "checks": [],
    }

    def save():
        (output / "result.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )

    output.mkdir(parents=True, exist_ok=True)
    async with app.router.lifespan_context(app):
        await runtime.ingest_jobs.close()
        settings.async_ingest_enabled = True
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:

            async def post(path, expected, **kwargs):
                response = await client.post(path, **kwargs)
                body = response.json()
                report["checks"].append(
                    {
                        "path": path,
                        "status": response.status_code,
                        "error": body.get("error", {}).get("code"),
                    }
                )
                save()
                if response.status_code != expected:
                    raise AssertionError(
                        "Unexpected API status; see sanitized result.json"
                    )
                return body

            login = await post(
                "/api/auth/login",
                200,
                json={"username": "r2_owner", "password": password},
            )
            client.headers["Authorization"] = "Bearer " + login["access_token"]
            kb = (
                await post(
                    "/api/knowledge-bases",
                    201,
                    json={"name": "R2 synthetic transaction check"},
                )
            )["knowledge_base_id"]
            path = "/api/knowledge-bases/" + kb
            source = await post(
                path + "/sources",
                201,
                files={
                    "file": ("r2.txt", b"E07 filter blocked. Stop before inspection.")
                },
            )
            device_scope = {
                "knowledge_model": "TracePump-Demo",
                "knowledge_version": "demo-v1",
            }
            scoped_source = await post(
                path + "/sources",
                201,
                files={
                    "file": (
                        "r2-device.txt",
                        b"TracePump-Demo E07 filter blocked. Stop before inspection.",
                    )
                },
                data=device_scope,
            )
            version = (
                await post(
                    path + "/versions",
                    201,
                    json={
                        "name": "v1",
                        "source_ids": [source["source_id"], scoped_source["source_id"]],
                        "samples": [
                            {"question": "E07", "source_id": source["source_id"]}
                        ],
                    },
                )
            )["version_id"]
            vp = path + "/versions/" + version
            preview = await post(vp + "/preview", 200)
            # First submission must be deduplicated, not just replaying completed jobs.
            from retrieval_graph.storage.models import IngestJobRow

            if sqlite:
                built = await post(
                    vp + "/build", 200, json={"preview_hash": preview["preview_hash"]}
                )
                report["concurrent_initial_build"] = (
                    "not exercised: SQLite has no MySQL row locks"
                )
            else:
                gate = asyncio.Event()

                async def submit_first():
                    await gate.wait()
                    return await client.post(
                        vp + "/build", json={"preview_hash": preview["preview_hash"]}
                    )

                submissions = [asyncio.create_task(submit_first()) for _ in range(4)]
                gate.set()
                responses = await asyncio.gather(*submissions)
                statuses = [r.status_code for r in responses]
                report["concurrent_initial_build"] = {
                    "requests": 4,
                    "statuses": statuses,
                }
                save()
                assert statuses == [200] * 4
                built = responses[0].json()
                assert all(r.json()["sources"] == built["sources"] for r in responses)
                async with metadata.session() as session:
                    jobs = await session.scalar(
                        select(func.count())
                        .select_from(IngestJobRow)
                        .where(IngestJobRow.user_id == "kb:" + version)
                    )
                assert (
                    jobs == 2
                    and len({item["job_id"] for item in built["sources"]}) == 2
                )
                report["concurrent_initial_build"].update(
                    job_rows=jobs, unique_manifest=True
                )
                save()
            for item in built["sources"]:
                await runtime.ingest_jobs.execute(item["job_id"])
            await post(vp + "/check", 200)
            await post(
                vp + "/review",
                200,
                json={"note": "Synthetic API fixture only; no human semantic review."},
            )
            await post(vp + "/publish", 200, json={"expected_current": None})
            # Concurrent duplicate builds use one account/library transaction and one job set.
            duplicate = await asyncio.gather(
                *(
                    client.post(
                        vp + "/build", json={"preview_hash": preview["preview_hash"]}
                    )
                    for _ in range(2)
                )
            )
            assert all(r.status_code == 200 for r in duplicate)
            assert duplicate[0].json()["sources"] == duplicate[1].json()["sources"]
            report["concurrent_build_idempotency"] = True

            # A real pending proposal contains current scoped evidence and a device snapshot.
            from retrieval_graph.knowledge_scope import current_scope, parse_scope
            from retrieval_graph.support.models import EventRow, TicketRow
            from retrieval_graph.support.service import SupportService
            from retrieval_graph.support.tools import SupportTools

            service = SupportService(metadata)
            await service.seed("r2_owner")
            run, _ = await service.start(
                "r2_owner", uuid4().hex, "A102 E07", "A102", kb
            )
            await service.set_state("r2_owner", run["run_id"], "running", {})
            scope_token = current_scope.set(
                parse_scope(
                    device_scope["knowledge_model"], device_scope["knowledge_version"]
                )
            )
            try:
                evidence = await SupportTools(runtime, run["data"]).execute(
                    "r2_owner", "search_knowledge", {"query": "E07"}
                )
            finally:
                current_scope.reset(scope_token)
            assert evidence["documents"]
            action = await service.prepare(
                "r2_owner",
                run["run_id"],
                "Synthetic inspection proposal",
                evidence["documents"],
                [
                    {
                        "kind": "get_device",
                        "value": await service.device("r2_owner", "A102"),
                    }
                ],
            )
            confirm_path = "/api/support/actions/" + action["action_id"] + "/confirm"
            if sqlite:
                confirmations = [await client.post(confirm_path) for _ in range(4)]
            else:
                gate = asyncio.Event()

                async def confirm_once():
                    await gate.wait()
                    return await client.post(confirm_path)

                tasks = [asyncio.create_task(confirm_once()) for _ in range(4)]
                gate.set()
                confirmations = await asyncio.gather(*tasks)
            statuses = [r.status_code for r in confirmations]
            report["same_action_confirmation"] = {
                "requests": 4,
                "mode": "serial fixture" if sqlite else "concurrent MySQL",
                "statuses": statuses,
            }
            save()
            assert statuses == [200] * 4
            assert len({r.json()["ticket_id"] for r in confirmations}) == 1
            async with metadata.session() as session:
                ticket_count = await session.scalar(
                    select(func.count())
                    .select_from(TicketRow)
                    .where(TicketRow.action_id == action["action_id"])
                )
                audit_count = await session.scalar(
                    select(func.count())
                    .select_from(EventRow)
                    .where(
                        EventRow.action_id == action["action_id"],
                        EventRow.kind == "ticket_created",
                    )
                )
            assert ticket_count == audit_count == 1
            report["same_action_confirmation"].update(
                ticket_rows=ticket_count,
                creation_audit_rows=audit_count,
                same_ticket=True,
            )
            save()

            auth = AuthService(metadata)
            await auth.provision("r2_reader", password)
            granted = await client.put(
                path + "/members", json={"user_id": "r2_reader", "role": "reader"}
            )
            assert granted.status_code == 200

            async def delayed_query(change, expected):
                login = await client.post(
                    "/api/auth/login",
                    json={"username": "r2_reader", "password": password},
                )
                assert login.status_code == 200
                reader = {"Authorization": "Bearer " + login.json()["access_token"]}
                entered, release = asyncio.Event(), asyncio.Event()

                async def delay():
                    metadata.transactions.assert_external_allowed()
                    entered.set()
                    await asyncio.wait_for(release.wait(), 8)

                runtime.provider.before_answer = delay
                task = asyncio.create_task(
                    client.post(
                        path + "/chat", json={"message": "E07?"}, headers=reader
                    )
                )
                try:
                    await asyncio.wait_for(entered.wait(), 5)
                    await asyncio.wait_for(change(reader), 3)
                finally:
                    release.set()
                result = await task
                runtime.provider.before_answer = None
                assert result.status_code == expected, (result.status_code, expected)
                return result.status_code

            async def revoke(_):
                assert (
                    await client.delete(path + "/members/r2_reader")
                ).status_code == 204

            report["revoke_during_model"] = await delayed_query(revoke, 404)
            save()
            assert (
                await client.put(
                    path + "/members", json={"user_id": "r2_reader", "role": "reader"}
                )
            ).status_code == 200

            async def logout_reader(headers):
                assert (
                    await client.post("/api/auth/logout", headers=headers)
                ).status_code == 200

            report["logout_during_model"] = await delayed_query(logout_reader, 401)
            save()

            async def rotate(_):
                await auth.provision("r2_reader", "R2-Rotated-" + uuid4().hex)

            report["rotation_during_model"] = await delayed_query(rotate, 401)
            save()

            await post("/api/auth/logout", 200)
            denied = await client.get(path)
            assert denied.status_code == 401
            report["logout_revoked"] = True

    # Reopen SQL independently after the application closed. A denied HTTP
    # response alone does not prove that an unauthorized answer was not saved.
    from retrieval_graph.knowledge_identity import session_owner
    from retrieval_graph.storage.accounts import AuthSessionRow
    from retrieval_graph.storage.models import DocumentRow, MessageRow, TurnRow

    audit_store = MetadataStore(settings)
    try:
        async with audit_store.session() as session:

            async def count(model, *conditions):
                return await session.scalar(
                    select(func.count()).select_from(model).where(*conditions)
                )

            reader_owner = session_owner(kb, "r2_reader")
            persistence = {
                "completed_jobs": await count(
                    IngestJobRow, IngestJobRow.status == "completed"
                ),
                "ready_documents": await count(
                    DocumentRow, DocumentRow.status == "ready"
                ),
                "ticket_rows": await count(TicketRow),
                "creation_audit_rows": await count(
                    EventRow, EventRow.kind == "ticket_created"
                ),
                "reader_turns": await count(TurnRow, TurnRow.user_id == reader_owner),
                "reader_completed_turns": await count(
                    TurnRow,
                    TurnRow.user_id == reader_owner,
                    TurnRow.status == "completed",
                ),
                "reader_ai_messages": await count(
                    MessageRow,
                    MessageRow.user_id == reader_owner,
                    MessageRow.role == "ai",
                ),
                "session_rows": await count(AuthSessionRow),
            }
        report["persistence_after_app_closed"] = persistence
        save()
        assert persistence["completed_jobs"] == persistence["ready_documents"] == 2
        assert persistence["ticket_rows"] == persistence["creation_audit_rows"] == 1
        assert persistence["reader_turns"] == 3
        assert (
            persistence["reader_completed_turns"]
            == persistence["reader_ai_messages"]
            == persistence["session_rows"]
            == 0
        )
    finally:
        await audit_store.close()
    report["status"] = "passed"
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--sqlite",
        action="store_true",
        help="Validate the scenario harness locally; never counts as MySQL acceptance.",
    )
    args = parser.parse_args()
    try:
        asyncio.run(run(args.output, sqlite=args.sqlite))
    except Exception as exc:
        original = getattr(exc, "orig", exc)
        code = (
            original.args[0]
            if original.args and isinstance(original.args[0], int)
            else None
        )
        args.output.mkdir(parents=True, exist_ok=True)
        (args.output / "failure.json").write_text(
            json.dumps({"type": type(exc).__name__, "mysql_code": code}),
            encoding="utf-8",
        )
        raise SystemExit(
            type(exc).__name__ + ": check sanitized result; connection details withheld"
        ) from None
