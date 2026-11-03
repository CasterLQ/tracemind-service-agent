"""Safe service diagnostics; synthetic writes require an explicit CLI flag."""

import argparse
import asyncio
import importlib.metadata
import json
import os
import sys
from typing import Any
from uuid import uuid4

import httpx
from langchain_core.documents import Document

from retrieval_graph.errors import AppError
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.sql import MetadataStore


async def milvus_smoke(base: Settings) -> dict[str, Any]:
    """Create and clean up only one randomly named diagnostic collection."""
    name = "tracemind_test_smoke_" + uuid4().hex[:12]
    overrides: dict[str, Any] = {"_env_file": None}
    settings = Settings(
        **overrides,
        milvus_uri=base.milvus_uri,
        milvus_token=base.milvus_token,
        milvus_collection=name,
        embedding_dimension=4,
        embedding_model="synthetic-diagnostic",
        embedding_base_url="https://diagnostic.invalid/v1",
        call_timeout_seconds=base.call_timeout_seconds,
    )
    store = MilvusStore(settings)
    generation = uuid4().hex
    doc_id = uuid4().hex
    alice = Document(
        page_content="Synthetic source",
        metadata={
            "chunk_id": uuid4().hex,
            "document_id": doc_id,
            "generation": generation,
            "user_id": "smoke-alice",
        },
    )
    bob = Document(
        page_content="Synthetic other user",
        metadata={
            "chunk_id": uuid4().hex,
            "document_id": uuid4().hex,
            "generation": uuid4().hex,
            "user_id": "smoke-bob",
        },
    )
    try:
        await store.ensure()
        await store.upsert([alice, bob], [[1.0, 0.0, 0.0, 0.0], [1.0, 0.0, 0.0, 0.0]])
        hits = await store.search("smoke-alice", [1.0, 0.0, 0.0, 0.0], [generation], 5)
        assert [hit[0] for hit in hits] == [alice.metadata["chunk_id"]]
        await store.delete("smoke-alice", doc_id, generation)
        assert (
            await store.search("smoke-alice", [1.0, 0.0, 0.0, 0.0], [generation], 5)
            == []
        )
        return {"synthetic_upsert_search_user_filter_delete": "passed"}
    finally:
        # The name is generated here and never taken from a user's collection setting.
        try:
            if await store._call("has_collection", collection_name=name):
                info = await store._call("describe_collection", collection_name=name)
                if (
                    info.get("description")
                    == f"tracemind:v1:{settings.embedding_version}"
                ):
                    await store._call("drop_collection", collection_name=name)
        finally:
            await store.close()


async def run(args: argparse.Namespace) -> dict[str, Any]:
    """Report statuses and versions, never connection strings or raw exceptions."""
    settings = Settings()
    report: dict[str, Any] = {"pymilvus": importlib.metadata.version("pymilvus")}
    metadata = None
    provider = CompatibleProvider(settings)
    vectors = MilvusStore(settings)
    try:
        try:
            metadata = MetadataStore(settings)
            await metadata.health()
            report["mysql"] = "connected_and_migrated"
        except AppError as exc:
            report["mysql"] = exc.code
        try:
            report["milvus_server"] = await vectors.health()
            if args.milvus_smoke:
                report["milvus_smoke"] = await milvus_smoke(settings)
        except AppError as exc:
            report["milvus"] = exc.code
        except AssertionError:
            report["milvus_smoke"] = "assertion_failed"
        if args.models:
            for kind in ("embedding", "chat"):
                try:
                    if kind == "embedding":
                        result = await provider.embed(
                            ["TraceMind synthetic connectivity check"]
                        )
                        report[kind] = {"status": "passed", "dimension": len(result[0])}
                    else:
                        await provider.complete(
                            [{"role": "user", "content": "Reply with OK."}]
                        )
                        report[kind] = "passed"
                except AppError as exc:
                    report[kind] = exc.code
        if args.checkpoint:
            async with httpx.AsyncClient(timeout=10) as client:
                try:
                    response = await client.get(
                        "https://pypi.org/pypi/langgraph-checkpoint-mysql/json"
                    )
                    response.raise_for_status()
                    info = response.json()["info"]
                    report["mysql_checkpoint_candidate"] = {
                        "version": info["version"],
                        "requires_dist": info.get("requires_dist"),
                        "installed_checkpoint": importlib.metadata.version(
                            "langgraph-checkpoint"
                        ),
                        "status": "metadata_only_not_installed_or_runtime_validated",
                    }
                except (httpx.HTTPError, ValueError, KeyError):
                    report["mysql_checkpoint_candidate"] = "metadata_unavailable"
        return report
    finally:
        await vectors.close()
        await provider.close()
        if metadata:
            await metadata.close()


def main() -> None:
    """Print a redacted diagnostic report and avoid raw exception tracebacks."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--milvus-smoke",
        action="store_true",
        help="Write synthetic vectors to a private temporary collection",
    )
    parser.add_argument(
        "--models",
        action="store_true",
        help="Make small synthetic calls to configured model services",
    )
    parser.add_argument(
        "--checkpoint",
        action="store_true",
        help="Read candidate package metadata from PyPI; do not install it",
    )
    args = parser.parse_args()
    os.environ.setdefault("LANGSMITH_TRACING", "false")
    try:
        report = asyncio.run(run(args))
    except Exception:
        report = {
            "status": "diagnostic_failed",
            "details": "Configuration or service error; credentials hidden",
        }
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
