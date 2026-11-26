from __future__ import annotations

import io
import json
import zipfile

import httpx
import pytest

from deeptutor.services.parsing.engines.deepseek import engine as ds
from deeptutor.services.parsing.service import ParseService
from deeptutor.services.parsing.types import ParserError


def response(*texts):
    return {
        "page_count": len(texts),
        "pages": [
            {"index": n, "text": text, "finish_reason": "stop"} for n, text in enumerate(texts)
        ],
    }


def test_plain_inequalities_and_layout_coordinates_preserved():
    data = response(
        "0<x<l; x_0", "<｜ref｜>equation<｜/ref｜><｜box｜>[[0,10,1000,900]]<｜/box｜> $l^2$"
    )
    rows = ds.result_blocks(data, expected=2, pptx=True)
    assert rows[0]["text"] == "0<x<l; x_0"
    assert rows[1]["slide_idx"] == 1
    assert rows[1]["bbox"] == [0, 0.01, 1, 0.9]
    assert rows[1]["type"] == "equation"


@pytest.mark.parametrize("change", ["count", "duplicate", "bool_index", "length", "control"])
def test_bad_response_cannot_be_published(change):
    data = response("a", "b")
    if change == "count":
        data["page_count"] = 1
    if change == "duplicate":
        data["pages"][1]["index"] = 0
    if change == "bool_index":
        data["pages"][0]["index"] = False
    if change == "length":
        data["pages"][0]["finish_reason"] = "length"
    if change == "control":
        data["pages"][0]["text"] = "\x08egin{cases}"
    with pytest.raises(ParserError):
        ds.result_blocks(data, expected=2, pptx=False)


def test_blank_pages_keep_their_positions():
    rows = ds.result_blocks(response("first", "", "third"), expected=3, pptx=False)
    assert [r["page_idx"] for r in rows] == [0, 1, 2]
    assert rows[1]["type"] == "page_quality"
    with pytest.raises(ParserError, match="页数"):
        ds.result_blocks(response("first", "third"), expected=3, pptx=False)


def test_hidden_slides_enabled_only_in_upload_copy(tmp_path):
    from pptx import Presentation

    presentation = Presentation()
    presentation.slides.add_slide(presentation.slide_layouts[6])
    hidden = presentation.slides.add_slide(presentation.slide_layouts[6])
    hidden._element.set("show", "0")
    source = tmp_path / "hidden.pptx"
    presentation.save(source)
    original = source.read_bytes()
    submitted, count = ds.prepare_upload(source)
    assert count == 2 and source.read_bytes() == original
    with zipfile.ZipFile(io.BytesIO(submitted)) as archive:
        assert b'show="1"' in archive.read("ppt/slides/slide2.xml")
        assert b'show="0"' not in archive.read("ppt/slides/slide2.xml")


def test_adapter_uses_export_api_and_caches_no_credentials(tmp_path, monkeypatch):
    config = ds.DeepSeekConfig(api_token="synthetic-secret")
    calls = []

    def respond(request):
        calls.append(request)
        assert str(request.url) == ds.ENDPOINT
        assert request.headers["authorization"] == "Bearer synthetic-secret"
        assert b"text_recognition" in request.content
        return httpx.Response(200, json=response("source text $x_0$"))

    factory = httpx.Client
    monkeypatch.setattr(
        ds.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond), **kw)
    )
    monkeypatch.setattr(ds.DeepSeekParser, "resolve_config", lambda self: config)
    source = tmp_path / "test.png"
    source.write_bytes(b"image-fixture")
    service = ParseService(tmp_path / "cache")
    first = service.parse(source, engine="deepseek")
    second = service.parse(source, engine="deepseek")
    assert first.markdown == second.markdown == "source text $x_0$"
    assert len(calls) == 1
    assert first.blocks[0]["page_idx"] == 0
    assert not any(
        b"synthetic-secret" in path.read_bytes()
        for path in first.workdir.rglob("*")
        if path.is_file()
    )
    assert (
        ds.DeepSeekParser().signature(config).hash()
        != ds.DeepSeekParser()
        .signature(ds.replace(config, purpose="rich_layout_recognition"))
        .hash()
    )


def test_http_200_error_is_failure_without_secret_leak(tmp_path, monkeypatch):
    factory = httpx.Client
    monkeypatch.setattr(
        ds.httpx,
        "Client",
        lambda **kw: factory(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json={"error": {"message": "synthetic-secret"}})
            ),
            **kw,
        ),
    )
    source = tmp_path / "test.png"
    source.write_bytes(b"image")
    with pytest.raises(ParserError) as error:
        ds.DeepSeekParser().parse(
            source, tmp_path / "out", config=ds.DeepSeekConfig("synthetic-secret")
        )
    assert "synthetic-secret" not in str(error.value)
    assert not (tmp_path / "out").exists()


def test_settings_keep_default_and_redact_deepseek_secret(tmp_path, monkeypatch):
    from deeptutor.api.routers import settings
    from deeptutor.services.config.runtime_settings import RuntimeSettingsService

    service = RuntimeSettingsService(tmp_path)
    service.save_document_parsing(
        {
            "engine": "text_only",
            "engines": {
                "deepseek": {"api_token": "synthetic-secret", "purpose": "rich_layout_recognition"}
            },
        }
    )
    monkeypatch.setattr(settings, "get_runtime_settings_service", lambda: service)
    value = settings._document_parsing_payload()
    assert value["engine"] == "text_only"
    assert value["deepseek"]["api_token_set"] is True
    assert "synthetic-secret" not in json.dumps(value)
    assert any(row["id"] == "deepseek" for row in value["available_engines"])
