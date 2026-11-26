import asyncio
import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from deeptutor.api.routers import settings
from deeptutor.services.config.model_catalog import (
    InvalidCatalogError,
    ModelCatalogService,
    redact_catalog_secrets,
)


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", b'{"services": []}', b'{"services": {"rerank": {"profiles": [null]}}}'])
def test_invalid_catalog_never_overwritten_by_read_or_unrelated_update(tmp_path, raw):
    path = tmp_path / "catalog.json"
    path.write_bytes(raw)
    service = ModelCatalogService(path)
    assert service.load()["services"]["rerank"]["enabled"] is False
    service.ensure()
    with pytest.raises(InvalidCatalogError):
        service.update_checked(None, lambda catalog: catalog)
    with pytest.raises(InvalidCatalogError):
        service.apply()
    with pytest.raises(InvalidCatalogError):
        service.save(service.load())
    assert path.read_bytes() == raw


def test_non_boolean_enabled_cannot_enable_rerank(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"services": {"rerank": {"enabled": "false"}}}))
    assert ModelCatalogService(path).load()["services"]["rerank"]["enabled"] is False


def test_synthetic_probe_does_not_send_saved_masked_credential_to_changed_origin(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    catalog = {"services": {"rerank": {"profiles": [{"id": "p", "binding": "jina_v1", "base_url": "https://old.example/rerank", "api_key": "secret", "models": [{"id": "m", "model": "x"}]}]}}}
    path.write_text(json.dumps(catalog))
    service = ModelCatalogService(path)
    draft = redact_catalog_secrets(service.load())
    draft["services"]["rerank"]["profiles"][0]["base_url"] = "https://new.example/rerank"
    monkeypatch.setattr(settings, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings, "get_current_user", lambda: SimpleNamespace(is_admin=True))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(settings.test_rerank_profile(settings.RerankTestPayload(catalog=draft, profile_id="p", model_id="m")))
    assert exc.value.status_code == 409


def test_older_catalog_save_preserves_omitted_rerank(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    catalog = {"services": {"rerank": {"enabled": True, "active_profile_id": "p", "active_model_id": "m", "profiles": [{"id": "p", "binding": "jina_v1", "base_url": "https://old.example/rerank", "api_key": "secret", "models": [{"id": "m", "model": "x"}]}]}}}
    path.write_text(json.dumps(catalog))
    service = ModelCatalogService(path)
    draft = redact_catalog_secrets(service.load())
    del draft["services"]["rerank"]
    monkeypatch.setattr(settings, "get_model_catalog_service", lambda: service)
    monkeypatch.setattr(settings, "get_current_user", lambda: SimpleNamespace(is_admin=True))
    monkeypatch.setattr(settings, "_invalidate_runtime_caches", lambda: None)
    asyncio.run(settings.update_catalog(settings.CatalogPayload(catalog=draft)))
    rerank = service.load()["services"]["rerank"]
    assert rerank["enabled"] is True
    assert rerank["active_model_id"] == "m"
    assert rerank["profiles"][0]["api_key"] == "secret"
