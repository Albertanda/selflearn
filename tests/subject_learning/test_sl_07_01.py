from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from deeptutor.services.config.custom_providers import custom_provider_capabilities
from deeptutor.services.config.model_catalog import (
    CATALOG_SECRET_MASK,
    ModelCatalogService,
    catalog_revision,
    redact_catalog_secrets,
    restore_catalog_secrets,
)
from deeptutor.services.rerank.config import (
    RerankConfigError,
    resolve_rerank,
    resolve_rerank_profile,
)


def _rerank_catalog(*, enabled: bool = False) -> dict:
    return {
        "version": 1,
        "services": {
            "rerank": {
                "enabled": enabled,
                "active_profile_id": "rp",
                "active_model_id": "rm",
                "profiles": [
                    {
                        "id": "rp",
                        "name": "Local gateway",
                        "binding": "jina_v1",
                        "base_url": "http://127.0.0.1:9/v1/rerank",
                        "api_key": "sk-local-test",
                        "api_version": "",
                        "extra_headers": {"X-Tenant": "test"},
                        "models": [{"id": "rm", "name": "Jina small", "model": "jina-reranker-v2"}],
                    }
                ],
            }
        },
    }


def test_existing_catalog_is_projected_read_only_and_rerank_stays_disabled(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    original = {
        "version": 1,
        "services": {
            "llm": {
                "active_profile_id": "lp",
                "active_model_id": "lm",
                "profiles": [{"id": "lp", "name": "LLM", "binding": "openai", "models": [{"id": "lm", "model": "old"}]}],
            }
        },
    }
    path.write_text(json.dumps(original, indent=2), encoding="utf-8")
    before = path.read_bytes()
    before_hash = hashlib.sha256(before).hexdigest()

    service = ModelCatalogService(path=path)
    first = service.load()
    second = service.load()

    assert path.read_bytes() == before
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before_hash
    assert catalog_revision(first) == catalog_revision(second)
    assert first["services"]["rerank"] == {
        "enabled": False,
        "active_profile_id": None,
        "active_model_id": None,
        "profiles": [],
    }
    with pytest.raises(RerankConfigError) as exc:
        resolve_rerank(catalog=first)
    assert exc.value.code == "disabled"


def test_corrupt_catalog_is_not_turned_into_an_empty_saved_catalog(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    path.write_text("{not-json", encoding="utf-8")
    catalog = ModelCatalogService(path=path).load()
    assert path.read_text(encoding="utf-8") == "{not-json"
    assert catalog["services"]["rerank"]["enabled"] is False


def test_active_reference_does_not_imply_enabled_and_profile_test_is_separate():
    catalog = _rerank_catalog(enabled=False)
    with pytest.raises(RerankConfigError) as exc:
        resolve_rerank(catalog=catalog)
    assert exc.value.code == "disabled"
    profile = resolve_rerank_profile(catalog, profile_id="rp", model_id="rm")
    assert profile.enabled is False
    assert profile.protocol == "jina_v1"
    assert profile.model_name == "jina-reranker-v2"
    assert profile.api_key == "sk-local-test"
    assert profile.top_n is None


def test_enabled_projection_and_explicit_save_preserve_masked_secret(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(_rerank_catalog(enabled=True)), encoding="utf-8")
    service = ModelCatalogService(path=path)
    projected = service.load()
    assert projected["services"]["rerank"]["enabled"] is True
    assert resolve_rerank(catalog=projected).profile_id == "rp"

    redacted = redact_catalog_secrets(projected)
    profile = redacted["services"]["rerank"]["profiles"][0]
    assert profile["api_key"] == CATALOG_SECRET_MASK
    restored = restore_catalog_secrets(redacted, projected)
    assert restored["services"]["rerank"]["profiles"][0]["api_key"] == "sk-local-test"

    edited = deepcopy(redacted)
    edited["services"]["rerank"]["profiles"][0]["name"] = "Renamed gateway"
    saved = service.save(restore_catalog_secrets(edited, projected))
    assert saved["services"]["rerank"]["profiles"][0]["api_key"] == "sk-local-test"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["services"]["rerank"]["profiles"][0]["api_key"] == "sk-local-test"
    assert on_disk["services"]["rerank"]["profiles"][0]["name"] == "Renamed gateway"


def test_rerank_defaults_are_projected_and_custom_protocols_are_explicit():
    catalog = _rerank_catalog(enabled=False)
    caps = custom_provider_capabilities()
    assert "rerank" in caps["protocols"]
    assert [item["value"] for item in caps["protocols"]["rerank"]] == ["jina_v1", "cohere_v2"]
    assert resolve_rerank_profile(catalog, profile_id="rp", model_id="rm").endpoint.endswith("/rerank")


def test_missing_file_read_does_not_create_catalog(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    catalog = ModelCatalogService(path=path).load()
    assert not path.exists()
    assert "rerank" in catalog["services"]
    assert catalog["services"]["rerank"]["enabled"] is False
