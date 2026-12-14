import asyncio
import json

import pytest
from langchain_core.documents import Document

from retrieval_graph.providers.base import Completion

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "kind",
    ["valid", "forged", "duplicate", "missing", "bad_json", "timeout", "disabled"],
)
async def test_rerank_permutation_and_safe_fallback(runtime, monkeypatch, kind):
    from retrieval_graph.search.rerank import ChatReranker

    docs = [
        Document(page_content="source " + str(i), metadata={"chunk_id": str(i)})
        for i in range(3)
    ]
    seen = []

    async def complete(messages, **kwargs):
        seen.extend(messages)
        if kind == "timeout":
            await asyncio.sleep(0.03)
        value = {"chunk_ids": ["2", "1", "0"]}
        if kind == "forged":
            value["chunk_ids"] = ["2", "1", "fake"]
        if kind == "duplicate":
            value["chunk_ids"] = ["2", "1", "1"]
        if kind == "missing":
            value["chunk_ids"] = ["2", "1"]
        return Completion("bad" if kind == "bad_json" else json.dumps(value), 7, 2)

    monkeypatch.setattr(runtime.provider, "complete", complete)
    runtime.settings.rerank_timeout_seconds = 0.01
    runtime.settings.rerank_enabled = kind != "disabled"
    result = await ChatReranker(runtime).rerank("source", docs)
    if kind == "valid":
        assert [d.metadata["chunk_id"] for d in result.documents] == ["2", "1", "0"]
        assert result.reason is None
    else:
        assert result.documents == docs and result.reason
    if kind == "disabled":
        assert seen == []


async def test_rerank_only_reorders_budgeted_subset(runtime, monkeypatch):
    from retrieval_graph.search.rerank import ChatReranker

    runtime.settings.max_context_tokens = 1500
    docs = [
        Document(page_content="x" * 300, metadata={"chunk_id": str(i)})
        for i in range(10)
    ]

    async def complete(messages, **kwargs):
        evidence = json.loads(messages[0]["content"].split("证据：", 1)[1])
        assert 0 < len(evidence) < len(docs)
        return Completion(
            json.dumps({"chunk_ids": [d["chunk_id"] for d in reversed(evidence)]})
        )

    monkeypatch.setattr(runtime.provider, "complete", complete)
    result = await ChatReranker(runtime).rerank("x", docs)
    assert result.reason is None and len(result.documents) == len(docs)
    assert result.documents[-1] == docs[-1]


async def test_cross_encoder_dashscope_format_usage_and_zero_chat_budget():
    import httpx
    from pydantic import SecretStr

    from retrieval_graph.context.calls import CallBudget, current_budget
    from retrieval_graph.providers.observations import current_observations
    from retrieval_graph.search.cross_encoder import CrossEncoderReranker
    from retrieval_graph.settings import Settings

    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "output": {
                    "results": [
                        {"index": 2, "relevance_score": 0.94},
                        {"index": 0, "relevance_score": 0.41},
                        {"index": 1, "relevance_score": 0.12},
                    ]
                },
                "usage": {"prompt_tokens": 52, "total_tokens": 52},
                "request_id": "req-1",
            },
        )

    settings = Settings(
        _env_file=None,
        rerank_provider="cross_encoder",
        rerank_api_format="auto",
        rerank_base_url="https://dashscope.aliyuncs.com/api/v1",
        rerank_model="qwen3.7-text-rerank",
        rerank_api_key=SecretStr("sk-test-dashscope-key"),
        rerank_instruct="Retrieve fault troubleshooting passages.",
    )
    docs = [
        Document(page_content="first chunk", metadata={"chunk_id": "c0"}),
        Document(page_content="second chunk", metadata={"chunk_id": "c1"}),
        Document(page_content="third chunk", metadata={"chunk_id": "c2"}),
    ]
    budget = CallBudget(limit=3)
    obs: list[dict[str, object]] = []
    b_tok = current_budget.set(budget)
    o_tok = current_observations.set(obs)
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reranker = CrossEncoderReranker(settings, client=client)
            result = await reranker.rerank("E07 overheat", docs)
    finally:
        current_budget.reset(b_tok)
        current_observations.reset(o_tok)

    assert captured["url"] == (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    assert captured["auth"] == "Bearer sk-test-dashscope-key"
    assert captured["body"] == {
        "model": "qwen3.7-text-rerank",
        "input": {
            "query": "E07 overheat",
            "documents": ["first chunk", "second chunk", "third chunk"],
        },
        "parameters": {
            "top_n": 3,
            "return_documents": False,
            "instruct": "Retrieve fault troubleshooting passages.",
        },
    }
    assert result.reason is None
    assert result.provider == "cross_encoder"
    assert [d.metadata["chunk_id"] for d in result.documents] == ["c2", "c0", "c1"]
    assert result.scores == {"c2": 0.94, "c0": 0.41, "c1": 0.12}
    assert budget.calls == 0
    assert len(obs) == 1
    assert obs[0]["kind"] == "rerank"
    assert obs[0]["http_status"] == 200
    assert obs[0]["tokens_in"] == 52
    assert obs[0]["tokens_out"] == 0


async def test_cross_encoder_standard_format_and_min_score_cutoff():
    import httpx
    from pydantic import SecretStr

    from retrieval_graph.search.cross_encoder import CrossEncoderReranker
    from retrieval_graph.settings import Settings

    seen_url: list[str] = []
    seen_body: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_url.append(str(request.url))
        seen_body.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.88},
                    {"index": 0, "relevance_score": 0.15},
                ]
            },
        )

    settings = Settings(
        _env_file=None,
        rerank_provider="cross_encoder",
        rerank_api_format="standard",
        rerank_base_url="https://api.example.com/v1",
        rerank_model="bge-reranker-v2-m3",
        rerank_api_key=SecretStr("sk-test-standard"),
        rerank_min_score=0.5,
    )
    docs = [
        Document(page_content="noise", metadata={"chunk_id": "c0"}),
        Document(page_content="signal", metadata={"chunk_id": "c1"}),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await CrossEncoderReranker(settings, client=client).rerank("query", docs)

    assert seen_url == ["https://api.example.com/v1/rerank"]
    assert seen_body[0] == {
        "model": "bge-reranker-v2-m3",
        "query": "query",
        "documents": ["noise", "signal"],
        "top_n": 2,
    }
    assert result.reason is None
    assert [d.metadata["chunk_id"] for d in result.documents] == ["c1"]
    assert result.scores == {"c1": 0.88, "c0": 0.15}


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("disabled", "RERANK_DISABLED"),
        ("missing_config", "CONFIG_REQUIRED"),
        ("server_error", "RERANK_UNAVAILABLE"),
        ("rate_limit", "RERANK_UNAVAILABLE"),
        ("client_error", "RERANK_REJECTED"),
        ("bad_json", "RERANK_INVALID_RESPONSE"),
        ("dup_index", "RERANK_INVALID_RESPONSE"),
        ("oob_index", "RERANK_INVALID_RESPONSE"),
        ("nan_score", "RERANK_INVALID_RESPONSE"),
        ("timeout", "RERANK_TIMEOUT"),
    ],
)
async def test_cross_encoder_safe_fallbacks(case, expected_reason):
    import httpx
    from pydantic import SecretStr

    from retrieval_graph.search.cross_encoder import CrossEncoderReranker
    from retrieval_graph.settings import Settings

    async def handler(request: httpx.Request) -> httpx.Response:
        del request
        if case == "timeout":
            await asyncio.sleep(0.05)
        if case == "server_error":
            return httpx.Response(503, text="unavailable")
        if case == "rate_limit":
            return httpx.Response(429, text="slow down")
        if case == "client_error":
            return httpx.Response(400, text="bad request")
        if case == "bad_json":
            return httpx.Response(200, text="not-json")
        if case == "dup_index":
            return httpx.Response(
                200,
                json={
                    "output": {
                        "results": [
                            {"index": 0, "relevance_score": 0.9},
                            {"index": 0, "relevance_score": 0.8},
                        ]
                    }
                },
            )
        if case == "oob_index":
            return httpx.Response(
                200,
                json={"output": {"results": [{"index": 5, "relevance_score": 0.9}]}},
            )
        if case == "nan_score":
            return httpx.Response(
                200,
                json={
                    "output": {"results": [{"index": 0, "relevance_score": "NaN"}]}
                },
            )
        return httpx.Response(200, json={"output": {"results": []}})

    settings = Settings(
        _env_file=None,
        rerank_enabled=case != "disabled",
        rerank_provider="cross_encoder",
        rerank_base_url=""
        if case == "missing_config"
        else "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
        rerank_model="" if case == "missing_config" else "qwen3.7-text-rerank",
        rerank_api_key=SecretStr("" if case == "missing_config" else "sk-test-key"),
        rerank_timeout_seconds=0.01 if case == "timeout" else 5.0,
    )
    docs = [
        Document(page_content="a", metadata={"chunk_id": "c0"}),
        Document(page_content="b", metadata={"chunk_id": "c1"}),
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await CrossEncoderReranker(settings, client=client).rerank("q", docs)

    assert result.documents == docs
    assert result.reason == expected_reason
    assert result.provider == "cross_encoder"


async def test_query_service_wires_cross_encoder_without_chat_calls(runtime, monkeypatch):
    import httpx
    from pydantic import SecretStr

    from retrieval_graph.search.cross_encoder import CrossEncoderReranker
    from retrieval_graph.search.hybrid import SearchService

    await runtime.ingest("alice", "a.txt", b"E07 thermal sensor warning")
    await runtime.ingest("alice", "b.txt", b"E07 filter inspection procedure")

    async def fail_chat(*args, **kwargs):
        raise AssertionError("Chat provider should not be called by CrossEncoderReranker")

    monkeypatch.setattr(runtime.provider, "complete", fail_chat)
    runtime.settings.rerank_provider = "cross_encoder"
    runtime.settings.rerank_base_url = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    )
    runtime.settings.rerank_model = "qwen3.7-text-rerank"
    runtime.settings.rerank_api_key = SecretStr("sk-test-wired")

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        docs = body["input"]["documents"]
        results = [
            {
                "index": idx,
                "relevance_score": 0.95 if "filter" in text else 0.25,
            }
            for idx, text in enumerate(docs)
        ]
        return httpx.Response(200, json={"output": {"results": results}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        runtime._reranker = CrossEncoderReranker(runtime.settings, client=client)
        result = await SearchService(runtime).search("alice", "E07 filter", "hybrid_rerank")

    assert result.effective_mode == "hybrid_rerank"
    assert result.rerank_provider == "cross_encoder"
    assert result.fallback_reasons == []
    assert "filter" in result.documents[0].page_content
    assert result.rerank_scores

