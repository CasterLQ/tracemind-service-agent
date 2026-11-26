"""Exercise role freshness, durable-task metrics and read-only health probes."""

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from time import time

import pytest
from prometheus_client import generate_latest
from pydantic import SecretStr

from retrieval_graph.metrics import Metrics
from retrieval_graph.metrics_exporter import Exporter, parse_snapshot
from retrieval_graph.storage.models import utcnow
from retrieval_graph.storage.processing_models import ProcessingJobRow

pytestmark = pytest.mark.anyio


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.fail = False

    async def ping(self):
        if self.fail:
            raise RuntimeError("private-connection-string")
        return True

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, **kwargs):
        await self.ping()
        self.values[key] = value

    async def llen(self, key):
        await self.ping()
        return 3 if "processing" in key else 2


async def test_exporter_collects_all_roles_and_keeps_queue_protocols_separate(runtime):
    redis = MemoryRedis()
    prefix = runtime.settings.metrics_redis_prefix
    for role in ("api", "worker", "query-api", "knowledge-api", "dispatcher"):
        metrics = Metrics(True, role)
        metrics.observe("model_attempt", {"kind": "embedding"})
        redis.values[prefix + role] = metrics.snapshot()
    redis.values[prefix + "worker_heartbeat"] = json.dumps({"published_at": time()})
    redis.values[prefix + "dispatcher_heartbeat"] = json.dumps({"published_at": time()})
    exporter = Exporter(runtime.settings, metadata=runtime.metadata, vectors=runtime.vectors, redis=redis)
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    for role in ("api", "worker", "query-api", "knowledge-api", "dispatcher"):
        assert f'tracemind_component_up{{component="{role}"}} 1.0' in text
        assert f'component="{role}",kind="embedding"' in text
    assert text.count("# HELP tracemind_model_attempts_total") == 1
    assert "tracemind_broker_queue_messages 8.0" in text
    assert "tracemind_processing_broker_queue_messages 24.0" in text
    redis.fail = True
    await exporter.refresh()
    failed = generate_latest(exporter.registry).decode()
    assert "tracemind_processing_broker_queue_messages NaN" in failed
    assert "tracemind_broker_queue_messages NaN" in failed


async def test_api_roles_and_dispatcher_expire_quickly_but_worker_counters_survive():
    for role in ("api", "query-api", "knowledge-api", "dispatcher", "worker"):
        metrics = Metrics(True, role)
        metrics.observe("model_attempt", {"kind": "embedding"})
        payload = json.loads(metrics.snapshot())
        payload["published_at"] = time() - 60
        families, stamp = parse_snapshot(json.dumps(payload), role)
        assert bool(stamp) is (role == "worker")
        assert bool(families) is (role == "worker")


async def test_exporter_v2_status_kind_and_age_become_unknown_on_sql_failure(runtime):
    now = utcnow()
    async with runtime.metadata.session() as session:
        session.add(ProcessingJobRow(job_id="f" * 32, kind="preview", knowledge_base_id="private-kb", submitted_by="private-user", request_key="a" * 32, input_fingerprint="b" * 64, input_data={}, status="queued", stage="queued", trace_id="c" * 32, created_at=now - timedelta(seconds=120), updated_at=now, expires_at=now + timedelta(hours=1)))
    exporter = Exporter(runtime.settings, metadata=runtime.metadata, vectors=runtime.vectors, redis=MemoryRedis())
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert 'tracemind_processing_jobs{kind="preview",status="queued"} 1.0' in text
    assert 'tracemind_processing_jobs{kind="build",status="completed"} 0.0' in text
    age = exporter.registry.get_sample_value("tracemind_processing_oldest_queued_seconds", {"kind": "preview"})
    assert 120 <= age < 180
    assert "private-kb" not in text and "private-user" not in text

    class BrokenMetadata:
        @asynccontextmanager
        async def session(self):
            raise RuntimeError("private-sql-dsn")
            yield

    exporter.metadata = BrokenMetadata()
    await exporter.refresh()
    failed = generate_latest(exporter.registry).decode()
    assert 'tracemind_processing_jobs{kind="preview",status="queued"} NaN' in failed
    assert 'tracemind_processing_oldest_queued_seconds{kind="preview"} NaN' in failed
    assert 'tracemind_ingest_jobs{status="queued"} NaN' in failed
    assert "tracemind_ingest_oldest_queued_seconds NaN" in failed


async def test_worker_liveness_is_independent_of_old_counter_snapshot(runtime):
    redis = MemoryRedis()
    metrics = Metrics(True, "worker")
    metrics.observe("model_attempt", {"kind": "embedding"})
    payload = json.loads(metrics.snapshot())
    payload["published_at"] = time() - 3600
    redis.values[runtime.settings.metrics_redis_prefix + "worker"] = json.dumps(payload)
    redis.values[runtime.settings.metrics_redis_prefix + "worker_heartbeat"] = json.dumps({"published_at": time() - 60})
    exporter = Exporter(runtime.settings, metadata=runtime.metadata, vectors=runtime.vectors, redis=redis)
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert 'tracemind_component_up{component="worker"} 0.0' in text
    assert 'component="worker",kind="embedding"' in text


async def test_snapshots_reject_private_labels_and_unknown_enum_values():
    for labels in ('component="api",user_id="private"', 'component="api",kind="private"'):
        raw = json.dumps({"version": 1, "component": "api", "published_at": time(), "text": "tracemind_model_attempts_total{" + labels + "} 1\n"})
        assert parse_snapshot(raw, "api") == ([], 0)


@pytest.mark.parametrize("processing", [False, True])
async def test_worker_heartbeat_is_emitted_after_ready_when_metrics_disabled(runtime, monkeypatch, processing):
    from celery import signals
    from celery.utils.dispatch import Signal

    from retrieval_graph import metrics_worker

    ready, shutdown = Signal(), Signal()
    monkeypatch.setattr(signals, "worker_ready", ready)
    monkeypatch.setattr(signals, "worker_shutdown", shutdown)
    runtime.settings.metrics_enabled = False
    runtime.settings.redis_url = SecretStr("redis://localhost:6379/0")
    emitted = {}

    class Event:
        stopped = False

        def is_set(self):
            return self.stopped

        def wait(self, seconds):
            self.stopped = True

        def set(self):
            self.stopped = True

    class Client:
        def set(self, key, value, ex):
            emitted[key] = (json.loads(value), ex)

        def close(self):
            pass

    class Thread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(metrics_worker.threading, "Event", Event)
    monkeypatch.setattr(metrics_worker.threading, "Thread", Thread)
    monkeypatch.setattr(metrics_worker.Redis, "from_url", lambda *args, **kwargs: Client())
    assert not emitted
    if processing:
        import sys
        from types import SimpleNamespace

        from retrieval_graph import processing_worker

        monkeypatch.setattr(processing_worker.sys, "platform", "linux")
        monkeypatch.setattr(processing_worker, "Settings", lambda: runtime.settings)
        monkeypatch.setitem(sys.modules, "retrieval_graph.processing_celery", SimpleNamespace(app=SimpleNamespace(worker_main=lambda args: ready.send(sender=None))))
        processing_worker.main()
    else:
        metrics_worker.install_worker_metrics(runtime.settings)
        ready.send(sender=None)
    expected = "processing_worker_heartbeat" if processing else "worker_heartbeat"
    assert set(emitted) == {runtime.settings.metrics_redis_prefix + expected}
    body, ttl = emitted[runtime.settings.metrics_redis_prefix + expected]
    assert time() - body["published_at"] < 1
    assert ttl == 45


async def test_legacy_worker_cannot_satisfy_processing_health_or_v2_gauge(runtime):
    from retrieval_graph.processing_health import probe

    redis = MemoryRedis()
    prefix = runtime.settings.metrics_redis_prefix
    redis.values[prefix + "worker_heartbeat"] = json.dumps({"published_at": time()})
    exporter = Exporter(runtime.settings, metadata=runtime.metadata, vectors=runtime.vectors, redis=redis)
    assert await probe(runtime.settings, "worker", metadata=runtime.metadata, redis=redis) == "ROLE_STALE"
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert 'tracemind_component_up{component="worker"} 1.0' in text
    assert "tracemind_processing_worker_up 0.0" in text

    redis.values[prefix + "processing_worker_heartbeat"] = json.dumps({"published_at": time()})
    del redis.values[prefix + "worker_heartbeat"]
    assert await probe(runtime.settings, "worker", metadata=runtime.metadata, redis=redis) == "HEALTHY"
    await exporter.refresh()
    text = generate_latest(exporter.registry).decode()
    assert 'tracemind_component_up{component="worker"} 0.0' in text
    assert "tracemind_processing_worker_up 1.0" in text
    redis.fail = True
    await exporter.refresh()
    assert "tracemind_processing_worker_up 0.0" in generate_latest(exporter.registry).decode()


@pytest.mark.parametrize("outcome", ["answered", "needs_input", "awaiting_confirmation", "other", "failed"])
async def test_actual_support_outcomes_do_not_discard_api_snapshot(outcome):
    metrics = Metrics(True, "query-api")
    metrics.support_runs.labels("query-api", outcome).inc()
    metrics.observe("model_attempt", {"kind": "chat"})
    families, stamp = parse_snapshot(metrics.snapshot(), "query-api")
    assert stamp > 0
    assert any(sample.labels.get("outcome") == outcome for family in families for sample in family.samples)
    assert any(sample.name == "tracemind_model_attempts_total" for family in families for sample in family.samples)


@pytest.mark.parametrize("raw", [None, b"broken", b"[]", b"{}", b"x" * 1025, '{"published_at":true}', '{"published_at":NaN}', '{"published_at":Infinity}'])
async def test_health_rejects_invalid_heartbeat_values(raw):
    from retrieval_graph.processing_health import heartbeat_fresh

    assert not heartbeat_fresh(raw)


async def test_health_probe_times_out_without_exposing_dependency_errors(runtime):
    import asyncio

    from retrieval_graph.processing_health import probe

    class BlockedRedis(MemoryRedis):
        async def ping(self):
            await asyncio.Event().wait()

    started = time()
    result = await probe(runtime.settings, "dispatcher", metadata=runtime.metadata, redis=BlockedRedis())
    assert result == "HEALTH_UNAVAILABLE"
    assert time() - started < 6


def test_health_cli_returns_failure_with_redacted_configuration_error(monkeypatch, capsys):
    from retrieval_graph import processing_health

    def bad_settings():
        raise ValueError("private-password-and-dsn")

    monkeypatch.setattr(processing_health, "Settings", bad_settings)
    assert processing_health.main(["--role", "worker"]) == 1
    assert json.loads(capsys.readouterr().out) == {"role": "worker", "code": "CONFIG_INVALID"}


def test_health_cli_returns_success_for_a_healthy_probe(monkeypatch, capsys):
    from retrieval_graph import processing_health

    async def healthy(settings, role):
        return "HEALTHY"

    monkeypatch.setattr(processing_health, "Settings", lambda: object())
    monkeypatch.setattr(processing_health, "probe", healthy)
    assert processing_health.main(["--role", "dispatcher"]) == 0
    assert json.loads(capsys.readouterr().out) == {"role": "dispatcher", "code": "HEALTHY"}


async def test_role_health_checks_new_schema_and_fresh_heartbeat_without_models(runtime):
    from retrieval_graph.processing_health import probe

    redis = MemoryRedis()
    for role in ("dispatcher", "worker"):
        key = "dispatcher_heartbeat" if role == "dispatcher" else "processing_worker_heartbeat"
        redis.values[runtime.settings.metrics_redis_prefix + key] = json.dumps({"published_at": time()})
        assert await probe(runtime.settings, role, metadata=runtime.metadata, redis=redis) == "HEALTHY"
        redis.values[runtime.settings.metrics_redis_prefix + key] = json.dumps({"published_at": time() - 60})
        assert await probe(runtime.settings, role, metadata=runtime.metadata, redis=redis) == "ROLE_STALE"
    redis.fail = True
    assert await probe(runtime.settings, "worker", metadata=runtime.metadata, redis=redis) == "HEALTH_UNAVAILABLE"
    async with runtime.metadata.engine.begin() as connection:
        await connection.run_sync(ProcessingJobRow.__table__.drop)
    redis.fail = False
    redis.values[runtime.settings.metrics_redis_prefix + "processing_worker_heartbeat"] = json.dumps({"published_at": time()})
    assert await probe(runtime.settings, "worker", metadata=runtime.metadata, redis=redis) == "HEALTH_UNAVAILABLE"


async def test_dispatcher_successful_sweep_requires_redis_and_failed_send_stays_unhealthy(runtime):
    from retrieval_graph.processing_dispatcher import ProcessingDispatcher, sweep

    class Store:
        async def dispatch_candidates(self):
            return ["f" * 32]

        async def publish_failed(self, job):
            pass

    class FailedDispatcher(ProcessingDispatcher):
        def publish(self, job):
            raise RuntimeError("private-broker-dsn")

    redis = MemoryRedis()
    failed = FailedDispatcher(runtime.settings, Store())
    with pytest.raises(RuntimeError):
        await sweep(failed, redis, runtime.settings)
    assert not redis.values

    class EmptyStore(Store):
        async def dispatch_candidates(self):
            return []

    idle = ProcessingDispatcher(runtime.settings, EmptyStore())
    runtime.settings.metrics_enabled = False
    await sweep(idle, redis, runtime.settings)
    assert runtime.settings.metrics_redis_prefix + "dispatcher_heartbeat" in redis.values
    redis.values.clear()
    redis.fail = True
    with pytest.raises(RuntimeError):
        await sweep(idle, redis, runtime.settings)
    assert not redis.values
