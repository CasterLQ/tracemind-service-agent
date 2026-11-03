"""Serve a bounded disposable workbench for explicit offline or live browser checks."""

import argparse
import asyncio
import importlib.util
import json
import socket
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

import uvicorn
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import SecretStr
from sqlalchemy import delete, func, select
from sqlalchemy.engine import make_url
from starlette.responses import JSONResponse

from retrieval_graph.api.app import create_app
from retrieval_graph.errors import AppError
from retrieval_graph.providers.base import Completion
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.services import RagRuntime
from retrieval_graph.settings import Settings
from retrieval_graph.storage.checkpoints import CheckpointAdapter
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
from scripts.verify_release import release_fingerprint


class BoundedProvider(CompatibleProvider):
    """Enforce a run-wide HTTP-attempt ceiling before contacting either supplier."""

    def __init__(self, settings: Settings) -> None:
        """Allow at most sixteen Chat and sixteen Embedding attempts in this run."""
        super().__init__(settings)
        self.attempts = {"chat": 0, "embedding": 0}

    async def _send(
        self, kind: str, url: str, key: str, payload: dict[str, Any]
    ) -> Any:
        if self.attempts[kind] >= 16:
            raise AppError("CHECK_LIMIT", "本次验收模型调用预算已用尽。", 429)
        self.attempts[kind] += 1
        return await super()._send(kind, url, key, payload)


async def run(folder: Path, *, live: bool, seconds: int) -> dict[str, Any]:
    """Isolate all data and clean only this run's user IDs and private collection."""
    root = Path.cwd().resolve()
    folder = folder.resolve()
    if not folder.is_relative_to(root / "private-evidence"):
        raise ValueError("Use a new folder under private-evidence")
    folder.mkdir(parents=True, exist_ok=False)
    identifier = uuid4().hex[:12]
    users = ["d3_" + identifier + suffix for suffix in ("_a", "_b")]
    tokens = {"a" * 32: users[0], "b" * 32: users[1]}
    env_hash = (
        sha256((root / ".env").read_bytes()).hexdigest()
        if (root / ".env").exists()
        else None
    )
    provider: Any
    vectors: Any
    if live:
        base = Settings()
        options = base.model_copy(
            update={
                "mysql_dsn": SecretStr(
                    make_url(base.require_storage())
                    .set(database="tracemind_rag_test")
                    .render_as_string(hide_password=False)
                ),
                "dev_auth_tokens": tokens,
                "milvus_collection": "tracemind_test_d3_" + identifier,
                "memory_enabled": True,
                "max_retries": 1,
                "agent_max_chat_calls": 8,
            }
        )
        provider, vectors = BoundedProvider(options), MilvusStore(options)
    else:
        # Offline browser fixture is source-checkout tooling, never a production Mock flag.
        spec = importlib.util.spec_from_file_location(
            "workbench_fixtures", root / "tests/unit_tests/conftest.py"
        )
        assert spec and spec.loader
        fixtures = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fixtures)

        class OfflineProvider(fixtures.FakeProvider):
            async def complete(self, messages, **kwargs):
                if "阶段 memory_extract" in messages[0]["content"]:
                    return Completion(
                        '{"memories":[{"type":"preference","key":"response_style","value":"简洁","confidence":0.95}]}',
                        10,
                        5,
                    )
                return await super().complete(messages, **kwargs)

        options = Settings(
            _env_file=None,
            mysql_dsn=SecretStr(f"sqlite+aiosqlite:///{folder / 'metadata.db'}"),
            embedding_model="synthetic",
            embedding_dimension=4,
            embedding_base_url="https://embedding.invalid/v1",
            embedding_api_key=SecretStr("synthetic"),
            chat_model="synthetic",
            chat_base_url="https://chat.invalid/v1",
            chat_api_key=SecretStr("synthetic"),
            dev_auth_tokens=tokens,
            memory_enabled=True,
        )
        provider, vectors = OfflineProvider(), fixtures.FakeVectors()
    metadata = MetadataStore(options)
    if not live:
        async with metadata.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
    runtime = RagRuntime(
        options,
        metadata,
        vectors,
        provider,
        **({} if live else {"checkpointer": InMemorySaver()}),
    )
    app = create_app(runtime=runtime)
    report: dict[str, Any] = {
        "status": "not_completed",
        "source_sha256_at_start": release_fingerprint(root)[0],
        "live": live,
        "synthetic_only": True,
        "maximum_seconds": seconds,
        "http_attempt_limit_per_kind": 16 if live else 0,
        "checks": {},
        "requests": {},
    }

    @app.middleware("http")
    async def observe(request, call_next):
        path = request.url.path
        if not live and path == "/api/chat" and (folder / "fail-next-chat").exists():
            (folder / "fail-next-chat").unlink()
            return JSONResponse(
                {
                    "error": {
                        "code": "MODEL_UNAVAILABLE",
                        "message": "合成503错误，请使用原请求重试。",
                    }
                },
                503,
            )
        response = await call_next(request)
        kind = (
            "citation"
            if "/citations/" in path
            else "turn"
            if "/turns/" in path
            else "memory"
            if path.startswith("/api/memories")
            else "other"
        )
        key = f"{request.method}:{kind}:{response.status_code}"
        report["requests"][key] = report["requests"].get(key, 0) + 1
        return response

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app, host="127.0.0.1", port=port, access_log=False, log_level="warning"
        )
    )
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(seconds):
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError("Server exited before startup")
                await asyncio.sleep(0.1)
            if app.state.runtime is None:
                raise AppError("STARTUP_FAILED", "本次测试服务配置未就绪。")
            (folder / "ready.json").write_text(
                json.dumps(
                    {
                        "url": f"http://127.0.0.1:{port}",
                        "pid_scope": "this command",
                        "live": live,
                        "tokens": ["a" * 32, "b" * 32],
                        "users": users,
                        "database": "tracemind_rag_test" if live else "sqlite",
                        "collection": options.milvus_collection if live else None,
                    }
                ),
                encoding="utf-8",
            )
            while not (folder / "stop").exists():
                await asyncio.sleep(0.2)
            report["status"] = "stopped"
    except BaseException as exc:
        report["failure_code"] = getattr(exc, "code", type(exc).__name__)
        raise
    finally:
        server.should_exit = True
        await serving
        report["model_http_attempts"] = (
            provider.attempts if live else {"chat": 0, "embedding": 0}
        )
        cleanup_metadata = MetadataStore(options)
        adapter = None
        cleanup_vectors = MilvusStore(options) if live else None
        try:
            async with cleanup_metadata.session() as session:
                keys = list(
                    (
                        await session.scalars(
                            select(TurnRow.checkpoint_key).where(
                                TurnRow.user_id.in_(users)
                            )
                        )
                    ).all()
                )
                report["completed_turns"] = await session.scalar(
                    select(func.count())
                    .select_from(TurnRow)
                    .where(TurnRow.user_id.in_(users), TurnRow.status == "completed")
                )
            if live:
                adapter = await CheckpointAdapter.open(options)
                await adapter.delete_owned(keys)
            async with cleanup_metadata.session() as session:
                for model in (
                    MemoryRow,
                    MemorySettingsRow,
                    MessageRow,
                    TurnRow,
                    ChunkRow,
                    DocumentRow,
                    ConversationRow,
                ):
                    await session.execute(delete(model).where(model.user_id.in_(users)))
                    assert (
                        await session.scalar(
                            select(func.count())
                            .select_from(model)
                            .where(model.user_id.in_(users))
                        )
                        == 0
                    )
            report["sql_checkpoint_cleanup"] = "completed"
            if cleanup_vectors is not None:
                if await cleanup_vectors._call(
                    "has_collection", collection_name=options.milvus_collection
                ):
                    info = await cleanup_vectors._call(
                        "describe_collection", collection_name=options.milvus_collection
                    )
                    assert (
                        info.get("description")
                        == f"tracemind:v1:{options.embedding_version}"
                    )
                    await cleanup_vectors._call(
                        "drop_collection", collection_name=options.milvus_collection
                    )
                report["collection_cleanup"] = "completed"
        finally:
            if adapter is not None:
                await adapter.close()
            if cleanup_vectors is not None:
                await cleanup_vectors.close()
            await cleanup_metadata.close()
            report["env_unchanged"] = env_hash == (
                sha256((root / ".env").read_bytes()).hexdigest()
                if (root / ".env").exists()
                else None
            )
            (folder / "receipt.json").write_text(
                json.dumps(report, ensure_ascii=True, indent=2), encoding="utf-8"
            )
    return report


def main() -> None:
    """Require explicit execution mode and a new private evidence folder."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--offline", action="store_true")
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=900)
    args = parser.parse_args()
    if not 60 <= args.seconds <= 1800:
        parser.error("--seconds must be between 60 and 1800")
    try:
        report = asyncio.run(run(args.folder, live=args.live, seconds=args.seconds))
        sys.stdout.write(json.dumps(report) + "\n")
    except Exception as exc:
        sys.stdout.write(
            json.dumps(
                {
                    "status": "not_completed",
                    "code": getattr(exc, "code", type(exc).__name__),
                }
            )
            + "\n"
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
