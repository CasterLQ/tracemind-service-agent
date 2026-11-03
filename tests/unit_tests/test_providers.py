"""Verify compatible wire contracts, independent credentials and bounded failures."""

import asyncio
import json

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from retrieval_graph.errors import AppError
from retrieval_graph.providers.compatible import CompatibleProvider
from retrieval_graph.settings import Settings

pytestmark = pytest.mark.anyio


def settings(**overrides):
    return Settings(
        _env_file=None,
        chat_base_url="https://chat.invalid/v1",
        chat_model="chat",
        chat_api_key=SecretStr("private-chat"),
        embedding_base_url="https://embed.invalid/v4",
        embedding_model="fake",
        embedding_dimension=4,
        embedding_api_key=SecretStr("private-embed"),
        **overrides,
    )


async def test_independent_endpoints_credentials_ordering_and_usage():
    seen = []

    def handle(request):
        body = json.loads(request.content)
        seen.append(
            (request.url.host, request.url.path, request.headers["authorization"], body)
        )
        if request.url.host == "embed.invalid":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": 1, "embedding": [0, 1, 0, 0]},
                        {"index": 0, "embedding": [1, 0, 0, 0]},
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 2},
            },
        )

    provider = CompatibleProvider(
        settings(), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        assert await provider.embed(["one", "two"]) == [[1, 0, 0, 0], [0, 1, 0, 0]]
        response = await provider.complete([{"role": "user", "content": "hello"}])
        assert response.tokens_in == 7 and response.tokens_out == 2
        assert seen[0][:3] == (
            "embed.invalid",
            "/v4/embeddings",
            "Bearer private-embed",
        )
        assert seen[1][:3] == (
            "chat.invalid",
            "/v1/chat/completions",
            "Bearer private-chat",
        )
        assert "dimensions" not in seen[0][3]
    finally:
        await provider.close()


@pytest.mark.parametrize(
    "entries,code",
    [
        ([{"index": 0, "embedding": [1, 0]}], "EMBEDDING_DIMENSION"),
        ([], "MODEL_INVALID_RESPONSE"),
        ([{"index": 1, "embedding": [1, 0, 0, 0]}], "MODEL_INVALID_RESPONSE"),
        ([{"index": 0, "embedding": [0, 0, 0, 0]}], "MODEL_INVALID_RESPONSE"),
        ([{"index": 0, "embedding": ["nan", 0, 0, 0]}], "MODEL_INVALID_RESPONSE"),
    ],
)
async def test_invalid_vectors(entries, code):
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": entries}),
        )
    )
    provider = CompatibleProvider(settings(), client)
    try:
        with pytest.raises(AppError) as error:
            await provider.embed(["one"])
        assert error.value.code == code
    finally:
        await provider.close()


@pytest.mark.parametrize(
    "status,expected_calls,code",
    [
        (401, 1, "MODEL_REJECTED"),
        (400, 1, "MODEL_REJECTED"),
        (429, 2, "MODEL_UNAVAILABLE"),
        (503, 2, "MODEL_UNAVAILABLE"),
    ],
)
async def test_retries_are_bounded_and_errors_are_redacted(
    status, expected_calls, code
):
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            status, text="provider leaked private-embed and mysql password"
        )

    provider = CompatibleProvider(
        settings(), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        with pytest.raises(AppError) as error:
            await provider.embed(["one"])
        assert calls == expected_calls and error.value.code == code
        assert "private-embed" not in str(error.value) and "password" not in str(
            error.value
        )
    finally:
        await provider.close()


async def test_real_async_timeout_and_missing_config():
    async def slow(request):
        await asyncio.sleep(0.1)
        return httpx.Response(200, json={})

    config = settings(call_timeout_seconds=0.01, max_retries=0)
    provider = CompatibleProvider(
        config, httpx.AsyncClient(transport=httpx.MockTransport(slow))
    )
    try:
        with pytest.raises(AppError) as error:
            await provider.embed(["one"])
        assert error.value.code == "MODEL_UNAVAILABLE"
    finally:
        await provider.close()
    provider = CompatibleProvider(Settings(_env_file=None))
    try:
        with pytest.raises(AppError) as error:
            await provider.embed(["one"])
        assert error.value.code == "CONFIG_REQUIRED"
    finally:
        await provider.close()


async def test_zhipu_explicit_dimensions_and_conservative_byte_guard():
    config = Settings(
        _env_file=None,
        embedding_base_url="https://open.bigmodel.cn/api/paas/v4",
        embedding_model="embedding-3",
        embedding_dimension=512,
        embedding_api_key=SecretStr("synthetic-key"),
        embedding_send_dimensions=True,
        embedding_max_input_bytes=3000,
    )
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"data": [{"index": 0, "embedding": [1.0] * 512}]}
        )

    provider = CompatibleProvider(
        config, httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        assert len((await provider.embed(["中文资料"]))[0]) == 512
        assert seen[0]["dimensions"] == 512
        assert seen[0]["model"] == "embedding-3"
        with pytest.raises(AppError) as error:
            await provider.embed(["中" * 1001])
        assert error.value.code == "EMBEDDING_INPUT_TOO_LONG"
        with pytest.raises(AppError) as error:
            await provider.embed(["x"] * 65)
        assert error.value.code == "EMBEDDING_BATCH_TOO_LARGE"
        assert len(seen) == 1
    finally:
        await provider.close()


async def test_invalid_zhipu_settings():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None, embedding_model="embedding-3", embedding_dimension=1536
        )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, embedding_model="embedding-3", embedding_batch_size=65)


async def test_deepseek_json_mode_is_selective_and_thinking_can_be_disabled():
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    config = settings(chat_thinking="disabled", chat_json_mode=True)
    provider = CompatibleProvider(
        config, httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        await provider.complete([{"role": "user", "content": "rewrite"}])
        await provider.complete(
            [{"role": "user", "content": "json answer"}], json_output=True
        )
        assert seen[0]["thinking"] == {"type": "disabled"}
        assert "response_format" not in seen[0]
        assert seen[1]["response_format"] == {"type": "json_object"}
    finally:
        await provider.close()


async def test_empty_chat_is_retried_with_actual_usage_accumulated():
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "" if calls == 1 else "ok"},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1},
            },
        )

    provider = CompatibleProvider(
        settings(), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        result = await provider.complete([{"role": "user", "content": "synthetic"}])
        assert calls == 2 and result.text == "ok"
        assert result.tokens_in == 10 and result.tokens_out == 2
    finally:
        await provider.close()


@pytest.mark.parametrize(
    "content,finish,code,expected_calls",
    [
        (None, "stop", "MODEL_EMPTY_RESPONSE", 2),
        ("partial", "length", "MODEL_OUTPUT_TRUNCATED", 1),
        (None, "content_filter", "MODEL_REJECTED", 1),
    ],
)
async def test_empty_retry_is_bounded_and_other_rejections_not_retried(
    content, finish, code, expected_calls
):
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": finish, "message": {"content": content}}]
            },
        )

    provider = CompatibleProvider(
        settings(), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        with pytest.raises(AppError) as error:
            await provider.complete([{"role": "user", "content": "synthetic"}])
        assert error.value.code == code and calls == expected_calls
    finally:
        await provider.close()


async def test_transport_and_empty_retries_share_total_attempt_budget():
    attempts = 0

    def handle(request):
        nonlocal attempts
        attempts += 1
        if attempts % 2:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "" if attempts == 2 else "ok"},
                    }
                ]
            },
        )

    provider = CompatibleProvider(
        settings(), httpx.AsyncClient(transport=httpx.MockTransport(handle))
    )
    try:
        with pytest.raises(AppError) as raised:
            await provider.complete([{"role": "user", "content": "synthetic"}])
        assert raised.value.code == "MODEL_EMPTY_RESPONSE" and attempts == 2
    finally:
        await provider.close()
