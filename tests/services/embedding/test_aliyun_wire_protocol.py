"""Actual HTTP wire contract for the three Aliyun embedding paths."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from deeptutor.services.embedding.client import EmbeddingClient
from deeptutor.services.embedding.config import EmbeddingConfig


def _capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    async def fake_post(self: httpx.AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["headers"] = kwargs.get("headers")
        request = httpx.Request("POST", url)
        payload = captured["json"]
        if "input" in payload and isinstance(payload["input"], dict):
            vectors = [[0.1, 0.2, 0.3, 0.4] for _ in payload["input"].get("texts", [])]
            if payload["input"].get("contents"):
                vectors = [[0.5, 0.6, 0.7, 0.8]]
            body = {
                "output": {
                    "embeddings": [
                        {"index": index, "embedding": vector}
                        for index, vector in enumerate(vectors)
                    ]
                },
                "usage": {"input_tokens": 3},
            }
        else:
            body = {
                "data": [
                    {"index": index, "embedding": [0.1, 0.2, 0.3, 0.4]}
                    for index, _ in enumerate(payload["input"])
                ],
                "model": payload["model"],
            }
        return httpx.Response(200, json=body, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return captured


def _config(**overrides: Any) -> EmbeddingConfig:
    values = {
        "model": "qwen3.7-text-embedding",
        "api_key": "sk-fictitious",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        "effective_url": "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
        "binding": "aliyun",
        "provider_name": "aliyun",
        "provider_mode": "standard",
        "protocol": "compatible",
        "dim": 4,
        "send_dimensions": True,
        "request_timeout": 5,
    }
    values.update(overrides)
    return EmbeddingConfig(**values)


@pytest.mark.asyncio
async def test_text_compatible_posts_exact_url_openai_body_and_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _capture(monkeypatch)
    client = EmbeddingClient(_config())
    vectors = await client.embed(["alpha", "beta"])

    assert captured["url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
    assert captured["json"] == {
        "input": ["alpha", "beta"],
        "model": "qwen3.7-text-embedding",
        "dimensions": 4,
    }
    assert captured["headers"]["Authorization"] == "Bearer sk-fictitious"
    assert len(vectors) == 2
    assert client.adapter.__class__.__name__ == "OpenAICompatibleEmbeddingAdapter"


@pytest.mark.asyncio
async def test_text_native_posts_exact_native_url_native_body_and_dimension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = (
        "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
        "text-embedding/text-embedding"
    )
    captured = _capture(monkeypatch)
    client = EmbeddingClient(
        _config(
            model="text-embedding-v4",
            base_url=endpoint,
            effective_url=endpoint,
            protocol="native",
        )
    )
    await client.embed(["alpha", "beta"])

    assert captured["url"] == endpoint
    assert captured["json"] == {
        "model": "text-embedding-v4",
        "input": {"texts": ["alpha", "beta"]},
        "parameters": {"dimension": 4},
    }
    assert client.adapter.__class__.__name__ == "DashScopeMultiModalEmbeddingAdapter"


@pytest.mark.asyncio
async def test_multimodal_native_posts_exact_url_and_contents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    endpoint = (
        "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
        "multimodal-embedding/multimodal-embedding"
    )
    captured = _capture(monkeypatch)
    client = EmbeddingClient(
        _config(
            model="qwen3-vl-embedding",
            base_url=endpoint,
            effective_url=endpoint,
            protocol="native",
            dim=4,
        )
    )
    vectors = await client.embed_contents([{"text": "problem page"}])

    assert captured["url"] == endpoint
    assert captured["json"] == {
        "model": "qwen3-vl-embedding",
        "input": {"contents": [{"text": "problem page"}]},
        "parameters": {"dimension": 4, "enable_fusion": False},
    }
    assert vectors == [[0.5, 0.6, 0.7, 0.8]]


def test_compatible_url_keeps_aliyun_provider_identity() -> None:
    client = EmbeddingClient(_config())
    assert client.config.binding == "aliyun"
    assert client.config.provider_name == "aliyun"
    assert client.config.protocol == "compatible"


def test_native_text_model_on_multimodal_url_is_rejected_before_http() -> None:
    endpoint = (
        "https://dashscope.aliyuncs.com/api/v1/services/embeddings/"
        "multimodal-embedding/multimodal-embedding"
    )
    with pytest.raises(ValueError, match="text embedding surface"):
        EmbeddingClient(
            _config(
                model="text-embedding-v4",
                base_url=endpoint,
                effective_url=endpoint,
                protocol="native",
            )
        )
