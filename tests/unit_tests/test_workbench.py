import pytest
import httpx

from retrieval_graph.api.app import create_app

pytestmark = pytest.mark.anyio


@pytest.fixture
async def legacy_client(runtime):
    runtime.settings.legacy_web_enabled = True
    app = create_app(runtime=runtime)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield client


async def test_default_api_does_not_serve_frontend(client):
    for path in ("/", "/legacy", "/assets/workbench.js"):
        assert (await client.get(path)).status_code == 404


async def test_workbench_and_whitelisted_assets_are_public_and_no_store(legacy_client):
    client = legacy_client
    for path, content_type in [
        ("/", "text/html"),
        ("/assets/app.js", "javascript"),
        ("/assets/state.mjs", "javascript"),
        ("/assets/styles.css", "text/css"),
        ("/assets/mark.svg", "image/svg+xml"),
        ("/assets/stream.mjs", "javascript"),
        ("/assets/workbench.js", "javascript"),
        ("/assets/workbench.css", "text/css"),
    ]:
        response = await client.get(path, headers={"Authorization": ""})
        assert response.status_code == 200
        assert content_type in response.headers["content-type"]
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
    html = await client.get("/")
    assert "default-src 'self'" in html.headers["content-security-policy"]
    assert "unsafe-inline" not in html.headers["content-security-policy"]
    assert "知迹" in html.text and "访问令牌" in html.text
    assert '/assets/workbench.js' in html.text
    assert "a" * 32 not in html.text


async def test_legacy_workbench_remains_available_with_original_assets(legacy_client):
    client = legacy_client
    response = await client.get("/legacy", headers={"Authorization": ""})
    assert response.status_code == 200
    assert "/assets/app.js" in response.text
    assert "TraceMind Vue Workbench" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert "unsafe-inline" not in response.headers["content-security-policy"]


@pytest.mark.parametrize(
    "path",
    [
        "/assets/.env",
        "/assets/app.py",
        "/assets/unknown.js",
        "/assets/%2e%2e/.env",
        "/assets/%2e%2e%2fsettings.py",
    ],
)
async def test_workbench_cannot_serve_private_or_arbitrary_files(legacy_client, path):
    client = legacy_client
    response = await client.get(path)
    assert response.status_code == 404
    assert "CHAT_API_KEY=" not in response.text


async def test_workbench_keeps_api_auth_and_swagger(client):
    assert (await client.get("/docs")).status_code == 200
    assert (
        await client.get("/api/documents", headers={"Authorization": ""})
    ).status_code == 401
    assert (await client.get("/api/documents")).status_code == 200
