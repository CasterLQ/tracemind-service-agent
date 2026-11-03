"""Start the supported Linux worker with a fixed project-only queue."""

import sys

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings


def main() -> None:
    """Keep Celery's broker URL out of startup banners and error output."""
    if sys.platform == "win32":
        raise SystemExit("LINUX_WORKER_REQUIRED: run deploy/worker on the Linux VM.")
    from retrieval_graph.celery_app import app

    settings = Settings()
    from retrieval_graph.metrics_worker import install_worker_metrics

    install_worker_metrics(settings)
    try:
        settings.require_storage()
        settings.require_provider("embedding")
        app.worker_main(["--quiet", "worker", "--loglevel=WARNING", "--concurrency=1", "--pool=prefork",
                         "--queues="+settings.ingest_delivery_queue, "--without-gossip", "--without-mingle",
                         "--without-heartbeat", "--hostname=tracemind-ingest@%h"])
    except AppError as exc:
        raise SystemExit(exc.code) from None


if __name__ == "__main__":
    main()
