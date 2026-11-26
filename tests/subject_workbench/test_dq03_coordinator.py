"""Coordinator regressions at the boundaries between review evidence, text and preview."""

import asyncio
import hashlib
import uuid

import pytest
from PIL import Image
from deeptutor.subjects import document_quality_adoption as adoption
from deeptutor.subjects import document_quality_jobs as jobs, document_visual, material_text
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_dq02_jobs import _setup, _make_job, _vision, _verifier


def test_page_and_crop_preserve_order_and_geometry():
    blocks = [
        {"id": f"b{i}", "page": page, "text": text}
        for i, (page, text) in enumerate(
            [(1, "before"), (2, "title"), (2, "other condition"), (3, "after")]
        )
    ]
    chosen = {
        "source_ref": {"material_id": "m", "unit_kind": "page", "physical_number": 2},
        "region_id": "r",
        "scope": "region",
    }
    out = adoption._adopt_blocks(blocks, chosen, "  x_i")
    assert [(b["page"], b["text"]) for b in out] == [
        (1, "before"),
        (2, "title"),
        (2, "other condition"),
        (2, "  x_i"),
        (3, "after"),
    ]
    assert len(adoption._adopt_blocks(out, chosen, "  x_j")) == 5
    chosen["scope"] = "full_page"
    assert [b["text"] for b in adoption._adopt_blocks(out, chosen, "full")] == [
        "before",
        "full",
        "after",
    ]


def test_raster_region_is_real_pixels(tmp_path):
    path = tmp_path / "table.png"
    with Image.new("RGB", (200, 100), "white") as image:
        image.paste("black", (100, 0, 200, 100))
        image.save(path)
    from io import BytesIO

    for box, color in [([0, 0, 0.5, 1], (255, 255, 255)), ([0.5, 0, 1, 1], (0, 0, 0))]:
        evidence = document_visual.render_region_evidence(path, page=1, bbox=box)
        with Image.open(BytesIO(evidence["image_bytes"])) as crop:
            assert crop.size == (100, 100) and crop.convert("RGB").getpixel((50, 50)) == color
        assert evidence["source_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(WorkbenchError):
        document_visual.render_region_evidence(path, page=2)


def test_material_retries_scope_rollback_and_intervening_edit(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid = wb_subject.subject_id
    mid, record, document, identity = _setup(wb_client, wb_subject, no_worker, monkeypatch)
    job, plan, _ = _make_job(wb_subject, mid, record, document, identity)
    done = asyncio.run(
        jobs.run_job(sid, job["job_id"], vision=_vision([]), verifier=_verifier(plan["plan_id"]))
    )
    candidate = done["quality_review"]["candidates"][0]
    cid = candidate["candidate_id"]
    base = {
        "expected_material_revision": record["revision"],
        "expected_text_revision": identity["text_revision"],
    }
    imported = adoption.import_material_candidates(
        sid,
        mid,
        **base,
        request_id=str(uuid.uuid4()),
        quality_job_id=job["job_id"],
        expected_job_revision=done["revision"],
        candidate_ids=[cid],
    )
    assert imported["quality_review"]["candidates"][0]["candidate_id"] == cid
    args = dict(**base, request_id=str(uuid.uuid4()), candidate_id=cid, action="select")
    with monkeypatch.context() as faults:
        faults.setattr(
            adoption,
            "_write_material_state",
            lambda *a: (_ for _ in ()).throw(OSError("interrupted write")),
        )
        with pytest.raises(OSError):
            adoption.select_material_candidate(sid, mid, **args)
    assert (
        material_text.current_text_identity(sid, mid)["text_revision"]
        == base["expected_text_revision"]
    )
    selected = adoption.select_material_candidate(sid, mid, **args)
    assert selected == adoption.select_material_candidate(sid, mid, **args)
    assert selected["quality_review"]["candidates"][0]["adopted"]
    effective = material_text.resolve_material_text(sid, mid)
    assert any(b["page"] == 1 and b["mapping"] == "quality_region" for b in effective["blocks"])
    candidate = selected["quality_review"]["candidates"][0]
    confirm = dict(
        **base,
        request_id=str(uuid.uuid4()),
        candidate_id=cid,
        text_hash=candidate["raw_text_sha256"],
        assessment_id=candidate["quality_assessment"]["assessment_id"],
        image_hash=candidate["image_crop_hash"],
        region_ids=[candidate["region_id"]],
    )
    with pytest.raises(WorkbenchError):
        adoption.confirm_material_quality(sid, mid, **confirm)
    confirm["expected_text_revision"] = selected["text_revision"]
    with pytest.raises(WorkbenchError):
        adoption.confirm_material_quality(sid, mid, **{**confirm, "region_ids": ["not-this-image"]})
    confirm.update(
        correction={"region_id": candidate["region_id"], "required": False},
        reason="The margin contains an ornament",
    )
    result = adoption.confirm_material_quality(sid, mid, **confirm)
    assert result["quality_review"]["confirmations"][cid]["correction"]["required"] is False
    assert result == adoption.confirm_material_quality(sid, mid, **confirm)
    edit = material_text.save_material_text(
        sid,
        mid,
        request_id=str(uuid.uuid4()),
        expected_text_revision=effective["text_revision"],
        expected_material_revision=record["revision"],
        base_signature=effective["effective_text_signature"],
        blocks=[{"text": "Independent later edit"}],
    )
    with pytest.raises(WorkbenchError):
        adoption.select_material_candidate(
            sid,
            mid,
            **{**base, "expected_text_revision": edit["text_revision"]},
            request_id=str(uuid.uuid4()),
            action="revoke",
        )
    assert [b["text"] for b in material_text.resolve_material_text(sid, mid)["blocks"]] == [
        "Independent later edit"
    ]


def test_scoped_pair_region_binds_exact_segment_and_artifact(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_dq03_selection import _quality_candidate
    from deeptutor.subjects import document_quality_routing, document_fusion

    sid = wb_subject.subject_id
    doc, result, _, _ = _quality_candidate(wb_client, wb_subject, monkeypatch)
    seg = result["units"][0]["segments"][0]
    ref = next(s for s in seg["sources"] if s["unit_kind"] == "page")
    args = {
        "expected_fusion_revision": result["fusion_revision"],
        "expected_document_revision": result["document_revision"],
        "expected_alignment_revision": result["alignment_revision"],
        "mode": "all_problems",
        "regions": [
            {
                "source_unit_id": ref["unit_id"],
                "segment_id": seg["segment_id"],
                "bbox": [0.2, 0.2, 0.7, 0.7],
            }
        ],
    }
    plan = document_quality_routing.fusion_review_plan(sid, doc["document_id"], **args)
    targets = [t for t in plan["targets"] if t["user_region"]]
    assert len(targets) == 1 and targets[0]["segment_id"] == seg["segment_id"]
    job = jobs.create_job(
        sid,
        request_id=str(uuid.uuid4()),
        owner="pair",
        owner_id=doc["document_id"],
        plan_id=plan["plan_id"],
        plan_request=args,
        target_ids=[targets[0]["target_id"]],
    )["job"]
    done = asyncio.run(
        jobs.run_job(sid, job["job_id"], vision=_vision([]), verifier=_verifier(plan["plan_id"]))
    )
    c = done["quality_review"]["candidates"][0]
    res = adoption.import_pair_candidates(
        sid,
        doc["document_id"],
        **{k: v for k, v in args.items() if k.startswith("expected_")},
        request_id=str(uuid.uuid4()),
        quality_job_id=job["job_id"],
        expected_job_revision=done["revision"],
        candidate_ids=[c["candidate_id"]],
    )
    stored = document_fusion.read_state(sid)["documents"][doc["document_id"]]
    imported = next(
        row
        for u in stored["units"]
        for s in u["segments"]
        for row in s["candidates"]
        if row["candidate_id"] == c["candidate_id"]
    )
    assert imported["quality_scope"] == "region" and imported["quality_assessment"][
        "coverage_state"
    ] in {"suspected_gap", "definite_gap"}
    assert (
        stored["quality_imports"][job["job_id"]]["candidates"][0]["candidate_id"]
        == c["candidate_id"]
    )
