"""Dedicated HTTP Cross-Encoder reranker independent of Chat call budgets."""

import asyncio
import math
import re
from time import monotonic, perf_counter
from typing import Any

import httpx
from langchain_core.documents import Document

from retrieval_graph.context.calls import action_deadline
from retrieval_graph.errors import AppError
from retrieval_graph.observability import span
from retrieval_graph.providers.observations import current_observations
from retrieval_graph.search.rerank import RerankResult
from retrieval_graph.settings import Settings
from retrieval_graph.telemetry import event

DASHSCOPE_RERANK_SUFFIX = "/services/rerank/text-rerank/text-rerank"


def _extract_items(data: Any) -> list[tuple[int, float]]:
    """Parse DashScope and standard /rerank responses while rejecting malformed outputs."""
    if not isinstance(data, dict):
        raise ValueError("Rerank response must be a JSON object")
    raw = data.get("results")
    if raw is None and isinstance(data.get("output"), dict):
        raw = data["output"].get("results")
    if raw is None:
        raw = data.get("data")
    if not isinstance(raw, list) or not raw:
        raise ValueError("Rerank response missing non-empty results")
    parsed: list[tuple[int, float]] = []
    seen: set[int] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Rerank item must be an object")
        index = item.get("index")
        if type(index) is not int or index < 0 or index in seen:
            raise ValueError("Invalid or duplicate rerank index")
        score = item.get("relevance_score", item.get("score"))
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(float(score))
        ):
            raise ValueError("Invalid rerank relevance score")
        seen.add(index)
        parsed.append((index, float(score)))
    return parsed


def _record_usage(record: dict[str, Any], data: Any) -> None:
    """Extract optional returned model and token usage without raising."""
    if not isinstance(data, dict):
        return
    model = data.get("model")
    if isinstance(model, str) and re.fullmatch(r"[\w./:\-]{1,200}", model):
        record["returned_model"] = model
    usage = data.get("usage")
    if not isinstance(usage, dict) and isinstance(data.get("meta"), dict):
        billed = data["meta"].get("billed_units")
        if isinstance(billed, dict):
            usage = billed
    if isinstance(usage, dict):
        for source in ("total_tokens", "prompt_tokens", "input_tokens", "search_units"):
            value = usage.get(source)
            if type(value) is int and value >= 0:
                record["tokens_in"] = value
                break
        record["tokens_out"] = 0


class CrossEncoderReranker:
    """Score (query, chunk) pairs via DashScope or standard HTTP /rerank endpoints."""

    def __init__(
        self, settings: Settings, client: httpx.AsyncClient | None = None
    ) -> None:
        """Bind settings and optionally inject a shared or test HTTP client."""
        self.settings = settings
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=settings.rerank_timeout_seconds,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=8),
        )

    def _use_dashscope(self, base: str) -> bool:
        """Choose DashScope native format explicitly or by inspecting endpoint URL."""
        configured = self.settings.rerank_api_format
        if configured == "dashscope":
            return True
        if configured == "standard":
            return False
        cleaned = base.rstrip("/").lower()
        if cleaned.endswith(("/rerank", "/reranks")):
            return False
        if "text-rerank" in cleaned or "dashscope" in cleaned or "aliyuncs.com" in cleaned or "qianwenaiapi.com" in cleaned:
            return True
        return False

    def _endpoint(self, base: str, *, dashscope: bool) -> str:
        """Accept either a provider base URL or a full rerank endpoint path."""
        cleaned = base.rstrip("/")
        if dashscope:
            if cleaned.endswith("/text-rerank"):
                return cleaned
            return f"{cleaned}{DASHSCOPE_RERANK_SUFFIX}"
        if cleaned.endswith(("/rerank", "/reranks")):
            return cleaned
        return f"{cleaned}/rerank"

    def _build_payload(
        self, model: str, query: str, texts: list[str], *, dashscope: bool
    ) -> dict[str, Any]:
        """Construct either DashScope native or standard flat /rerank request body."""
        if dashscope:
            parameters: dict[str, Any] = {
                "top_n": len(texts),
                "return_documents": False,
            }
            if self.settings.rerank_instruct.strip():
                parameters["instruct"] = self.settings.rerank_instruct.strip()
            return {
                "model": model,
                "input": {
                    "query": query,
                    "documents": texts,
                },
                "parameters": parameters,
            }
        payload: dict[str, Any] = {
            "model": model,
            "query": query,
            "documents": texts,
            "top_n": len(texts),
        }
        if self.settings.rerank_instruct.strip():
            payload["instruct"] = self.settings.rerank_instruct.strip()
        return payload

    async def rerank(self, query: str, documents: list[Document]) -> RerankResult:
        """Reorder and optionally threshold-filter candidates without touching Chat quota."""
        if not self.settings.rerank_enabled:
            return RerankResult(documents, "RERANK_DISABLED", provider="cross_encoder")
        if not documents:
            return RerankResult(
                documents, "RERANK_NO_CANDIDATES", provider="cross_encoder"
            )
        started = perf_counter()
        reason: str | None = None
        result = documents
        scores: dict[str, float] | None = None
        filtered_out = 0
        try:
            base, model, key = self.settings.require_provider("rerank")
            timeout = self.settings.rerank_timeout_seconds
            deadline = action_deadline.get()
            if deadline is not None:
                margin = min(0.05, self.settings.tool_timeout_seconds / 4)
                timeout = min(timeout, deadline - monotonic() - margin)
            if timeout <= 0:
                raise TimeoutError
            dashscope = self._use_dashscope(base)
            limit = self.settings.rerank_max_doc_chars
            texts = [d.page_content[:limit] for d in documents]
            payload = self._build_payload(model, query, texts, dashscope=dashscope)
            observations = current_observations.get()
            record: dict[str, Any] = {
                "kind": "rerank",
                "returned_model": model,
                "tokens_in": None,
                "tokens_out": None,
                "http_status": None,
            }
            if observations is not None:
                observations.append(record)
            async with asyncio.timeout(timeout):
                with span(
                    "retrieval.rerank",
                    attributes={
                        "provider": "cross_encoder",
                        "api_format": "dashscope" if dashscope else "standard",
                        "model": model,
                    },
                ) as trace:
                    response = await self.client.post(
                        self._endpoint(base, dashscope=dashscope),
                        headers={
                            "Authorization": f"Bearer {key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                    trace.set(status=response.status_code)
            if observations is not None:
                record["http_status"] = response.status_code
            if response.status_code in {429, 500, 502, 503, 504} or response.status_code >= 500:
                reason = "RERANK_UNAVAILABLE"
            elif not response.is_success:
                reason = "RERANK_REJECTED"
            else:
                data = response.json()
                if observations is not None:
                    _record_usage(record, data)
                items = _extract_items(data)
                if any(index >= len(documents) for index, _ in items):
                    raise ValueError("Rerank index out of bounds")
                ordered = sorted(items, key=lambda pair: (-pair[1], pair[0]))
                min_score = self.settings.rerank_min_score
                ranked_docs: list[Document] = []
                score_map: dict[str, float] = {}
                seen_indices: set[int] = set()
                for index, score in ordered:
                    seen_indices.add(index)
                    doc = documents[index]
                    chunk_id = str(doc.metadata.get("chunk_id", index))
                    score_map[chunk_id] = score
                    if min_score is not None and score < min_score:
                        filtered_out += 1
                        continue
                    ranked_docs.append(doc)
                if min_score is None:
                    for index, doc in enumerate(documents):
                        if index not in seen_indices:
                            ranked_docs.append(doc)
                result = ranked_docs
                scores = score_map
        except TimeoutError:
            reason = "RERANK_TIMEOUT"
        except httpx.HTTPError:
            reason = "RERANK_UNAVAILABLE"
        except ValueError:
            reason = "RERANK_INVALID_RESPONSE"
        except AppError as exc:
            reason = exc.code
        event(
            "rerank_finished",
            provider="cross_encoder",
            success=reason is None,
            reason=reason,
            candidates=len(documents),
            selected=len(result),
            filtered_out=filtered_out,
            latency_ms=round((perf_counter() - started) * 1000, 2),
        )
        return RerankResult(
            result, reason, scores=scores, provider="cross_encoder"
        )

    async def close(self) -> None:
        """Close the HTTP client only when owned by this instance."""
        if self._owns_client:
            await self.client.aclose()
