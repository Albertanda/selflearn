"""Cross-stage visual review boundaries, using isolated synthetic documents."""

from copy import deepcopy
import uuid

import pytest

from deeptutor.subjects import document_recognition as doc
from deeptutor.subjects import document_visual as visual
from tests.subject_workbench.test_doc_r3_review import _edit
from tests.subject_workbench.test_doc_recognition import (
    _candidate,
    _create,
    _fake_parse,
    _run,
    _text_only_settings,
    _upload_one,
)
from tests.subject_workbench.test_doc_visual import (
    _create_visual,
    _fake_vision,
    _identity,
    _pdf_pages,
    _run_visual,
    _visual_candidate,
)
from tests.subject_workbench.test_doc_visual import (
    visual_catalog as visual_catalog,
)


@pytest.mark.parametrize("scenario", ["new", "legacy", "after_other_edit"])
def test_failed_region_edit_prefill_does_not_copy_entire_page(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog, scenario,
):
    _text_only_settings()
    mid = _upload_one(wb_client, wb_subject, name="partial.pdf", body=_pdf_pages(2))
    _fake_parse(monkeypatch, [
        dict(type="text", text="TOP", page_idx=0, bbox=[0, 0, 1, 0.4]),
        dict(type="text", text="REGION", page_idx=0, bbox=[0, 0.4, 1, 0.7]),
        dict(type="text", text="BOTTOM", page_idx=0, bbox=[0, 0.7, 1, 1]),
        dict(type="text", text="PAGE TWO", page_idx=1),
    ])
    base = _candidate(wb_subject, _run(wb_subject, _create(wb_subject, mid)["job"]["job_id"]))
    _fake_vision(monkeypatch, {2: "VISUAL TWO"})
    job = _run_visual(wb_subject, _create_visual(wb_subject, mid, base, targets=[
        dict(page=1, asset_id=None, bbox=[0, 0.4, 1, 0.7]),
        dict(page=2, asset_id=None, bbox=None),
    ])["job"]["job_id"])
    machine, provenance = _visual_candidate(wb_subject, job)
    assert provenance["targets"][0]["status"] == "failed"
    if scenario == "after_other_edit":
        identity, record = _identity(wb_subject, mid)
        edit_job = visual.create_visual_edit(
            wb_subject.subject_id, mid, machine["parse_revision"], request_id=str(uuid.uuid4()),
            expected_material_revision=record["revision"],
            expected_effective_text_signature=identity["effective_text_signature"],
            edits=[dict(page=2, text="VISUAL TWO")],
        )["job"]
        machine = doc.document_state.read_parse_revision(
            wb_subject.subject_id, mid, edit_job["document"]["candidate_parse_revision"])
    with monkeypatch.context() as patch:
        if scenario == "legacy":
            # Emulate an already sealed candidate from before this fix; read-time
            # compatibility must not rewrite its historical provenance.
            provenance["comparisons"] = [row for row in provenance["comparisons"] if row["page"] != 1]
            old = deepcopy(provenance)
            patch.setattr(doc.document_state, "read_visual_provenance", lambda *args, **kwargs: provenance)
        view = doc.candidate_view(wb_subject.subject_id, mid, machine["parse_revision"], cursor=None, limit=1)
    comparison = next((row for row in view["visual"]["comparisons"] if row["page"] == 1), None)
    assert comparison is not None, "Every editable target needs a complete, scope-correct prefill"
    assert comparison["candidate"] == "REGION"
    if scenario == "legacy":
        assert provenance == old
    edited = _edit(wb_subject, mid, machine, comparison["candidate"] + " CORRECTED")
    assert [b["text"] for b in edited["blocks"]] == ["TOP", "REGION CORRECTED", "BOTTOM", "VISUAL TWO"]


def test_human_revision_is_rechecked_for_new_formula_errors(
    wb_client, wb_subject, no_worker, monkeypatch, visual_catalog,
):
    from tests.subject_workbench.test_doc_r3_review import _machine
    mid, machine, _ = _machine(wb_client, wb_subject, monkeypatch)
    edited = _edit(wb_subject, mid, machine, r"$$\frac{1$$")
    assert any(row["code"] == "math_syntax_error" for row in edited["issues"])
