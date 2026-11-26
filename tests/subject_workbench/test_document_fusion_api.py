"""DL-04-06 API boundaries and explicit adoption."""

from __future__ import annotations

import json
import uuid

from deeptutor.subjects import document_fusion, material_text
from tests.subject_workbench.test_document_fusion_publication import _confirmed_and_built


def test_fusion_api_build_select_publish_and_provenance(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    got = wb_client.get(base + "/fusion")
    assert got.status_code == 200, got.text
    assert got.json()["available"] is True
    assert got.json()["publication"] is None

    selection = got.json()["units"][0]["segments"][0]["selection"]
    # Auto-equivalent is visible, but it is not human_verified.
    assert selection["user_confirmed"] is False
    chosen = got.json()["units"][0]["segments"][0]["candidates"][1]["candidate_id"]
    selected = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()),
        "expected_fusion_revision": got.json()["fusion_revision"],
        "expected_document_revision": got.json()["document_revision"],
        "expected_alignment_revision": got.json()["alignment_revision"],
        "logical_unit_id": got.json()["units"][0]["logical_unit_id"],
        "segment_id": got.json()["units"][0]["segments"][0]["segment_id"],
        "candidate_id": chosen,
    })
    assert selected.status_code == 200, selected.text
    assert selected.json()["units"][0]["segments"][0]["selection"]["user_confirmed"] is True

    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()),
        "expected_fusion_revision": selected.json()["fusion_revision"],
        "expected_document_revision": selected.json()["document_revision"],
        "expected_alignment_revision": selected.json()["alignment_revision"],
        "accept_partial": False,
    })
    assert published.status_code == 201, published.text
    body = published.json()
    effective = body["publication"]["effective_material_id"]
    read = wb_client.get(base + "/fusion").json()
    assert read["publication_current"] is True
    assert read["publication"]["effective_material_id"] == effective
    source_view = wb_client.get(base + "/sources").json()
    assert source_view["effective_material_id"] == effective
    assert source_view["fused"] is True
    provenance = wb_client.get(base + "/fusion/provenance")
    assert provenance.status_code == 200, provenance.text
    sidecar = provenance.json()["sidecar"]
    assert sidecar["derivation_kind"] == "paired_fusion"
    assert sidecar["segments"][0]["source_regions"]
    assert sidecar["segments"][0]["output_span"]["unit"] == "codepoint"
    # Publication must not auto-enqueue a retrieval or study index build.
    jobs = wb_client.get(f"/api/v1/subjects/{sid}/jobs?limit=100").json()["items"]
    assert not any(row.get("kind") in {"retrieval_index", "study_index"} and row.get("status") in {"queued", "running"}
                   for row in jobs)


def test_fusion_build_is_idempotent_and_get_does_not_write(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed = _confirmed_and_built(wb_client, wb_subject)[0:2]
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    before = wb_client.get(base + "/fusion").json()
    from deeptutor.subjects import store
    root = store.subject_dir(sid)
    snapshot = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != ".deeptutor.lock"}
    wb_client.get(base + "/fusion")
    after = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and p.name != ".deeptutor.lock"}
    assert snapshot == after
    assert before["fusion_revision"] == wb_client.get(base + "/fusion").json()["fusion_revision"]


def test_unpublished_draft_change_preserves_active_publication_and_index_choice(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    current = wb_client.get(base + "/fusion").json()
    segment = current["units"][0]["segments"][0]
    edited = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": current["fusion_revision"],
        "expected_document_revision": current["document_revision"],
        "expected_alignment_revision": current["alignment_revision"],
        "logical_unit_id": current["units"][0]["logical_unit_id"],
        "segment_id": segment["segment_id"], "text": "人工核对后的第一页正文",
    })
    assert edited.status_code == 200, edited.text
    current = edited.json()
    assert current["units"][0]["segments"][0]["selection"]["decision"] == "user_edited"
    assert current["units"][0]["segments"][0]["selection"]["user_confirmed"] is True
    published = wb_client.post(base + "/fusion/publish", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": current["fusion_revision"],
        "expected_document_revision": current["document_revision"],
        "expected_alignment_revision": current["alignment_revision"],
    })
    assert published.status_code == 201, published.text
    effective = published.json()["publication"]["effective_material_id"]
    sidecar = wb_client.get(base + "/fusion/provenance").json()["sidecar"]
    human = next(segment for segment in sidecar["segments"] if segment["decision"] == "user_edited")
    assert human["user_confirmed"] is True
    assert human["source_regions"]

    # A later draft edit is not yet published. Keep the active body buildable,
    # and prove that the new suggestion has not leaked into the loader.
    latest = wb_client.get(base + "/fusion").json()
    changed = wb_client.patch(base + "/fusion/selection", json={
        "request_id": str(uuid.uuid4()), "expected_fusion_revision": latest["fusion_revision"],
        "expected_document_revision": latest["document_revision"],
        "expected_alignment_revision": latest["alignment_revision"],
        "logical_unit_id": latest["units"][0]["logical_unit_id"],
        "segment_id": latest["units"][0]["segments"][0]["segment_id"],
        "text": "再次修改后的第一页正文",
    })
    assert changed.status_code == 200, changed.text
    detail = wb_client.get(base).json()
    assert detail["effective_material_id"] == effective
    assert detail["fused"] is True
    choices = wb_client.get(f"/api/v1/subjects/{sid}/index-build-choices").json()["items"]
    choice = next(row for row in choices if row.get("kind") == "document_pair")
    assert choice["build_material_id"] == effective
    assert choice["effective_material_id"] == effective
    assert "fusion_stale" not in choice["warnings"]
    from deeptutor.subjects import material_text, study_extract
    records = study_extract.material_records(sid, None)
    assert effective in {row["material_id"] for row in records}
    prepared = material_text.prepare_index_source(
        sid, detail["variants"][0].get("kb_name") or "textbook-kb", material_ids=[effective]
    )
    manifest = json.loads(prepared["manifest"].read_text(encoding="utf-8"))
    row = next(row for row in manifest["files"].values() if str(row.get("file_name") or "").startswith("pair_"))
    assert row["excluded"] is False and row["text"]
    assert "再次修改后的第一页正文" not in row["text"]
    assert "人工核对后的第一页正文" in row["text"]


def test_visual_job_is_explicit_and_get_never_adopts(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    document, confirmed, result = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{document['document_id']}"
    fusion = wb_client.get(base + "/fusion").json()
    segment = fusion["units"][0]["segments"][0]
    response = wb_client.post(base + "/fusion/visual-jobs", json={
        "request_id": str(uuid.uuid4()),
        "expected_fusion_revision": fusion["fusion_revision"],
        "expected_document_revision": fusion["document_revision"],
        "segment_ids": [segment["segment_id"]],
        "budget": {"version": 2, "mode": "limited", "max_wire_calls": 1,
                   "max_input_tokens": 20_000, "max_output_tokens": 4_096,
                   "max_single_output": 1_024, "max_concurrency": 1},
    })
    assert response.status_code == 202, response.text
    job = response.json()
    job_id = job["job_id"]
    current = wb_client.get(f"/api/v1/subjects/{sid}/document-fusion-jobs/{job_id}")
    assert current.status_code == 200, current.text
    assert current.json()["job_id"] == job_id
    # A visual job creates candidates only; it never publishes or indexes.
    read = wb_client.get(base + "/fusion").json()
    assert read["publication"] is None
    assert read["publication_current"] is False


def test_batch_is_atomic_sparse_and_replayable(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    doc, confirmed, _ = _confirmed_and_built(wb_client, wb_subject)
    base = f"/api/v1/subjects/{sid}/document-pairs/{doc['document_id']}"
    saved = wb_client.get(base + "/fusion").json()
    seg = saved["units"][0]["segments"][0]
    change = {"segment_id":seg["segment_id"], "logical_unit_id":seg["logical_unit_id"],
              "action":"edit", "text":"Human edition"}
    request = {"request_id":str(uuid.uuid4()), "changes":[change],
               **{"expected_" + k:saved[k] for k in ("fusion_revision","alignment_revision","document_revision")}}
    path = document_fusion.state_path(sid)
    initial = path.read_bytes()
    invalid = {**change, "segment_id":"outdated"}
    refused = wb_client.patch(base+"/fusion/selections", json={**request, "changes":[change, invalid]})
    assert refused.status_code >= 400 and "outdated" in refused.text
    assert path.read_bytes() == initial
    response = wb_client.patch(base+"/fusion/selections", json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["patches"]) == 1 and result["patches"][0]["selection"]["text"] == "Human edition"
    assert "quality_summary" not in result["summary"]
    assert "units" not in result and "candidates" not in result["patches"][0]
    committed = path.read_bytes()
    assert wb_client.patch(base+"/fusion/selections", json=request).json() == result
    assert wb_client.patch(base+"/fusion/selections", json={**request,"request_id":str(uuid.uuid4())}).status_code == 409
    assert path.read_bytes() == committed
    current = wb_client.get(base).json()
    pair_path = document_fusion.document_pairs.state_path(sid)
    before_plan = pair_path.read_bytes()
    preview = wb_client.post(base+"/alignment/plan",json={"request_id":str(uuid.uuid4()),
        "expected_revision":current["collection_revision"], "expected_document_revision":current["revision"],
        "expected_alignment_revision":saved["alignment_revision"]})
    assert preview.status_code == 200 and preview.json()["preview"] is True
    assert pair_path.read_bytes() == before_plan and path.read_bytes() == committed
    rebuilt = document_fusion.build_candidates(sid, doc["document_id"],request_id=str(uuid.uuid4()),
        expected_revision=current["collection_revision"], expected_document_revision=current["revision"],
        expected_alignment_revision=saved["alignment_revision"],expected_fusion_revision=result["fusion_revision"])
    assert rebuilt["units"][0]["segments"][0]["selection"]["text"] == "Human edition"

    revoked = wb_client.patch(base+"/fusion/selections",json={**request,"request_id":str(uuid.uuid4()),
        "expected_fusion_revision":rebuilt["fusion_revision"],"changes":[{
            "action":"revoke","segment_id":seg["segment_id"],"logical_unit_id":seg["logical_unit_id"]}]})
    assert revoked.status_code == 200, revoked.text
    after_rebuild = document_fusion.build_candidates(sid,doc["document_id"],request_id=str(uuid.uuid4()),
        expected_revision=current["collection_revision"],expected_document_revision=current["revision"],
        expected_alignment_revision=saved["alignment_revision"],expected_fusion_revision=revoked.json()["fusion_revision"])
    assert after_rebuild["units"][0]["segments"][0]["selection"] is None
