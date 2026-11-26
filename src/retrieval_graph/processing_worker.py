"""Start the Linux v2 worker on its dedicated protocol queue."""

import sys

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings


def main():
    """Use the established prefork worker and bounded resource ownership."""
    if sys.platform == "win32":
        raise SystemExit("LINUX_WORKER_REQUIRED: run the v2 worker on the Linux VM.")
    from retrieval_graph.metrics_worker import install_worker_metrics
    from retrieval_graph.processing_celery import app

    settings = Settings()
    install_worker_metrics(settings, processing=True)
    try:
        settings.require_storage()
        app.worker_main(["--quiet", "worker", "--loglevel=WARNING", "--concurrency=1", "--pool=prefork", "--queues=" + settings.processing_queue + "," + settings.processing_queue + ".graph-v1", "--without-gossip", "--without-mingle", "--without-heartbeat", "--hostname=tracemind-processing@%h"])
    except AppError as exc:
        raise SystemExit(exc.code) from None


if __name__ == "__main__":
    main()
