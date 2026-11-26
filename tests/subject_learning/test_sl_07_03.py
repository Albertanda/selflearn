from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import settings as settings_router
from deeptutor.services.config.model_catalog import ModelCatalogService


@contextmanager
def _server():
    calls: list[dict] = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            calls.append(body)
            payload = json.dumps({
                "results": [{"index": 0, "relevance_score": 0.9}, {"index": 1, "relevance_score": 0.1}]
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/rerank", calls
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _catalog(endpoint: str, *, enabled: bool = False) -> dict:
    return {
        "version": 1,
        "services": {
            "rerank": {
                "enabled": enabled,
                "active_profile_id": "rp",
                "active_model_id": "rm",
                "profiles": [{
                    "id": "rp",
                    "name": "Local test gateway",
                    "binding": "jina_v1",
                    "base_url": endpoint,
                    "api_key": "sk-local",
                    "extra_headers": {},
                    "models": [{"id": "rm", "name": "Local", "model": "synthetic-reranker"}],
                }],
            }
        },
    }


def test_default_models_exposes_rerank_without_enabling_or_defaulting(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(_catalog("http://127.0.0.1:9/rerank", enabled=False)), encoding="utf-8")
    before = path.read_bytes()
    catalog = ModelCatalogService(path=path).load()
    payload = settings_router._default_models_payload(catalog)
    assert "rerank" in payload["defaults"]
    # A saved reference is visible to the default editor, but it does not turn
    # the optional service on. Fresh catalogs have no reference at all.
    assert payload["defaults"]["rerank"] == {"profile_id": "rp", "model_id": "rm"}
    assert catalog["services"]["rerank"]["enabled"] is False
    assert payload["services"]["rerank"]["profiles"][0]["profile_id"] == "rp"
    assert payload["services"]["rerank"]["profiles"][0]["provider_label"] == "Jina Rerank v1"
    assert path.read_bytes() == before


def test_explicit_test_endpoint_sends_only_synthetic_text_and_saves_nothing(tmp_path: Path, monkeypatch):
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(_catalog("http://127.0.0.1:9/rerank", enabled=False)), encoding="utf-8")
    with _server() as (endpoint, calls):
        catalog = _catalog(endpoint, enabled=False)
        path.write_text(json.dumps(catalog), encoding="utf-8")
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        service = ModelCatalogService(path=path)
        monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
        monkeypatch.setattr(
            settings_router,
            "get_current_user",
            lambda: SimpleNamespace(is_admin=True),
        )
        payload = settings_router.RerankTestPayload(
            profile_id="rp", model_id="rm", catalog=settings_router.redact_catalog_secrets(catalog)
        )
        result = asyncio.run(settings_router.test_rerank_profile(payload))
    assert result["status"] == "ok"
    assert result["sent_calls"] == 1
    assert result["items"][0]["candidate_id"] == "probe-0"
    assert len(calls) == 1
    documents = calls[0]["documents"]
    assert len(documents) == 3
    assert all(len(text) < 100 for text in documents)
    assert "current" not in " ".join(documents).lower()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert "sk-local" not in json.dumps(result)


def test_disabled_profile_can_be_tested_but_query_remains_disabled(tmp_path: Path):
    path = tmp_path / "model_catalog.json"
    path.write_text(json.dumps(_catalog("http://127.0.0.1:9/rerank", enabled=False)), encoding="utf-8")
    service = ModelCatalogService(path=path)
    projected = service.load()
    assert projected["services"]["rerank"]["enabled"] is False
    assert path.read_text(encoding="utf-8").find('"enabled": false') >= 0


def test_http_test_endpoint_requires_admin_and_returns_safe_diagnostics(tmp_path: Path, monkeypatch):
    path = tmp_path / "model_catalog.json"
    with _server() as (endpoint, calls):
        catalog = _catalog(endpoint, enabled=True)
        path.write_text(json.dumps(catalog), encoding="utf-8")
        service = ModelCatalogService(path=path)
        monkeypatch.setattr(settings_router, "get_model_catalog_service", lambda: service)
        monkeypatch.setattr(
            settings_router,
            "get_current_user",
            lambda: SimpleNamespace(is_admin=True),
        )
        app = FastAPI()
        app.include_router(settings_router.router, prefix="/api/v1/settings")
        response = TestClient(app).post(
            "/api/v1/settings/rerank/test",
            json={
                "catalog": settings_router.redact_catalog_secrets(catalog),
                "profile_id": "rp",
                "model_id": "rm",
            },
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["sent_calls"] == 1
    assert "sk-local" not in response.text
    assert len(calls) == 1


def test_http_test_endpoint_rejects_non_admin(monkeypatch):
    app = FastAPI()
    app.include_router(settings_router.router, prefix="/api/v1/settings")
    monkeypatch.setattr(
        settings_router,
        "get_current_user",
        lambda: SimpleNamespace(is_admin=False),
    )
    response = TestClient(app).post(
        "/api/v1/settings/rerank/test",
        json={"profile_id": "rp", "model_id": "rm"},
    )
    assert response.status_code == 403
