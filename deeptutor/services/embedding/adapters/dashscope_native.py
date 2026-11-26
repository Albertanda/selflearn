"""Aliyun DashScope native embedding adapter (text + multimodal).

DashScope exposes two *native* embedding surfaces and one OpenAI-compatible
surface. This adapter owns the native surfaces only:

* text models use ``POST /text-embedding/text-embedding`` with
  ``input={"texts": [...]}``;
* multimodal models use ``POST /multimodal-embedding/multimodal-embedding``
  with ``input={"contents": [...]}``;
* dimensions are carried in ``parameters.dimension`` (when enabled).

The old implementation delegated URL selection to the ``dashscope`` SDK, which
derived the endpoint from the model id and silently ignored the Settings URL.
That made the saved endpoint and the real request diverge, and made a gateway,
region, business-space prefix or query parameter impossible to verify. The
adapter now posts the exact resolved URL with ``httpx`` so the request target,
body and dimension are all observable. The compatible endpoint is *not* handled
here; :class:`OpenAICompatibleEmbeddingAdapter` serves that protocol.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

import httpx

from deeptutor.services.embedding.metering import post_embedding

from deeptutor.services.config.embedding_endpoint import (
    dashscope_embedding_endpoint,
    dashscope_native_model_kind,
    is_dashscope_multimodal_embedding_model,
)
from deeptutor.services.llm.openai_http_client import disable_ssl_verify_enabled

from .base import (
    BaseEmbeddingAdapter,
    EmbeddingProviderError,
    EmbeddingRequest,
    EmbeddingResponse,
)

logger = logging.getLogger(__name__)


class DashScopeMultiModalEmbeddingAdapter(BaseEmbeddingAdapter):
    """Native Aliyun DashScope (Bailian) text + multimodal embedding adapter."""

    MODELS_INFO = {
        "qwen3-vl-embedding": {
            "default": 2560,
            "dimensions": [256, 512, 768, 1024, 1536, 2048, 2560],
            "multimodal": True,
        },
        "multimodal-embedding-v1": {
            "default": 1024,
            "dimensions": [],
            "multimodal": True,
        },
        "text-embedding-v3": {"default": 1024, "dimensions": [], "multimodal": False},
        "text-embedding-v4": {"default": 1024, "dimensions": [], "multimodal": False},
    }

    def _native_endpoint(self, model_name: str) -> str:
        endpoint = str(self.base_url or "").strip()
        if endpoint:
            return endpoint
        return dashscope_embedding_endpoint(model_name)

    def _build_contents(self, request: EmbeddingRequest) -> List[Dict[str, Any]]:
        if request.contents:
            return [dict(item) for item in request.contents if isinstance(item, dict)]
        return [{"text": text} for text in request.texts]

    def _dimension(self, request: EmbeddingRequest) -> int | None:
        dim_value = request.dimensions or self.dimensions
        if dim_value and self.send_dimensions is not False:
            return int(dim_value)
        return None

    def _build_parameters(self, request: EmbeddingRequest) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        dimension = self._dimension(request)
        if dimension is not None:
            params["dimension"] = dimension
        if request.enable_fusion is not None:
            params["enable_fusion"] = bool(request.enable_fusion)
        return params

    def _build_text_inputs(self, request: EmbeddingRequest) -> List[str]:
        if request.texts:
            return list(request.texts)
        return [
            str(item["text"])
            for item in (request.contents or [])
            if isinstance(item, dict) and item.get("text")
        ]

    def _build_text_parameters(self, request: EmbeddingRequest) -> Dict[str, Any]:
        # TextEmbedding has no ``enable_fusion`` knob.
        params: Dict[str, Any] = {}
        dimension = self._dimension(request)
        if dimension is not None:
            params["dimension"] = dimension
        return params

    @staticmethod
    def _payload(
        model_name: str,
        input_payload: Dict[str, Any],
        parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"model": model_name, "input": input_payload}
        if parameters:
            payload["parameters"] = parameters
        return payload

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        model_name = request.model or self.model
        if not model_name:
            raise ValueError("An Aliyun embedding model id is required.")
        multimodal = is_dashscope_multimodal_embedding_model(model_name)
        endpoint = self._native_endpoint(model_name)
        native_kind = dashscope_native_model_kind(endpoint)
        expected_kind = "multimodal" if multimodal else "text"
        if native_kind is not None and native_kind != expected_kind:
            raise ValueError(
                f"Aliyun model {model_name!r} uses the {expected_kind} embedding "
                f"surface, but the saved native endpoint is the {native_kind} "
                "surface. Update the Endpoint URL before sending a request."
            )
        if multimodal:
            return await self._post_native(
                endpoint=endpoint,
                model_name=model_name,
                input_payload={"contents": self._build_contents(request)},
                parameters=self._build_parameters(request),
            )
        return await self._post_native(
            endpoint=endpoint,
            model_name=model_name,
            input_payload={"texts": self._build_text_inputs(request)},
            parameters=self._build_text_parameters(request),
        )

    async def _post_native(
        self,
        *,
        endpoint: str,
        model_name: str,
        input_payload: Dict[str, Any],
        parameters: Dict[str, Any],
    ) -> EmbeddingResponse:
        headers = {"Content-Type": "application/json"}
        api_key = str(self.api_key or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        headers.update({str(k): str(v) for k, v in (self.extra_headers or {}).items()})

        payload = self._payload(model_name, input_payload, parameters)
        logger.debug(
            "Calling native DashScope embedding endpoint model=%s items=%s params=%s",
            model_name,
            len(next(iter(input_payload.values()), [])),
            parameters,
        )
        timeout = httpx.Timeout(
            connect=10.0,
            read=max(int(self.request_timeout or 60), 60),
            write=10.0,
            pool=10.0,
        )
        try:
            async with httpx.AsyncClient(
                timeout=timeout, verify=not disable_ssl_verify_enabled()
            ) as client:
                response = await post_embedding(client, endpoint, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise EmbeddingProviderError("Aliyun embedding request timed out", status=408, model=model_name, provider="aliyun_native") from exc
        except httpx.HTTPError as exc:
            raise EmbeddingProviderError(
                "Aliyun embedding request failed before a response was received",
                model=model_name,
                url=endpoint,
                provider="aliyun_native",
            ) from exc

        if response.status_code >= 400:
            body_text = response.text
            raise EmbeddingProviderError(
                f"Aliyun embedding provider returned HTTP {response.status_code}",
                status=response.status_code,
                body=body_text,
                model=model_name,
                url=endpoint,
                provider="aliyun_native",
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise EmbeddingProviderError(
                "Aliyun embedding response was not JSON",
                status=response.status_code,
                model=model_name,
                url=endpoint,
                provider="aliyun_native",
            ) from exc
        expected_count = 1 if parameters.get("enable_fusion") is True else len(next(iter(input_payload.values()), []))
        return self._parse_response(data, model_name, request_dimensions=parameters.get("dimension"), expected_count=expected_count)

    @staticmethod
    def _parse_response(
        data: Any,
        model_name: str,
        *,
        request_dimensions: int | None = None,
        expected_count: int | None = None,
    ) -> EmbeddingResponse:
        if not isinstance(data, dict):
            raise ValueError("Aliyun embedding response is not a JSON object")
        # A 2xx can still carry a native error envelope.
        if data.get("code") and not data.get("output"):
            raise ValueError("Aliyun embedding response reported an error")
        output = data.get("output")
        if not isinstance(output, dict):
            raise ValueError("Aliyun embedding response is missing `output`")
        raw = output.get("embeddings")
        if not isinstance(raw, list):
            raw = []
        indexed: list[tuple[int, List[float]]] = []
        for fallback, item in enumerate(raw):
            if not isinstance(item, dict):
                raise ValueError("Aliyun embedding item is not an object")
            vector = item.get("embedding")
            if not isinstance(vector, list) or not vector or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in vector):
                raise ValueError("Aliyun embedding vector is invalid")
            index = item.get("text_index", item.get("index", fallback))
            if isinstance(index, bool) or not isinstance(index, int):
                raise ValueError("Aliyun embedding index is invalid")
            indexed.append((index, [float(value) for value in vector]))
        indexed.sort(key=lambda pair: pair[0])
        if [index for index, _ in indexed] != list(range(len(indexed))) or (expected_count is not None and len(indexed) != expected_count):
            raise ValueError("Aliyun embedding response indexes/count do not match input")
        embeddings = [vector for _index, vector in indexed]
        if not embeddings:
            raise ValueError(
                "Aliyun embedding response parsed successfully but contained no vectors"
            )
        if request_dimensions is not None and any(
            len(vector) != request_dimensions for vector in embeddings
        ):
            raise ValueError(
                "Aliyun embedding response dimension does not match the requested dimension"
            )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        actual_dims = len(embeddings[0])
        logger.info(
            "Successfully generated %s native DashScope embeddings "
            "(model: %s, dimensions: %s)",
            len(embeddings),
            model_name,
            actual_dims,
        )
        return EmbeddingResponse(
            embeddings=embeddings,
            model=model_name,
            dimensions=actual_dims,
            usage=dict(usage),
        )

    def get_model_info(self) -> Dict[str, Any]:
        from deeptutor.services.model_discovery.metadata import official_parameters_for

        info = self.MODELS_INFO.get(self.model or "", {})
        documented = official_parameters_for(provider="dashscope", model_id=self.model or "")
        values = documented.values if documented is not None else {}
        dimensions = values.get("supported_dimensions", info.get("dimensions", []))
        return {
            "model": self.model,
            "dimensions": values.get("default_dimensions", info.get("default", self.dimensions)),
            "supported_dimensions": dimensions,
            "supports_variable_dimensions": len(dimensions) > 1,
            "multimodal": is_dashscope_multimodal_embedding_model(self.model),
            "provider": "aliyun",
        }


__all__ = ["DashScopeMultiModalEmbeddingAdapter"]
