"""Pin independent HTTP role boundaries and the asynchronous public contract."""

import httpx
import pytest

from retrieval_graph.api.app import create_app
from retrieval_graph.knowledge_service import KnowledgeService, LibraryInput
from retrieval_graph.settings import Settings


@pytest.mark.anyio
async def test_knowledge_role_registers_durable_tasks_and_retires_sync(runtime):
    runtime.settings.async_ingest_enabled = True
    runtime.settings.legacy_sync_enabled = False
    quota_calls = []

    async def quota(user, scope):
        quota_calls.append((user, scope))

    runtime.rate_limiter.check = quota
    app = create_app(runtime=runtime, role="knowledge")
    async with app.router.lifespan_context(app):
        assert runtime.ingest_jobs.dispatcher is None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers={"Authorization": "Bearer " + next(iter(runtime.settings.dev_auth_tokens))}) as client:
            svc = KnowledgeService(runtime)
            library = await svc.create("alice", LibraryInput(name="R3 API"))
            kb = library["knowledge_base_id"]
            source = await svc.upload("alice", kb, "api.txt", b"Actual source")
            url = f"/api/v2/knowledge-bases/{kb}/sources/{source['source_id']}/preview-jobs"
            response = await client.post(url, headers={"Idempotency-Key": "a" * 32})
            assert response.status_code == 202
            task = response.json()
            assert task["status"] == "queued" and response.headers["Location"].endswith(task["job_id"])
            assert (await client.get(response.headers["Location"])).json()["status"] == "queued"
            assert (await client.get(response.headers["Location"] + "/result")).status_code == 409
            assert quota_calls == [("alice", "upload")]
            assert (await client.post(response.headers["Location"] + "/retry")).status_code == 202
            assert quota_calls == [("alice", "upload"), ("alice", "upload")]
            assert (await client.post(f"/api/knowledge-bases/{kb}/sources/{source['source_id']}/preview")).status_code == 410
            assert (await client.post("/api/chat", json={"message": "x"})).status_code == 404


def test_query_role_excludes_management_and_v2_tasks():
    app = create_app(settings=Settings(_env_file=None), role="query")
    paths = app.openapi()["paths"]
    assert "/api/chat" in paths
    assert "/api/knowledge-bases/{kb}/chat" in paths
    assert "/api/knowledge-bases/{kb}/sources" not in paths
    assert not any(path.startswith("/api/v2/") for path in paths)


def test_gateway_route_inventory_matches_query_openapi():
    import json
    from pathlib import Path

    schema = create_app(settings=Settings(_env_file=None), role="query").openapi()
    expected = sorted([method.upper(), path] for path, operations in schema["paths"].items() if path.startswith("/api/") for method in operations if method in {"get", "post", "put", "delete", "patch"})
    text = (Path(__file__).resolve().parents[2] / "frontend/server.mjs").read_text(encoding="utf-8")
    block = text.split("const queryRoutes = ", 1)[1].split(";\n// END GENERATED QUERY ROUTES", 1)[0]
    assert json.loads(block) == expected


@pytest.mark.anyio
async def test_management_runtime_needs_only_sql_configuration(runtime):
    from retrieval_graph.apps.management import ManagementRuntime

    settings = runtime.settings.model_copy(update={"chat_api_key": "", "embedding_api_key": "", "chat_model": "", "embedding_model": "", "embedding_dimension": 0})
    management = ManagementRuntime(settings)
    app = create_app(runtime=management, role="knowledge")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/health")
            assert response.status_code == 200
            assert response.json()["role"] == "knowledge"


@pytest.mark.anyio
async def test_management_health_rejects_missing_processing_schema(runtime):
    from retrieval_graph.storage.processing_models import ArtifactRow

    app = create_app(runtime=runtime, role="knowledge")
    async with app.router.lifespan_context(app):
        async with runtime.metadata.engine.begin() as connection:
            await connection.run_sync(ArtifactRow.__table__.drop)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get("/health")
            assert response.status_code == 503
