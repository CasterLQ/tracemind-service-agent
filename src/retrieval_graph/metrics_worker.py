"""Keep worker heartbeats in the parent and counters in the single child."""

import json
import threading
from time import time
from typing import Any

from redis import Redis

from retrieval_graph.metrics import Metrics
from retrieval_graph.settings import Settings

_child_metrics: Metrics | None = None


def child_metrics(settings: Settings) -> Metrics:
    """Retain a child registry across event-loop-local ingestion runtimes."""
    global _child_metrics
    if _child_metrics is None:
        _child_metrics = Metrics(settings.metrics_enabled, "worker")
    return _child_metrics


def install_worker_metrics(settings: Settings, *, processing: bool = False) -> None:
    """Start role liveness after pool readiness, even with metrics disabled."""
    from celery.signals import worker_ready, worker_shutdown  # type: ignore[import-untyped]

    stop = threading.Event()
    heartbeat = "processing_worker_heartbeat" if processing else "worker_heartbeat"

    def beat() -> None:
        client = Redis.from_url(
            settings.require_redis(), socket_connect_timeout=1, socket_timeout=1
        )
        try:
            while not stop.is_set():
                try:
                    client.set(
                        settings.metrics_redis_prefix + heartbeat,
                        json.dumps({"published_at": time()}),
                        ex=45,
                    )
                except Exception:
                    pass  # Metrics must never disrupt the queue consumer.
                stop.wait(10)
        finally:
            client.close()

    def ready(**kwargs: Any) -> None:
        threading.Thread(
            target=beat, name="tracemind-metrics-heartbeat", daemon=True
        ).start()

    def shutdown(**kwargs: Any) -> None:
        stop.set()

    worker_ready.connect(ready, weak=False)
    worker_shutdown.connect(shutdown, weak=False)
