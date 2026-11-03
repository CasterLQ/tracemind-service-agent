"""Run either explicit offline fixtures or reviewed, bounded live evaluations."""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any, cast
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url

from eval.fixtures import FixtureProvider, FixtureVectors
from eval.runner import MODES, BoundedProvider, RunBudget, execute
from eval.validate import load_dataset
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.search.models import SearchMode
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.milvus import MilvusStore
from retrieval_graph.storage.models import (
    Base,
    ChunkRow,
    ConversationRow,
    DocumentRow,
    MemoryRow,
    MemorySettingsRow,
    MessageRow,
    TurnRow,
)
from retrieval_graph.storage.sql import MetadataStore


def run_id() -> str:
    """Create a new run directory; prior failed runs are never overwritten."""
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid4().hex[:12]


async def dry_run(
    output: Path, *, max_chat_calls: int = 240, protocol: str = "retrieval_comparison"
) -> Path:
    """Validate three questions and all three modes using only local substitutes."""
    bundle = load_dataset(Path("eval/dataset.jsonl"))
    identifier = run_id()
    output.mkdir(parents=True, exist_ok=True)
    database = output / (identifier + ".sqlite")
    options: dict[str, Any] = {
        "_env_file": None,
        "mysql_dsn": SecretStr("sqlite+aiosqlite:///" + str(database.resolve())),
        "embedding_model": "fixture-embedding",
        "embedding_dimension": 4,
        "embedding_max_input_bytes": 3000,
        "chat_model": "fixture-chat",
        "memory_enabled": False,
    }
    settings = Settings(**options)
    metadata = MetadataStore(settings)
    async with metadata.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    budget = RunBudget(max_chat_calls, monotonic() + 60)
    runtime = RagRuntime(
        settings,
        metadata,
        FixtureVectors(),
        BoundedProvider(FixtureProvider(), budget),
        checkpointer=InMemorySaver(),
    )
    try:
        if protocol == "agent_regression":
            await runtime.open()
        return await execute(
            runtime,
            "eval_fixture",
            bundle,
            output / identifier,
            cases=[
                next(c for c in bundle.cases if c.id == i)
                for i in ("S01", "M01", "N01")
            ],
            modes=list(MODES),
            budget=budget,
            evidence_kind="fixture_validation",
            protocol=protocol,
        )
    finally:
        await runtime.close()
        database.unlink(missing_ok=True)


async def live_run(
    dataset: Path,
    output: Path,
    *,
    modes: list[SearchMode],
    max_chat_calls: int = 240,
    max_seconds: int = 3600,
    protocol: str = "retrieval_comparison",
    max_questions: int = 50,
) -> Path:
    """Require human gold before connecting to real services, then clean only this run."""
    if (
        not 1 <= max_questions <= 50
        or not 0 <= max_chat_calls <= 240
        or not 1 <= max_seconds <= 3600
    ):
        raise ValueError("EVAL_LIMIT_INVALID")
    base = Settings()
    settings = base.model_copy(
        update={
            "mysql_dsn": SecretStr(
                make_url(base.require_storage())
                .set(database="tracemind_rag_test")
                .render_as_string(hide_password=False)
            ),
            "milvus_collection": "tracemind_eval_" + uuid4().hex,
            "memory_enabled": False,
            "retrieval_top_k": 5,
        }
    )
    bundle = load_dataset(dataset, require_human=True, settings=settings)
    if len(set(modes)) != len(modes) or not modes or any(m not in MODES for m in modes):
        raise ValueError("EVAL_MODES_INVALID")
    identifier = run_id()
    user = "eval_" + uuid4().hex
    metadata = MetadataStore(settings)
    vectors = MilvusStore(settings)
    budget = RunBudget(max_chat_calls, monotonic() + max_seconds)
    runtime = RagRuntime(
        settings,
        metadata,
        vectors,
        BoundedProvider(CompatibleProvider(settings), budget),
    )
    folder = output / identifier
    try:
        await (
            metadata.health()
        )  # Explicit bootstrap remains a prerequisite, never migrate implicitly.
        await vectors.ensure()
        if protocol == "agent_regression":
            await runtime.open()
        cases = (
            [next(c for c in bundle.cases if c.id == i) for i in ("S01", "M01", "N01")]
            if protocol == "agent_regression" and max_questions == 3
            else bundle.cases[:max_questions]
        )
        await execute(
            runtime,
            user,
            bundle,
            folder,
            cases=cases,
            modes=modes,
            budget=budget,
            evidence_kind="live",
            protocol=protocol,
        )
    finally:
        cleanup: dict[str, Any] = {
            "status": "pending",
            "collection": settings.milvus_collection,
            "user_id": user,
        }
        try:
            if runtime.checkpoints is not None:
                async with metadata.session() as session:
                    keys = list(
                        (
                            await session.scalars(
                                select(TurnRow.checkpoint_key).where(
                                    TurnRow.user_id == user
                                )
                            )
                        ).all()
                    )
                await runtime.checkpoints.delete_owned(keys)
            if await vectors._call(
                "has_collection", collection_name=settings.milvus_collection
            ):
                info = await vectors._call(
                    "describe_collection", collection_name=settings.milvus_collection
                )
                if (
                    info.get("description")
                    != f"tracemind:v1:{settings.embedding_version}"
                ):
                    raise ValueError("EVAL_COLLECTION_SCOPE")
                await vectors._call(
                    "drop_collection", collection_name=settings.milvus_collection
                )
            async with metadata.session() as session:
                for model in (
                    MemoryRow,
                    MemorySettingsRow,
                    MessageRow,
                    TurnRow,
                    ChunkRow,
                    DocumentRow,
                    ConversationRow,
                ):
                    await session.execute(delete(model).where(model.user_id == user))
            cleanup["status"] = "completed"
        except Exception:
            cleanup["status"] = "failed"
        finally:
            await runtime.close()
            if folder.exists():
                (folder / "cleanup.json").write_text(
                    json.dumps(cleanup, indent=2), encoding="utf-8"
                )
    return folder


def main() -> None:
    """Require an explicit execution choice; never start live calls by default."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--live", action="store_true")
    group.add_argument("--dry-run", action="store_true")
    parser.add_argument("--dataset", type=Path, default=Path("eval/dataset.jsonl"))
    parser.add_argument("--output", type=Path, default=Path("data/eval-results"))
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    parser.add_argument("--max-chat-calls", type=int, default=240)
    parser.add_argument("--max-seconds", type=int, default=3600)
    parser.add_argument("--max-questions", type=int, default=50)
    parser.add_argument(
        "--protocol",
        choices=["retrieval_comparison", "agent_regression"],
        default="retrieval_comparison",
    )
    args = parser.parse_args()
    try:
        if args.dry_run:
            folder = asyncio.run(
                dry_run(
                    args.output,
                    max_chat_calls=args.max_chat_calls,
                    protocol=args.protocol,
                )
            )
        else:
            folder = asyncio.run(
                live_run(
                    args.dataset,
                    args.output,
                    modes=cast(list[SearchMode], args.modes),
                    max_chat_calls=args.max_chat_calls,
                    max_seconds=args.max_seconds,
                    max_questions=args.max_questions,
                    protocol=args.protocol,
                )
            )
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        print(  # noqa: T201
            json.dumps(
                {
                    "status": manifest["status"],
                    "protocol": manifest["protocol"],
                    "formal": manifest["formal"],
                    "run_dir": str(folder),
                    "logical_chat_calls": manifest["logical_chat_calls"],
                }
            )
        )  # noqa: T201
        if manifest["status"] != "completed":
            raise SystemExit(2)
    except (ValueError, OSError):
        parser.exit(
            1,
            "Evaluation preflight failed; check annotations, parameters and local configuration.\n",
        )


if __name__ == "__main__":
    main()
