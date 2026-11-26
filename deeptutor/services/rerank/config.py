"""Read-only configuration resolution for the optional rerank service."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

from deeptutor.services.config.model_catalog import get_model_catalog_service

RERANK_SERVICE = "rerank"
RERANK_PROTOCOLS: dict[str, dict[str, Any]] = {
    "jina_v1": {
        "label": "Jina Rerank v1",
        "default_endpoint": "https://api.jina.ai/v1/rerank",
        "discovery_supported": False,
        "top_n_supported": True,
        "docs_url": "https://api.jina.ai/docs",
        "checked_at": "2026-11-07",
    },
    "cohere_v2": {
        "label": "Cohere Rerank v2",
        "default_endpoint": "https://api.cohere.com/v2/rerank",
        "discovery_supported": False,
        "top_n_supported": True,
        "docs_url": "https://docs.cohere.com/reference/rerank",
        "checked_at": "2026-11-07",
    },
}
MAX_CANDIDATES = 30
MAX_INPUT_TOKENS = 12_000
MAX_PER_CANDIDATE_TOKENS = 2_048
MAX_DEADLINE_MS = 10_000
MAX_RETRIES = 0


class RerankConfigError(ValueError):
    """A safely projected configuration failure; no secret is included."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(detail or code)


@dataclass(slots=True)
class RerankResolution:
    profile_id: str
    model_id: str
    model_name: str
    protocol: str
    endpoint: str = field(repr=False)
    api_key: str = field(repr=False)
    api_version: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict, repr=False)
    top_n: int | None = None
    enabled: bool = True
    max_candidates: int = MAX_CANDIDATES
    max_input_tokens: int = MAX_INPUT_TOKENS
    max_per_candidate_tokens: int = MAX_PER_CANDIDATE_TOKENS
    timeout_ms: int = MAX_DEADLINE_MS
    max_retries: int = MAX_RETRIES


def _text(value: Any, what: str, *, maximum: int = 4096) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RerankConfigError("invalid_config", f"{what} is empty")
    text = value.strip()
    if len(text) > maximum or "\x00" in text:
        raise RerankConfigError("invalid_config", f"{what} is invalid")
    return text


def _endpoint(value: Any) -> str:
    endpoint = _text(value, "rerank endpoint", maximum=4096)
    try:
        parsed = urlsplit(endpoint)
        _ = parsed.port
    except ValueError:
        raise RerankConfigError("invalid_endpoint") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise RerankConfigError("invalid_endpoint", "rerank endpoint must be http(s)")
    if parsed.username or parsed.password or parsed.fragment:
        raise RerankConfigError("invalid_endpoint", "rerank endpoint cannot carry credentials or fragments")
    return endpoint


def _headers(value: Any) -> dict[str, str]:
    if value in (None, ""):
        return {}
    if not isinstance(value, Mapping) or len(value) > 32:
        raise RerankConfigError("invalid_config", "extra_headers must be a mapping")
    out: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise RerankConfigError("invalid_config", "extra_headers entries must be strings")
        if not key.strip() or len(key) > 128 or len(item) > 2048 or any(ord(ch) < 32 or ord(ch) == 127 for ch in key + item):
            raise RerankConfigError("invalid_config", "extra_headers entry is invalid")
        if key.lower() in {"authorization", "content-length", "host", "transfer-encoding", "accept-encoding"}:
            raise RerankConfigError("invalid_config", "reserved header")
        out[key] = item
    return out


def _service_and_active(catalog: Mapping[str, Any], *, require_enabled: bool) -> tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]:
    services = catalog.get("services") if isinstance(catalog.get("services"), Mapping) else {}
    service = services.get(RERANK_SERVICE) if isinstance(services, Mapping) else None
    if not isinstance(service, Mapping):
        raise RerankConfigError("not_configured")
    enabled = service.get("enabled") is True
    if require_enabled and not enabled:
        raise RerankConfigError("disabled")
    profile_id = service.get("active_profile_id")
    model_id = service.get("active_model_id")
    raw_profiles = service.get("profiles")
    profiles = [row for row in raw_profiles if isinstance(row, Mapping)] if isinstance(raw_profiles, list) else []
    profile = next((row for row in profiles if row.get("id") == profile_id), None)
    if profile is None:
        raise RerankConfigError("no_default_profile")
    raw_models = profile.get("models")
    models = [row for row in raw_models if isinstance(row, Mapping)] if isinstance(raw_models, list) else []
    model = next((row for row in models if row.get("id") == model_id), None)
    if model is None:
        raise RerankConfigError("no_default_model")
    return service, profile, model


def _resolution(service: Mapping[str, Any], profile: Mapping[str, Any], model: Mapping[str, Any], *, enabled: bool) -> RerankResolution:
    protocol = profile.get("binding")
    if not isinstance(protocol, str) or protocol not in RERANK_PROTOCOLS:
        raise RerankConfigError("unsupported_protocol")
    profile_id = _text(profile.get("id"), "profile id", maximum=128)
    model_id = _text(model.get("id"), "model id", maximum=128)
    model_name = _text(model.get("model"), "provider model id", maximum=256)
    endpoint = _endpoint(profile.get("base_url"))
    api_key = str(profile.get("api_key") or "").strip()
    if len(api_key) > 8192 or "\x00" in api_key:
        raise RerankConfigError("invalid_config", "api key is invalid")
    extra_headers = _headers(profile.get("extra_headers"))
    top_n = service.get("top_n")
    if top_n is not None:
        if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 1 or top_n > MAX_CANDIDATES:
            raise RerankConfigError("invalid_config", "top_n is invalid")
    return RerankResolution(
        profile_id=profile_id,
        model_id=model_id,
        model_name=model_name,
        protocol=str(protocol),
        endpoint=endpoint,
        api_key=api_key,
        api_version=str(profile.get("api_version") or ""),
        extra_headers=extra_headers,
        top_n=top_n,
        enabled=enabled,
    )


def resolve_rerank(*, catalog: Mapping[str, Any] | None = None, require_enabled: bool = True) -> RerankResolution:
    """Resolve only an explicitly active and enabled rerank reference.

    Missing service/default/model is a normal disabled state for query paths;
    callers translate ``RerankConfigError.code`` into a safe degraded reason.
    """
    if catalog is None:
        catalog = get_model_catalog_service().load()
    service, profile, model = _service_and_active(catalog, require_enabled=require_enabled)
    return _resolution(service, profile, model, enabled=service.get("enabled") is True)


def resolve_rerank_profile(
    catalog: Mapping[str, Any],
    *,
    profile_id: str,
    model_id: str,
) -> RerankResolution:
    """Resolve a profile/model for the explicit settings test button.

    This does not require ``enabled`` and never persists anything; the caller
    must still have passed an explicit user action.
    """
    services = catalog.get("services") if isinstance(catalog.get("services"), Mapping) else {}
    service = services.get(RERANK_SERVICE) if isinstance(services, Mapping) else None
    if not isinstance(service, Mapping):
        raise RerankConfigError("not_configured")
    raw_profiles = service.get("profiles")
    profiles = [row for row in raw_profiles if isinstance(row, Mapping)] if isinstance(raw_profiles, list) else []
    profile = next((row for row in profiles if row.get("id") == profile_id), None)
    if profile is None:
        raise RerankConfigError("profile_not_found")
    raw_models = profile.get("models")
    models = [row for row in raw_models if isinstance(row, Mapping)] if isinstance(raw_models, list) else []
    model = next((row for row in models if row.get("id") == model_id), None)
    if model is None:
        raise RerankConfigError("model_not_found")
    return _resolution(service, profile, model, enabled=service.get("enabled") is True)


__all__ = [
    "MAX_CANDIDATES",
    "MAX_DEADLINE_MS",
    "MAX_INPUT_TOKENS",
    "MAX_PER_CANDIDATE_TOKENS",
    "MAX_RETRIES",
    "RERANK_PROTOCOLS",
    "RERANK_SERVICE",
    "RerankConfigError",
    "RerankResolution",
    "resolve_rerank",
    "resolve_rerank_profile",
]
