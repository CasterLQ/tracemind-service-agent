"""Probe offline roles using read-only SQL, Redis and short-lived liveness."""

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from time import time
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select

from retrieval_graph.settings import Settings
from retrieval_graph.storage.graph_models import (
    GraphAssertionRow,
    GraphEntityRow,
    GraphExtractionRow,
    GraphQualityRow,
    GraphSnapshotRow,
)
from retrieval_graph.storage.processing_models import ArtifactRow, ProcessingJobRow
from retrieval_graph.storage.sql import MetadataStore

ROLES = ("dispatcher", "worker")
ROLE_HEARTBEATS = {"dispatcher": "dispatcher_heartbeat", "worker": "processing_worker_heartbeat"}
HEARTBEAT_SECONDS = 45


def heartbeat_fresh(raw: bytes | str | None) -> bool:
    """Reject missing, malformed, future and expired heartbeat timestamps."""
    try:
        if raw is None or len(raw) > 1024:
            return False
        stamp = json.loads(raw)["published_at"]
        return type(stamp) in {int, float} and 0 <= time() - stamp <= HEARTBEAT_SECONDS
    except (ValueError, TypeError, KeyError):
        return False


async def publish_heartbeat(redis: Any, settings: Settings, role: str) -> None:
    """Require Redis connectivity before recording a successful role sweep."""
    if role not in ROLES:
        raise ValueError("Unknown health role")
    async with asyncio.timeout(3):
        await redis.ping()
        await redis.set(
            settings.metrics_redis_prefix + ROLE_HEARTBEATS[role],
            json.dumps({"published_at": time()}),
            ex=HEARTBEAT_SECONDS,
        )


async def probe(
    settings: Settings, role: str, *, metadata: Any = None, redis: Any = None
) -> str:
    """Return a safe code without model initialization or diagnostic secrets."""
    if role not in ROLES:
        return "CONFIG_INVALID"
    own_metadata, own_redis = metadata is None, redis is None
    try:
        async with asyncio.timeout(5):
            metadata = metadata if metadata is not None else MetadataStore(
                settings.model_copy(update={"call_timeout_seconds": 2})
            )
            redis = redis if redis is not None else Redis.from_url(
                settings.require_redis(), socket_connect_timeout=1, socket_timeout=1
            )
            async with metadata.session() as session:
                # Selecting every column catches partial migrations even on empty tables.
                await session.execute(select(ProcessingJobRow).limit(0))
                await session.execute(select(ArtifactRow).limit(0))
                for row_type in (GraphSnapshotRow, GraphEntityRow, GraphAssertionRow, GraphQualityRow, GraphExtractionRow):
                    await session.execute(select(row_type).limit(0))
            await redis.ping()
            raw = await redis.get(settings.metrics_redis_prefix + ROLE_HEARTBEATS[role])
            return "HEALTHY" if heartbeat_fresh(raw) else "ROLE_STALE"
    except Exception:
        return "HEALTH_UNAVAILABLE"
    finally:
        for owned, resource, method in (
            (own_redis, redis, "aclose"),
            (own_metadata, metadata, "close"),
        ):
            if owned and resource is not None:
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await getattr(resource, method)()


def main(argv: list[str] | None = None) -> int:
    """Expose a bounded container healthcheck with a redacted exit result."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=ROLES, required=True)
    args = parser.parse_args(argv)
    try:
        code = asyncio.run(probe(Settings(), args.role))
    except Exception:
        code = "CONFIG_INVALID"
    sys.stdout.write(json.dumps({"role": args.role, "code": code}) + "\n")
    return 0 if code == "HEALTHY" else 1


if __name__ == "__main__":
    raise SystemExit(main())
