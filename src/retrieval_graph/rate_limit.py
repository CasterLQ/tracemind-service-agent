"""Apply optional atomic Redis quotas before any paid request execution."""

import asyncio
from hashlib import sha256
from math import ceil
from typing import Any, Literal

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from retrieval_graph.errors import AppError
from retrieval_graph.settings import Settings
from retrieval_graph.telemetry import event

LUA = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
local ttl = redis.call('PTTL', KEYS[1])
if ttl < 0 and count > 0 then
  redis.call('PEXPIRE', KEYS[1], ARGV[2])
  ttl = tonumber(ARGV[2])
end
if count >= tonumber(ARGV[1]) then return {0, math.max(ttl, 1)} end
local next = redis.call('INCR', KEYS[1])
if next == 1 then redis.call('PEXPIRE', KEYS[1], ARGV[2]) end
return {1, redis.call('PTTL', KEYS[1])}
"""


class RateLimitError(AppError):
    """Carry only a safe retry delay, never Redis connection details."""

    def __init__(self, retry_after: int) -> None:
        """Reject the request before SQL turn allocation or a model call."""
        super().__init__(
            "API_RATE_LIMIT", "请求过于频繁，请等待后使用原请求重试。", 429
        )
        self.retry_after = retry_after


class RateLimiter:
    """Share counters across processes, with an explicit fail-closed outage policy."""

    def __init__(self, settings: Settings, client: Any = None) -> None:
        """Create no Redis connection unless the feature is explicitly enabled."""
        self.settings = settings
        self.client = client
        if settings.rate_limit_enabled and client is None:
            self.client = Redis.from_url(
                settings.require_redis(),
                socket_connect_timeout=settings.redis_timeout_seconds,
                socket_timeout=settings.redis_timeout_seconds,
                max_connections=16,
                retry=Retry(NoBackoff(), 0),
                decode_responses=True,
                protocol=2,
            )

    def key(self, user: str, scope: Literal["chat", "upload"]) -> str:
        """Keep identities and credentials out of the key namespace."""
        return f"{self.settings.redis_namespace}:{scope}:{sha256(user.encode()).hexdigest()}"

    async def check(self, user: str, scope: Literal["chat", "upload"]) -> None:
        """Admit one HTTP attempt atomically, without extending an existing window."""
        if not self.settings.rate_limit_enabled:
            return
        try:
            async with asyncio.timeout(self.settings.redis_timeout_seconds):
                result = await self.client.eval(
                    LUA,
                    1,
                    self.key(user, scope),
                    getattr(self.settings, "rate_limit_" + scope),
                    self.settings.rate_limit_window_seconds * 1000,
                )
            allowed, ttl = int(result[0]), int(result[1])
            if allowed not in {0, 1} or ttl < 0:
                raise ValueError("Invalid quota response")
        except Exception:
            event("rate_limit_checked", scope=scope, outcome="unavailable")
            raise AppError(
                "RATE_LIMIT_UNAVAILABLE", "限流服务暂不可用，请稍后重试。"
            ) from None
        event(
            "rate_limit_checked",
            scope=scope,
            outcome="allowed" if allowed else "denied",
        )
        if not allowed:
            raise RateLimitError(max(1, ceil(ttl / 1000)))

    async def health(self) -> str:
        """Probe only PING; never inspect keys or write during health checks."""
        if not self.settings.rate_limit_enabled:
            return "disabled"
        try:
            async with asyncio.timeout(self.settings.redis_timeout_seconds):
                await self.client.ping()
            return "ok"
        except Exception:
            raise AppError("RATE_LIMIT_UNAVAILABLE", "限流服务不可用。") from None

    async def close(self) -> None:
        """Release the optional client and its pool."""
        if self.client is not None:
            await self.client.aclose()
