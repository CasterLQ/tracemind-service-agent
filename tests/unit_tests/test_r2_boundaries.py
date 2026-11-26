"""Exercise atomicity, lifecycle ownership and architecture separation."""

import ast
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import func, select

from retrieval_graph.errors import AppError
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.offline.ingestion import IngestionService
from retrieval_graph.online.query import QueryService
from retrieval_graph.storage.jobs import JobStore
from retrieval_graph.storage.models import IngestJobRow


@pytest.mark.anyio
async def test_outer_failure_rolls_back_nested_job_submission(runtime):
    metadata = runtime.metadata
    with pytest.raises(ValueError):
        async with metadata.uow() as outer:
            await JobStore(metadata).submit("alice", "atomic.txt", b"atomic fixture")
            async with metadata.session() as inner:
                assert inner is outer
                assert (
                    await inner.scalar(select(func.count()).select_from(IngestJobRow))
                    == 1
                )
            raise ValueError("fail after nested write")
    async with metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(IngestJobRow)) == 0


@pytest.mark.anyio
async def test_caught_inner_error_cannot_silently_commit(runtime):
    with pytest.raises(AppError, match="事务未完成"):
        async with runtime.metadata.uow():
            await JobStore(runtime.metadata).submit(
                "alice", "rollback.txt", b"rollback fixture"
            )
            try:
                async with runtime.metadata.session():
                    raise ValueError("inner failure")
            except ValueError:
                pass
    async with runtime.metadata.session() as session:
        assert await session.scalar(select(func.count()).select_from(IngestJobRow)) == 0


@pytest.mark.anyio
async def test_child_task_cannot_borrow_async_session(runtime):
    async def child():
        async with runtime.metadata.session():
            pass

    async with runtime.metadata.uow():
        with pytest.raises(RuntimeError, match="spawn"):
            await asyncio.create_task(child())


@pytest.mark.anyio
async def test_offline_executor_borrows_dependencies_without_closing_them(runtime):
    closed = []

    async def unexpected_close():
        closed.append(True)

    runtime.provider.close = unexpected_close
    runtime.vectors.close = unexpected_close
    runtime.settings.async_ingest_enabled = True
    job = await runtime.ingest_jobs.submit(
        "alice", "offline.txt", b"E07 filter inspection"
    )
    await runtime.ingest_jobs.execute(job["job_id"])
    assert (await runtime.ingest_jobs.store.detail("alice", job["job_id"]))[
        "status"
    ] == "completed"
    assert not closed
    assert not hasattr(
        IngestionService(
            runtime.settings, runtime.metadata, runtime.vectors, runtime.provider
        ),
        "app_graph",
    )


@pytest.mark.anyio
async def test_delete_hides_index_before_unlocked_external_cleanup(runtime):
    service = KnowledgeService(runtime)
    library = await service.create("alice", LibraryInput(name="cleanup"))
    kb = library["knowledge_base_id"]
    document, _ = await runtime.ingest("kb:" + kb, "delete.txt", b"delete fixture")
    original = runtime.vectors.delete

    async def checked(*args):
        runtime.metadata.transactions.assert_external_allowed()
        assert not await runtime.metadata.ready_generations("kb:" + kb)
        return await original(*args)

    runtime.vectors.delete = checked
    assert (await service.delete_index("alice", kb, document["document_id"]))[
        "status"
    ] == "deleted"


def test_application_dependency_directions():
    root = Path(__file__).resolve().parents[2] / "src/retrieval_graph"
    banned = {
        "online": (
            "retrieval_graph.offline",
            "retrieval_graph.ingestion",
            "retrieval_graph.ingest_jobs",
        ),
        "offline": (
            "retrieval_graph.online",
            "retrieval_graph.services",
            "retrieval_graph.graph",
            "retrieval_graph.index_graph",
            "retrieval_graph.api",
        ),
        "contracts": (
            "fastapi",
            "celery",
            "sqlalchemy",
            "retrieval_graph.storage",
            "retrieval_graph.apps",
        ),
    }
    for area, prefixes in banned.items():
        for path in (root / area).glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                names = (
                    [node.module or ""]
                    if isinstance(node, ast.ImportFrom)
                    else [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else []
                )
                assert not any(
                    name == p or name.startswith(p + ".")
                    for name in names
                    for p in prefixes
                ), (path, names)
    assert not hasattr(QueryService, "ingest") and not hasattr(
        QueryService, "index_documents"
    )


@pytest.mark.parametrize("role", ["online", "offline", "dispatcher"])
def test_role_imports_in_fresh_process(role):
    code = """
import importlib
import sys
importlib.import_module('retrieval_graph.apps.' + sys.argv[1])
if sys.argv[1] == 'online':
    # Opening the online role imports this graph; check the transitive boundary too.
    importlib.import_module('retrieval_graph.graph')
    banned = ('retrieval_graph.offline', 'retrieval_graph.ingestion', 'retrieval_graph.services')
else:
    banned = ('retrieval_graph.online', 'retrieval_graph.graph', 'retrieval_graph.index_graph',
              'retrieval_graph.services', 'retrieval_graph.api', 'retrieval_graph.storage.checkpoints')
assert not [name for name in sys.modules if any(name == b or name.startswith(b + '.') for b in banned)]
"""
    subprocess.run([sys.executable, "-c", code, role], check=True, timeout=20)


@pytest.mark.parametrize("submodule_first", [False, True])
def test_legacy_graph_exports_keep_compiled_objects(submodule_first):
    code = """
import importlib
import sys
if sys.argv[1] == 'True':
    importlib.import_module('retrieval_graph.graph')
    importlib.import_module('retrieval_graph.index_graph')
from retrieval_graph import graph, index_graph
assert graph is importlib.import_module('retrieval_graph.graph').graph
assert index_graph is importlib.import_module('retrieval_graph.index_graph').graph
assert callable(graph.ainvoke) and callable(index_graph.ainvoke)
"""
    subprocess.run(
        [sys.executable, "-c", code, str(submodule_first)], check=True, timeout=20
    )
