"""The optional export parser must work through the actual subject pipeline."""

import httpx

from deeptutor.services.config.runtime_settings import get_runtime_settings_service
from deeptutor.services.parsing.engines.deepseek import engine as ds
from deeptutor.subjects import material_catalog, material_reader, workbench_indexing, workbench_jobs
from tests.services.parsing.test_deepseek_engine import response
from tests.subject_workbench.test_source_preparation import _pdf_bytes, _upload


def test_deepseek_upload_prepares_current_preview_without_indexing(
    wb_client, wb_subject, monkeypatch
):
    get_runtime_settings_service().save_document_parsing(
        {
            "engine": "deepseek",
            "engines": {
                "deepseek": {
                    "api_token": "synthetic-secret",
                    "purpose": "text_recognition",
                }
            },
        }
    )
    calls = []
    factory = httpx.Client

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, json=response("Recognized course content $x_0^2$ and 0<x<1."))

    monkeypatch.setattr(
        ds.httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond), **kw)
    )
    row = _upload(wb_client, wb_subject, "native.pdf", _pdf_bytes(), "application/pdf", "textbook")
    jobs = workbench_jobs.list_job_records(wb_subject.subject_id)
    prepared = next(j for j in jobs if j["kind"] == "document_prepare")
    assert prepared["status"] == "completed", prepared
    assert not any(j["kind"] in {"retrieval_index", "study_index"} for j in jobs)
    assert calls == [ds.ENDPOINT]
    base = f"/api/v1/subjects/{wb_subject.subject_id}/materials/{row['material_id']}"
    preview = wb_client.get(base + "/document-preview")
    assert preview.status_code == 200, preview.text
    assert "Recognized course content" in preview.text
    assert preview.json()["preview_version"]
    parsed = material_reader.parsed_material(
        wb_subject.subject_id, row["material_id"], limit=30, cursor=None
    )
    assert parsed["status"] != "unavailable", parsed
    assert material_reader._desired_parse()["engine"] == "deepseek"
    # A publication invalidates retrieval but is not a failed index job.
    record = material_catalog.find_material(wb_subject.subject_id, row["material_id"])[0]
    workbench_indexing.invalidate_current_index(
        wb_subject.subject_id, record["kb_name"], reason="source_text_changed"
    )
    assert material_reader._index_state(record) == "not_indexed"
