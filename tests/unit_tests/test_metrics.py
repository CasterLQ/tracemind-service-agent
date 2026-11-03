import httpx
import pytest
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families

pytestmark = pytest.mark.anyio


async def test_metrics_project_fixed_labels_and_known_usage_without_content():
    from retrieval_graph.metrics import Metrics

    metrics = Metrics(True, "api")
    metrics.observe("model_attempt", {"kind": "chat", "user_id": "private-user"})
    metrics.observe(
        "model_call", {"kind": "chat", "http_success": True, "latency_ms": 125}
    )
    metrics.observe(
        "chat_stage_finished",
        {
            "success": True,
            "tokens_in": 12,
            "tokens_out": None,
            "question": "private-question",
        },
    )
    metrics.http("GET", "/api/conversations/private-id/messages", 200, 0.1)
    metrics.http("GET", "/api/conversations/{thread_id}/messages", 404, 0.2)
    text = metrics.render().decode()
    assert (
        "private-user" not in text
        and "private-question" not in text
        and "private-id" not in text
    )
    assert 'tracemind_model_attempts_total{component="api",kind="chat"} 1.0' in text
    assert (
        'tracemind_tokens_total{component="api",direction="input",kind="chat"} 12.0'
        in text
    )
    assert "tracemind_usage_missing_total" in text
    assert "unmatched" in text
    assert "tracemind_model_calls_seconds_count" in text
    assert (
        'tracemind_model_attempts_total{component="api",kind="chat"} 1.0'
        not in Metrics(True, "api").render().decode()
    )


async def test_api_metrics_capture_auth_failure_and_template_route(
    runtime, monkeypatch
):
    from retrieval_graph.api.app import create_app
    from retrieval_graph.metrics import Metrics

    runtime.settings.metrics_enabled = True

    async def noop(self, settings, **kwargs):
        pass

    monkeypatch.setattr(Metrics, "publish_once", noop)
    app = create_app(runtime=runtime)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/api/documents")).status_code == 401
            assert (
                await client.get(
                    "/api/conversations/" + "e" * 32 + "/messages",
                    headers={"Authorization": "Bearer " + "a" * 32},
                )
            ).status_code == 404
    text = app.state.metrics.render().decode()
    assert 'status="401"' in text and 'status="404"' in text
    assert "eeeeeeee" not in text
    assert "/api/conversations/{thread_id}/messages" in text


async def test_exporter_merges_api_worker_snapshots_and_owned_queue(runtime):
    from retrieval_graph.metrics import Metrics
    from retrieval_graph.metrics_exporter import Exporter

    api, worker = Metrics(True, "api"), Metrics(True, "worker")
    for rec in [api, worker]:
        rec.observe("model_attempt", {"kind": "embedding"})

    class Redis:
        async def get(self, key):
            if key.endswith(":api"):
                return api.snapshot()
            if key.endswith(":worker"):
                return worker.snapshot()
            if key.endswith(":worker_heartbeat"):
                return b"alive"

        async def llen(self, key):
            return 2

        async def ping(self):
            return True

    exporter = Exporter(
        runtime.settings,
        metadata=runtime.metadata,
        vectors=runtime.vectors,
        redis=Redis(),
    )
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert text.count("# HELP tracemind_model_attempts_total") == 1
    assert (
        'component="api",kind="embedding"' in text
        and 'component="worker",kind="embedding"' in text
    )
    assert 'tracemind_component_up{component="api"} 1.0' in text
    assert 'tracemind_ingest_jobs{status="queued"} 0.0' in text
    assert "tracemind_broker_queue_messages 8.0" in text
    list(text_string_to_metric_families(text))


async def test_exporter_rejects_invalid_snapshot_without_fake_api_online(runtime):
    from retrieval_graph.metrics_exporter import Exporter

    class Redis:
        async def get(self, key):
            return b"{broken" if key.endswith(":api") else None

        async def llen(self, key):
            return 0

        async def ping(self):
            return True

    exporter = Exporter(
        runtime.settings,
        metadata=runtime.metadata,
        vectors=runtime.vectors,
        redis=Redis(),
    )
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert 'tracemind_component_up{component="api"} 0.0' in text
    assert 'tracemind_component_up{component="worker"} 0.0' in text
    assert 'tracemind_dependency_up{dependency="redis"} 1.0' in text
