from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.config.model_catalog import ModelCatalogService
from deeptutor.services.rerank.config import RerankConfigError, resolve_rerank


def test_catalog_without_rerank_is_a_valid_minimal_install(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps({"version": 1, "services": {
        "llm": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "embedding": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "search": {"active_profile_id": None, "profiles": []},
        "tts": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "stt": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "imagegen": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "videogen": {"active_profile_id": None, "active_model_id": None, "profiles": []},
        "vision": {"active_profile_id": None, "active_model_id": None, "profiles": []},
    }}), encoding="utf-8")
    before = path.read_bytes()
    catalog = ModelCatalogService(path=path).load()
    assert "rerank" in catalog["services"]
    assert catalog["services"]["rerank"]["enabled"] is False
    with pytest.raises(RerankConfigError) as exc:
        resolve_rerank(catalog=catalog)
    assert exc.value.code == "disabled"
    assert path.read_bytes() == before


def test_new_sl08_product_paths_have_no_personal_paths_or_required_cloud_service():
    root = Path(__file__).resolve().parents[2]
    files = [
        root / "deeptutor/subjects/learning/migration.py",
        root / "scripts/migrate_subject_learning.py",
    ]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert "/home/" not in text
        assert "C:\\Users\\" not in text
        assert "openai.com" not in text.lower()
        assert "api_key" not in text.lower()
    assert "synthetic" in files[0].read_text(encoding="utf-8").lower()
