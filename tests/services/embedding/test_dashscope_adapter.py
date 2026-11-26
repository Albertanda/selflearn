"""Native Aliyun DashScope embedding adapter: exact URL, body and dimensions."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from deeptutor.services.embedding.adapters.base import (
    EmbeddingProviderError,
    EmbeddingRequest,
)
from deeptutor.services.embedding.adapters.dashscope_native import (
    DashScopeMultiModalEmbeddingAdapter,
)


def _capture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: int = 200,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["headers"] = kwargs.get("headers")
        request = httpx.Request("POST", url)
        body = payload if payload is not None else {
            "output": {
                "embeddings": [
                    {"text_index": 0, "embedding": [0.1, 0.2, 0.3]},
                    {"text_index": 1, "embedding": [0.4, 0.5, 0.6]},
                ]
            },
            "usage": {"input_tokens": 4},
        }
        return httpx.Response(status_code=status, json=body, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return captured


@pytest.mark.asyncio
async def test_text_native_posts_exact_text_url_and_native_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = (
        "https://proxy.example.com/region/cn-beijing/workspace/ws-1/"
        "api/v1/services/embeddings/text-embedding/text-embedding?tenant=demo"
    )
    captured = _capture(monkeypatch)
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk-dashscope",
            "base_url": endpoint,
            "model": "text-embedding-v4",
            "dimensions": 3,
            "send_dimensions": True,
            "request_timeout": 5,
        }
    )

    result = await adapter.embed(
        EmbeddingRequest(texts=["hello", "world"], model="text-embedding-v4")
    )

    assert captured["url"] == endpoint
    assert captured["json"] == {
        "model": "text-embedding-v4",
        "input": {"texts": ["hello", "world"]},
        "parameters": {"dimension": 3},
    }
    assert captured["headers"]["Authorization"] == "Bearer sk-dashscope"
    assert result.embeddings == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert result.dimensions == 3


@pytest.mark.asyncio
async def test_multimodal_native_posts_contents_and_fusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = (
        "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
        "multimodal-embedding/multimodal-embedding"
    )
    captured = _capture(
        monkeypatch,
        payload={
            "output": {"embeddings": [{"index": 0, "embedding": [0.4, 0.5]}]},
            "usage": {},
        },
    )
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk-dashscope",
            "base_url": endpoint,
            "model": "qwen3-vl-embedding",
            "dimensions": 0,
            "send_dimensions": True,
            "request_timeout": 5,
        }
    )
    contents = [{"text": "a slide"}, {"image": "https://example.com/img.png"}]

    result = await adapter.embed(
        EmbeddingRequest(
            texts=[],
            model="qwen3-vl-embedding",
            contents=contents,
            enable_fusion=True,
        )
    )

    assert captured["url"] == endpoint
    assert captured["json"] == {
        "model": "qwen3-vl-embedding",
        "input": {"contents": contents},
        "parameters": {"enable_fusion": True},
    }
    assert result.embeddings == [[0.4, 0.5]]


@pytest.mark.asyncio
async def test_dimension_is_omitted_when_send_dimensions_is_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture(monkeypatch, payload={"output": {"embeddings": [{"text_index": 0, "embedding": [0.1, 0.2, 0.3]}]}})
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk",
            "base_url": (
                "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
                "text-embedding/text-embedding"
            ),
            "model": "text-embedding-v4",
            "dimensions": 1024,
            "send_dimensions": False,
            "request_timeout": 5,
        }
    )
    await adapter.embed(EmbeddingRequest(texts=["x"], model="text-embedding-v4"))
    assert "parameters" not in captured["json"]


@pytest.mark.asyncio
async def test_model_and_native_surface_mismatch_is_rejected_before_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture(monkeypatch)
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk",
            "base_url": (
                "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
                "multimodal-embedding/multimodal-embedding"
            ),
            "model": "text-embedding-v4",
            "dimensions": 1024,
            "request_timeout": 5,
        }
    )
    with pytest.raises(ValueError, match="text embedding surface"):
        await adapter.embed(EmbeddingRequest(texts=["x"], model="text-embedding-v4"))
    assert captured == {}


@pytest.mark.asyncio
async def test_native_http_error_keeps_safe_structured_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _capture(monkeypatch, status=429, payload={"code": "Throttling", "message": "slow down"})
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk",
            "base_url": (
                "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
                "text-embedding/text-embedding"
            ),
            "model": "text-embedding-v4",
            "dimensions": 0,
            "request_timeout": 5,
        }
    )
    with pytest.raises(EmbeddingProviderError) as exc_info:
        await adapter.embed(EmbeddingRequest(texts=["x"], model="text-embedding-v4"))
    assert exc_info.value.status == 429
    assert exc_info.value.provider == "aliyun_native"


def test_get_model_info_reports_multimodal_capability() -> None:
    adapter = DashScopeMultiModalEmbeddingAdapter(
        {
            "api_key": "sk",
            "base_url": "https://...",
            "model": "qwen3-vl-embedding",
        }
    )
    info = adapter.get_model_info()
    assert info["multimodal"] is True
    assert info["provider"] == "aliyun"
    assert 2560 in info["supported_dimensions"]


@pytest.mark.parametrize(
    ("model", "multimodal", "endpoint_tail"),
    [
        ("text-embedding-v4", False, "/text-embedding/text-embedding"),
        ("text-embedding-v3", False, "/text-embedding/text-embedding"),
        ("some-unknown-model", False, "/text-embedding/text-embedding"),
        ("qwen3-vl-embedding", True, "/multimodal-embedding/multimodal-embedding"),
        ("multimodal-embedding-v1", True, "/multimodal-embedding/multimodal-embedding"),
    ],
)
def test_dashscope_endpoint_routing(model: str, multimodal: bool, endpoint_tail: str) -> None:
    from deeptutor.services.config.embedding_endpoint import (
        dashscope_embedding_endpoint,
        is_dashscope_multimodal_embedding_model,
    )

    assert is_dashscope_multimodal_embedding_model(model) is multimodal
    assert dashscope_embedding_endpoint(model).endswith(endpoint_tail)
