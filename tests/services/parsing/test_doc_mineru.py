"""DOC-R1 D1-04: cloud PPTX capability and frozen per-call config."""

from __future__ import annotations

import io
import json
from pathlib import Path
import zipfile

import pytest

from deeptutor.services.parsing import cache
import deeptutor.services.parsing.engines.mineru.cloud as cloud_mod
from deeptutor.services.parsing.engines.mineru.config import MinerUConfig
import deeptutor.services.parsing.engines.mineru.engine as engine_mod
from deeptutor.services.parsing.engines.mineru.engine import MinerUParser
import deeptutor.services.parsing.service as svc_mod
from deeptutor.services.parsing.service import ParseService
from deeptutor.services.parsing.types import ParserError
from tests.services.parsing.test_parse_service import _FakeParser


def _zip_bytes(name: str = "deck") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{name}.md", "# cloud pptx")
        archive.writestr(
            f"{name}_content_list.json",
            '[{"type":"text","text":"slide","slide_idx":0}]',
        )
    return buffer.getvalue()


class _Response:
    def __init__(self, payload: dict | None = None, content: bytes = b"") -> None:
        self._payload = payload or {}
        self.content = content
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


def _cloud_http(monkeypatch: pytest.MonkeyPatch, *, file_name: str) -> dict:
    calls: dict = {"post": [], "put": [], "get": [], "uploads": 0}

    class _Client:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, path, json=None, timeout=None):
            calls["post"].append({"path": path, "json": json, "timeout": timeout})
            return _Response(
                {
                    "code": 0,
                    "data": {
                        "batch_id": "batch-1",
                        "file_urls": ["https://upload.invalid/signed"],
                    },
                }
            )

        def get(self, path, timeout=None):
            calls["get"].append({"path": path, "timeout": timeout})
            return _Response(
                {
                    "code": 0,
                    "data": {
                        "extract_result": [
                            {
                                "file_name": file_name,
                                "state": "done",
                                "full_zip_url": "https://download.invalid/result.zip",
                            }
                        ]
                    },
                }
            )

    def _put(url, content=None, timeout=None):
        calls["uploads"] += 1
        calls["put"].append({"url": url, "content": content, "timeout": timeout})
        return _Response()

    def _get(url, timeout=None, follow_redirects=None):
        calls["get"].append({"url": url, "timeout": timeout})
        return _Response(content=_zip_bytes(Path(file_name).stem))

    monkeypatch.setattr(cloud_mod.httpx, "Client", _Client)
    monkeypatch.setattr(cloud_mod.httpx, "put", _put)
    monkeypatch.setattr(cloud_mod.httpx, "get", _get)
    return calls


def test_cloud_formats_differ_from_local_without_running_anything() -> None:
    parser = MinerUParser()
    cloud = parser.supported_formats_for(MinerUConfig(mode="cloud"))
    local = parser.supported_formats_for(MinerUConfig(mode="local"))
    assert cloud == frozenset({".pdf", ".pptx"})
    assert local == frozenset({".pdf"})


def test_local_pptx_is_rejected_before_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []
    monkeypatch.setattr(
        "deeptutor.services.parsing.engines.mineru.backend.parse_pdf_to_workdir",
        lambda *args, **kwargs: called.append("cli"),
    )
    source = tmp_path / "deck.pptx"
    source.write_bytes(b"PK\x03\x04fake")
    workdir = tmp_path / "out"
    workdir.mkdir()
    with pytest.raises(ParserError, match="doesn't support"):
        MinerUParser().parse(
            source,
            workdir,
            config=MinerUConfig(mode="local"),
        )
    assert called == []


def test_cloud_submits_original_pptx_name_and_bytes_with_frozen_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "原始讲义.pptx"
    body = b"PK\x03\x04original-pptx-bytes"
    source.write_bytes(body)
    calls = _cloud_http(monkeypatch, file_name=source.name)
    output = tmp_path / "out"
    config = MinerUConfig(
        mode="cloud",
        api_token="token-not-logged",
        model_version="vlm",
        language="ch",
        enable_formula=True,
        enable_table=True,
        is_ocr=True,
    )

    from deeptutor.services.parsing.engines.mineru.backend import parse_pdf_to_workdir

    parse_pdf_to_workdir(source, output, config=config)

    post = calls["post"][0]["json"]
    assert post["files"][0]["name"] == source.name
    assert post["files"][0]["is_ocr"] is True
    assert post["model_version"] == "vlm"
    assert post["enable_formula"] is True
    assert post["enable_table"] is True
    assert post["language"] == "ch"
    assert calls["put"][0]["content"] == body
    assert calls["uploads"] == 1
    assert (output / source.stem).is_dir()


def test_frozen_engine_request_controls_cloud_body_and_cache_split(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "deck.pptx"
    source.write_bytes(b"PK\x03\x04bytes")
    calls = _cloud_http(monkeypatch, file_name=source.name)
    base = MinerUConfig(
        mode="cloud",
        api_token="token",
        api_base_url="https://mineru.invalid",
        model_version="pipeline",
        language="auto",
        is_ocr=False,
    )
    monkeypatch.setattr(engine_mod, "resolve_mineru_config_readonly", lambda: base)

    first = {
        "engine": "mineru",
        "backend_mode": "cloud",
        "model_version": "vlm",
        "language": "ch",
        "is_ocr": True,
        "enable_formula": True,
        "enable_table": True,
        "parser_signature": "sig-frozen-1",
        "adapter_version": "doc-adapter-v1",
        "normalizer_version": "doc-normalize-v1",
        "quality_version": "doc-quality-v2",
    }
    second = {**first, "model_version": "pipeline", "is_ocr": False, "parser_signature": "sig-frozen-2"}
    from dataclasses import replace
    parser = engine_mod.MinerUParser()
    first["parser_signature"] = parser.signature(replace(base, model_version="vlm", language="ch", is_ocr=True)).hash()
    second["parser_signature"] = parser.signature(replace(base, model_version="pipeline", language="ch", is_ocr=False)).hash()
    service = ParseService(cache_root=tmp_path / "cache")
    one = service.parse(source, engine="mineru", config_override=first)
    two = service.parse(source, engine="mineru", config_override=second)

    assert len(calls["post"]) == 2
    assert calls["post"][0]["json"]["model_version"] == "vlm"
    assert calls["post"][0]["json"]["files"][0]["is_ocr"] is True
    assert calls["post"][1]["json"]["model_version"] == "pipeline"
    assert calls["post"][1]["json"]["files"][0]["is_ocr"] is False
    assert one.parser_signature != two.parser_signature
    manifest = json.loads((one.workdir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["backend_mode"] == "cloud"
    assert manifest["model_version"] == "vlm"
    # A replay with the same frozen request hits its own cache, not the other.
    service.parse(source, engine="mineru", config_override=first)
    assert len(calls["post"]) == 2


def test_capability_probe_reports_cloud_pptx_without_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = MinerUConfig(mode="cloud", api_token="token", api_base_url="https://mineru.invalid")
    monkeypatch.setattr(engine_mod, "resolve_mineru_config_readonly", lambda: base)
    monkeypatch.setattr(svc_mod.ParseService, "_active_engine_readonly", lambda self: "mineru")
    caps = ParseService(cache_root=tmp_path / "cache").document_capabilities()
    assert caps == {
        "available": True,
        "engine": "mineru",
        "backend_mode": "cloud",
        "formats": [".pdf", ".pptx"],
    }

    local = MinerUConfig(mode="local")
    monkeypatch.setattr(engine_mod, "resolve_mineru_config_readonly", lambda: local)
    local_caps = ParseService(cache_root=tmp_path / "cache").document_capabilities()
    assert local_caps["formats"] == [".pdf"]


def test_private_parse_channel_never_touches_global_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parser = _FakeParser()
    monkeypatch.setattr(svc_mod, "get_parser", lambda name: parser)
    source = tmp_path / "x.pdf"
    source.write_bytes(b"%PDF")
    cache_root = tmp_path / "cache"
    target = tmp_path / "private"
    parsed = ParseService(cache_root=cache_root).parse_into(
        source, target, engine="fake"
    )
    assert parsed.workdir == target
    assert (target / "manifest.json").is_file()
    assert cache.lookup(cache_root, parsed.source_hash, parsed.parser_signature) is None
    assert not cache_root.exists()
