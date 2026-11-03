"""Bounded HTTP adapter for explicitly configured compatible endpoints."""

import asyncio
import math
import re
from time import perf_counter
from typing import Any

import httpx

from retrieval_graph.context.calls import attempt_reserver
from retrieval_graph.errors import AppError
from retrieval_graph.observability import span, traced
from retrieval_graph.providers.base import Completion
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.settings import Settings
from retrieval_graph.telemetry import event


class CompatibleProvider:
    """Keep Chat and Embedding endpoints/credentials completely independent."""

    def __init__(
        self, settings: Settings, client: httpx.AsyncClient | None = None
    ) -> None:
        """Accept a replaceable transport while owning the client lifecycle."""
        self.settings = settings
        self.client = client or httpx.AsyncClient(
            timeout=settings.call_timeout_seconds,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=8),
        )

    async def _send(
        self, kind: str, url: str, key: str, payload: dict[str, Any]
    ) -> httpx.Response:
        """Observe each actual HTTP attempt only when an evaluator opts in."""
        observations = current_observations.get()
        record: dict[str, Any] = {
            "kind": kind,
            "returned_model": None,
            "tokens_in": None,
            "tokens_out": None,
            "http_status": None,
        }
        if observations is not None:
            observations.append(record)
        with span("provider.attempt", attributes={"kind": kind, "model": self.settings.chat_model if kind == "chat" else self.settings.embedding_model}) as trace:
            response = await self.client.post(
                url, headers={"Authorization": f"Bearer {key}"}, json=payload
            )
            trace.set(status=response.status_code)
        if observations is not None:
            record["http_status"] = response.status_code
            try:
                data = response.json()
                if isinstance(data, dict):
                    model = data.get("model")
                    if isinstance(model, str) and re.fullmatch(
                        r"[\w./:\-]{1,200}", model
                    ):
                        record["returned_model"] = model
                    usage = data.get("usage")
                    if isinstance(usage, dict):
                        for source, target in (
                            ("prompt_tokens", "tokens_in"),
                            ("completion_tokens", "tokens_out"),
                        ):
                            value = usage.get(source)
                            if type(value) is int and value >= 0:
                                record[target] = value
                    if kind == "embedding" and response.is_success:
                        record["tokens_out"] = 0
            except ValueError:
                pass  # The existing protocol validator remains authoritative.
        return response

    async def _post(
        self,
        kind: str,
        path: str,
        body: dict[str, Any],
        attempts: list[int] | None = None,
    ) -> dict[str, Any]:
        base, model, key = self.settings.require_provider(kind)
        payload = {"model": model, **body}
        attempts = attempts if attempts is not None else [0]
        for attempt in range(self.settings.max_retries + 1):
            if attempts[0] >= self.settings.max_retries + 1:
                break
            attempts[0] += 1
            reserve = attempt_reserver.get()
            if reserve is not None:
                await reserve(kind)
            event("model_attempt", kind=kind, attempt=attempts[0])
            retryable = False
            try:
                async with asyncio.timeout(self.settings.call_timeout_seconds):
                    response = await self._send(kind, base + path, key, payload)
                    retryable = response.status_code in {429, 500, 502, 503, 504}
                    if response.is_success:
                        value = response.json()
                        if not isinstance(value, dict):
                            raise ValueError("Expected an object")
                        return value
                    if not retryable:
                        raise AppError(
                            "MODEL_REJECTED", "模型服务拒绝请求，请检查配置或服务权限。"
                        )
            except (httpx.TimeoutException, httpx.NetworkError, TimeoutError):
                retryable = True
            except (ValueError, httpx.HTTPError):
                raise AppError(
                    "MODEL_INVALID_RESPONSE", "模型服务返回无效响应。"
                ) from None
            if retryable and attempt < self.settings.max_retries:
                await asyncio.sleep(0.1 * (attempt + 1))
            else:
                break
        raise AppError("MODEL_UNAVAILABLE", "模型服务暂不可用或请求超时。")

    @traced("provider.call")
    async def _timed_post(
        self,
        kind: str,
        path: str,
        body: dict[str, Any],
        attempts: list[int] | None = None,
    ) -> dict[str, Any]:
        started, success = perf_counter(), False
        try:
            result = await self._post(kind, path, body, attempts)
            success = True
            return result
        finally:
            event(
                "model_call",
                kind=kind,
                http_success=success,
                latency_ms=round((perf_counter() - started) * 1000, 2),
            )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Validate count, indices, finiteness and the actual vector dimension."""
        if not texts or any(not text.strip() for text in texts):
            raise AppError("EMPTY_EMBEDDING_INPUT", "向量化输入不能为空。", 422)
        limit = self.settings.embedding_max_input_bytes
        if limit and any(len(text.encode("utf-8")) > limit for text in texts):
            raise AppError(
                "EMBEDDING_INPUT_TOO_LONG",
                "输入超过向量模型的保守字节上限，请缩短问题或分块。",
                422,
            )
        if self.settings.embedding_model == "embedding-3" and len(texts) > 64:
            raise AppError(
                "EMBEDDING_BATCH_TOO_LARGE", "embedding-3 单批最多 64 条。", 422
            )
        body: dict[str, Any] = {"input": texts}
        if self.settings.embedding_send_dimensions:
            body["dimensions"] = self.settings.embedding_dimension
        data = await self._timed_post("embedding", "/embeddings", body)
        try:
            entries = sorted(data["data"], key=lambda item: item["index"])
            if [item["index"] for item in entries] != list(range(len(texts))):
                raise ValueError("Wrong embedding count/indices")
            vectors = [[float(x) for x in item["embedding"]] for item in entries]
            if any(len(v) != self.settings.embedding_dimension for v in vectors):
                raise AppError(
                    "EMBEDDING_DIMENSION", "Embedding 输出维度与配置不一致。"
                )
            if any(not all(math.isfinite(x) for x in v) or not any(v) for v in vectors):
                raise ValueError("Invalid vector")
            usage = data.get("usage") or {}
            tokens = usage.get("prompt_tokens")
            event(
                "embedding_usage",
                items=len(texts),
                tokens_in=tokens if type(tokens) is int and tokens >= 0 else None,
            )
            return vectors
        except AppError:
            raise
        except (KeyError, TypeError, ValueError):
            raise AppError(
                "MODEL_INVALID_RESPONSE", "Embedding 服务返回无效向量。"
            ) from None

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        json_output: bool = False,
        max_output_tokens: int | None = None,
    ) -> Completion:
        """Do not force vendor-specific structured-output capabilities."""
        body: dict[str, Any] = {
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_output_tokens or 1500,
        }
        if self.settings.chat_thinking is not None:
            body["thinking"] = {"type": self.settings.chat_thinking}
        if json_output and self.settings.chat_json_mode:
            body["response_format"] = {"type": "json_object"}
        total_in: int | None = 0
        total_out: int | None = 0
        attempts = [0]
        for attempt in range(self.settings.max_retries + 1):
            data = await self._timed_post("chat", "/chat/completions", body, attempts)
            try:
                choice = data["choices"][0]
                finish = choice.get("finish_reason")
                message = choice["message"]
                text = message["content"]
                event(
                    "chat_response_metadata",
                    attempt=attempt + 1,
                    finish_reason=finish
                    if finish
                    in {"stop", "length", "tool_calls", "content_filter", None}
                    else "unknown",
                    content_type=type(text).__name__,
                    content_chars=len(text) if isinstance(text, str) else None,
                )
                if finish == "length":
                    raise AppError(
                        "MODEL_OUTPUT_TRUNCATED", "模型输出被截断，请缩短问题或资料。"
                    )
                if finish == "content_filter" or message.get("refusal"):
                    raise AppError("MODEL_REJECTED", "模型未提供可用回答。")
                usage = data.get("usage")
                usage = usage if isinstance(usage, dict) else {}
                incoming, outgoing = (
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                )
                total_in = (
                    total_in + incoming
                    if total_in is not None and type(incoming) is int and incoming >= 0
                    else None
                )
                total_out = (
                    total_out + outgoing
                    if total_out is not None and type(outgoing) is int and outgoing >= 0
                    else None
                )
                if (
                    text is None or isinstance(text, str) and not text.strip()
                ) and finish in {"stop", None}:
                    if attempts[0] < self.settings.max_retries + 1:
                        event("chat_empty_response_retry", attempt=attempt + 1)
                        await asyncio.sleep(0.1 * (attempt + 1))
                        continue
                    raise AppError(
                        "MODEL_EMPTY_RESPONSE", "模型返回空回答，有限重试后仍失败。"
                    )
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("Invalid content")
                return Completion(text, total_in, total_out)
            except (KeyError, IndexError, TypeError, ValueError):
                raise AppError(
                    "MODEL_INVALID_RESPONSE", "Chat 服务返回无效响应。"
                ) from None
        raise AppError("MODEL_EMPTY_RESPONSE", "模型未提供可用回答。")

    async def close(self) -> None:
        """Release the HTTP connection pool."""
        await self.client.aclose()
