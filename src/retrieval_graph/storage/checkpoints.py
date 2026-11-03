"""Fence community checkpoint operations with authoritative turn ownership."""

import asyncio
from contextlib import suppress
from typing import Any, AsyncIterator, Awaitable, Callable, Sequence, TypeVar, cast

import asyncmy
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.mysql.asyncmy import AsyncMySaver
from sqlalchemy.engine import make_url

from retrieval_graph.errors import AppError
from retrieval_graph.graph_context import current_execution
from retrieval_graph.settings import Settings
from retrieval_graph.telemetry import event

T = TypeVar("T")

CHECKPOINT_TABLES = {
    "checkpoint_migrations",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
}


def connection_options(settings: Settings) -> dict[str, Any]:
    """Use SQLAlchemy's decoded URL; the candidate's URL parser leaves escapes intact."""
    url = make_url(settings.require_storage())
    if url.drivername != "mysql+asyncmy":
        raise AppError("CHECKPOINT_CONFIG", "持久 checkpoint 需要 MySQL asyncmy 配置。")
    return {
        "host": url.host or "localhost",
        "port": url.port or 3306,
        "user": url.username,
        "password": url.password or "",
        "db": url.database,
        "autocommit": True,
        "charset": "utf8mb4",
        "connect_timeout": max(1, int(settings.call_timeout_seconds)),
        "minsize": 1,
        "maxsize": 4,
    }


class CheckpointAdapter(BaseCheckpointSaver[Any]):
    """Wrap a real saver without serializing runtime objects or bypassing fences."""

    def __init__(self, saver: BaseCheckpointSaver[Any], timeout: float = 30) -> None:
        """Accept an explicitly injected saver for offline tests."""
        super().__init__(serde=saver.serde)
        self.saver, self.timeout = saver, timeout
        self.pool: Any = None

    @classmethod
    async def open(
        cls, settings: Settings, *, setup: bool = False
    ) -> "CheckpointAdapter":
        """Connect lazily; production startup does not silently create schema."""
        pool = None
        try:
            async with asyncio.timeout(settings.call_timeout_seconds):
                pool = await asyncmy.create_pool(**connection_options(settings))
                # The community pool protocol annotation declares acquire() as
                # a connection, while asyncmy returns an async context manager.
                saver = AsyncMySaver(cast(Any, pool))
                adapter = cls(saver, settings.call_timeout_seconds)
                adapter.pool = pool
                if setup:
                    await saver.setup()
                else:
                    async with pool.acquire() as conn, conn.cursor() as cursor:
                        await cursor.execute(
                            "SELECT v FROM checkpoint_migrations ORDER BY v DESC LIMIT 1"
                        )
                        if await cursor.fetchone() is None:
                            raise ValueError("Checkpoint schema missing")
                return adapter
        except BaseException as exc:
            if pool is not None:
                pool.close()
                await pool.wait_closed()
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            raise AppError(
                "CHECKPOINT_UNAVAILABLE",
                "checkpoint 不可用，请先运行项目 bootstrap 并检查数据库。",
            ) from None

    async def close(self) -> None:
        """Close only this adapter's connection pool."""
        if self.pool is not None:
            self.pool.close()
            await self.pool.wait_closed()
            self.pool = None

    async def health(self) -> None:
        """Check all registered checkpoint tables without reading user snapshots."""
        if self.pool is not None:
            try:
                async with (
                    asyncio.timeout(self.timeout),
                    self.pool.acquire() as conn,
                    conn.cursor() as cursor,
                ):
                    for name in sorted(CHECKPOINT_TABLES):
                        await cursor.execute("SELECT 1 FROM " + name + " LIMIT 1")
            except Exception:
                raise AppError(
                    "CHECKPOINT_UNAVAILABLE", "checkpoint 存储不可用。"
                ) from None

    async def _fence(self, config: RunnableConfig) -> None:
        ctx = current_execution.get()
        if (
            ctx is None
            or ctx.turn is None
            or config.get("configurable", {}).get("thread_id")
            != ctx.turn.checkpoint_key
        ):
            raise AppError(
                "CHECKPOINT_SCOPE", "checkpoint 请求缺少可信轮次上下文。", 409
            )
        await ctx.runtime.conversations.check(ctx.turn)

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        """Load only this active owner's checkpoint."""
        await self._fence(config)
        result = await self._call(lambda: self.saver.aget_tuple(config))
        await self._fence(config)
        return result

    async def _call(self, operation: Callable[[], Awaitable[T]]) -> T:
        """Map backend errors and local timeouts without losing resume eligibility."""
        try:
            async with asyncio.timeout(self.timeout):
                return await operation()
        except AppError:
            raise
        except Exception:
            raise AppError(
                "CHECKPOINT_UNAVAILABLE",
                "checkpoint 存储操作失败，可在时限内重试恢复。",
            ) from None

    async def _write(
        self, config: RunnableConfig, operation: Callable[[], Awaitable[T]]
    ) -> T:
        await self._fence(config)
        try:
            result = await self._call(operation)
            await self._fence(config)
            return result
        except BaseException:
            ctx = current_execution.get()
            if ctx is not None and ctx.turn is not None:
                with suppress(Exception):
                    await asyncio.shield(
                        ctx.runtime.conversations.flag_late_checkpoint(ctx.turn)
                    )
                event("checkpoint_cleanup_pending", turn_id=ctx.turn.turn_id)
            raise

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        """Disallow global enumeration and fence each returned snapshot."""
        if config is None:
            raise AppError("CHECKPOINT_SCOPE", "禁止全局枚举 checkpoint。", 409)
        await self._fence(config)
        try:
            async with asyncio.timeout(self.timeout):
                async for item in self.saver.alist(
                    config, filter=filter, before=before, limit=limit
                ):
                    await self._fence(config)
                    yield item
        except AppError:
            raise
        except Exception:
            raise AppError(
                "CHECKPOINT_UNAVAILABLE", "checkpoint 列表读取失败。"
            ) from None

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        """Fence both sides of a checkpoint write."""
        return await self._write(
            config, lambda: self.saver.aput(config, checkpoint, metadata, new_versions)
        )

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        """Retain pending task writes only for the active turn owner."""
        await self._write(
            config, lambda: self.saver.aput_writes(config, writes, task_id, task_path)
        )

    def get_next_version(self, current: Any, channel: Any) -> Any:
        """Preserve the underlying saver's version representation."""
        return self.saver.get_next_version(current, channel)

    async def delete_owned(self, keys: list[str]) -> None:
        """Accept only internal keys previously read from an owned SQL thread."""
        for key in keys:
            if not key.startswith("tracemind_") or len(key) != 74:
                raise AppError("CHECKPOINT_SCOPE", "checkpoint 清理范围无效。", 409)
            await self._call(lambda: self.saver.adelete_thread(key))
