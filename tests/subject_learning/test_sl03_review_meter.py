"""Exercise exact retry accounting, file units and list projections offline."""
import asyncio

import httpx
import pytest

from deeptutor.services.embedding.adapters import EmbeddingRequest
from deeptutor.services.embedding.adapters.openai_compatible import OpenAICompatibleEmbeddingAdapter
from deeptutor.services.embedding.metering import post_parser_file, request_meter_scope
from deeptutor.subjects import material_reader, workbench_indexing
from deeptutor.subjects.learning import budget_ledger, initial_publication
from deeptutor.subjects.learning.processing_meter import ProcessingMeter
from tests.phase1 import helpers


@pytest.fixture
def meter_subject(tmp_path):
    with helpers.isolated_runtime(tmp_path) as root:
        yield helpers.make_subject(root, "meter acceptance")


def test_embedding_actual_http_retries_obey_durable_limit(monkeypatch, meter_subject):
    meter = ProcessingMeter(meter_subject.subject_id, "review-http", lambda: False)
    meter.ledger = budget_ledger.open_for_job(meter.subject_id, meter.job_id,
                                             default_calls=2)
    transport_calls = []
    async def post(self, url, **kwargs):
        transport_calls.append(1)
        return httpx.Response(429, json={"error": "limit"}, request=httpx.Request("POST", url))
    async def sleep(_): pass
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    adapter = OpenAICompatibleEmbeddingAdapter({"base_url": "http://127.0.0.1:9/embeddings", "model": "fake", "api_key": "fake"})
    with request_meter_scope(meter):
        with pytest.raises(budget_ledger.BudgetError):
            asyncio.run(adapter.embed(EmbeddingRequest(texts=["a"], model="fake")))
    assert len(transport_calls) == 2
    summary = meter.finish("failed")
    assert summary["wire_calls"] == 2
    assert summary["actual_input_tokens"] is None
    assert summary["stop_reason"]["code"] == "wire_calls_exhausted"
    assert workbench_indexing._failure_code(exc=budget_ledger.BudgetError("x", "x"))[0] == "workbench_budget_exhausted"


def test_reported_embedding_usage_and_unknown_parser_file_keep_units(meter_subject):
    meter = ProcessingMeter(meter_subject.subject_id, "review-units", lambda: False)
    with meter.attempt({"model": "fake", "input": ["one", "two"]}, kind="embedding") as attempt:
        attempt.mark_sent()
        attempt.settle({"usage": {"prompt_tokens": 7, "total_tokens": 7}})
    class ParserClient:
        def post(self, url, **kwargs):
            return httpx.Response(200, json={"data": "ok"})
    with request_meter_scope(meter):
        post_parser_file(ParserClient(), "/files")
    summary = meter.finish("completed")
    assert summary["wire_calls"] == 2
    assert summary["actual_input_tokens"] == 7
    assert summary["actual_output_tokens"] is None
    assert summary["unknown_usage_attempts"] >= 1
    assert summary["attempts"][0]["units"] == 2
    assert summary["attempts"][1]["units"] == 1
    assert summary["attempts"][1]["reserved_input_tokens"] == 0
    assert summary["attempts"][1]["provider_profile_id"] == "file"


def test_material_list_reuses_index_proof_and_reads_one_publication(monkeypatch):
    rows = [{"material_id": f"m{i}", "kb_name": "one-kb", "subject_id": "s"} for i in range(1000)]
    monkeypatch.setattr(material_reader.material_catalog, "effective_materials", lambda *a, **kw: (rows, "revision", False))
    monkeypatch.setattr(material_reader.material_catalog, "public_material", dict)
    monkeypatch.setattr(material_reader.material_presentation, "read_meta", lambda *a: {})
    monkeypatch.setattr(material_reader.material_presentation, "project", lambda *a, **kw: {"presentations": {r["material_id"]: {"ok": True} for r in rows}})
    checks = []
    monkeypatch.setattr(material_reader, "_index_state", lambda row: checks.append(row["kb_name"]) or "indexed")
    views, _ = material_reader.list_materials("s")
    assert len(views) == 1000 and checks == ["one-kb"]
    reads = []
    artifact = {"generation": {"generation_id": "g"}, "pointer_revision": "rev",
                "publication": {"materials": {r["material_id"]: {"text_revision": "text", "material_revision": None, "source_sha256": None} for r in rows}}}
    monkeypatch.setattr(initial_publication, "read_generation_artifact", lambda *a: reads.append(1) or artifact)
    monkeypatch.setattr(initial_publication.material_text, "current_text_identity", lambda *a, **kw: {"status": "available", "text_revision": "text"})
    result = initial_publication.read_publications("s", ["m0", "m100", "missing"])
    assert reads == [1] and result["missing"] is None
    assert result["m0"]["current"] is True
    assert set(result) == {"m0", "m100", "missing"}
