"""DL-03-01 logical document pairs: identity, project and CAS rules."""

from __future__ import annotations

import io
import uuid

from pptx import Presentation
from pptx.util import Inches
import pymupdf

from deeptutor.subjects import material_catalog, store, uploads


def _pdf_bytes(pages: list[str]) -> bytes:
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def _pptx_bytes(slides: list[str], *, hidden: set[int] | None = None) -> bytes:
    presentation = Presentation()
    hidden = hidden or set()
    for index, text in enumerate(slides):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(1))
        box.text_frame.text = text
        if index + 1 in hidden:
            slide._element.set("show", "0")
    stream = io.BytesIO()
    presentation.save(stream)
    return stream.getvalue()


def _rev(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]


def _upload(client, subject, specs, kind="textbook"):
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", (name, body, mime)) for name, body, mime in specs],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": _rev(client, subject)},
    )
    assert response.status_code == 202, response.text
    return response.json()["materials"]


def _release(subject, kb_name="textbook-kb"):
    uploads.reset_registry_for_tests()
    try:
        uploads.clear_reservation(store.subject_dir(subject.subject_id) / "knowledge_bases" / kb_name)
    except Exception:
        pass


def _materials(client, subject):
    return client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]


def _pair(client, subject, pdf_id, pptx_id, *, primary=None, relationship="same_content", request_id=None):
    return client.post(
        f"/api/v1/subjects/{subject.subject_id}/document-pairs",
        json={
            "request_id": request_id or str(uuid.uuid4()),
            "expected_revision": client.get(
                f"/api/v1/subjects/{subject.subject_id}/document-pairs"
            ).json()["revision"],
            "pdf_material_id": pdf_id,
            "pptx_material_id": pptx_id,
            "primary_material_id": primary or pdf_id,
            "relationship": relationship,
        },
    )


def _seed(client, subject, *, pages=("PDF PAGE ONE", "PDF PAGE TWO"), slides=("PPTX SLIDE ONE", "PPTX SLIDE TWO")):
    rows = _upload(
        client,
        subject,
        [
            ("lecture.pdf", _pdf_bytes(list(pages)), "application/pdf"),
            ("lecture.pptx", _pptx_bytes(list(slides)), "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
        ],
    )
    by_name = {row["filename"]: row for row in _materials(client, subject)}
    _release(subject)
    return by_name["lecture.pdf"], by_name["lecture.pptx"]


def _subject_files(subject):
    directory = store.subject_dir(subject.subject_id)
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file() and path.name != ".deeptutor.lock"
    }


def test_pair_is_independent_atomic_idempotent_and_get_has_no_write(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    before = _subject_files(wb_subject)
    jobs_before = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs?limit=100"
    ).json()["items"]
    request_id = str(uuid.uuid4())
    first = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"], request_id=request_id)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["state"] == "needs_alignment"
    assert body["effective_material_id"] is None
    assert body["fused"] is False
    assert body["primary_material_id"] == pdf["material_id"]
    assert {row["format"] for row in body["variants"]} == {"pdf", "pptx"}
    assert len(body["variants"]) == 2
    assert body["duplicate"] is False

    collection = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs").json()
    assert collection["revision"] == body["collection_revision"]
    assert len(collection["items"]) == 1

    # A GET is not a migration: it creates no document-pair file and no jobs.
    before_get = _subject_files(wb_subject)
    wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs")
    wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{body['document_id']}")
    assert _subject_files(wb_subject) == before_get
    jobs_after = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/jobs?limit=100"
    ).json()["items"]
    assert [row["job_id"] for row in jobs_after] == [row["job_id"] for row in jobs_before]

    replay = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"], request_id=request_id)
    assert replay.status_code == 201, replay.text
    assert replay.json()["duplicate"] is True
    assert replay.json()["document_id"] == body["document_id"]
    current = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs").json()
    assert len(current["items"]) == 1

    # The original materials and their file bytes are untouched.
    after = _subject_files(wb_subject)
    for relative, payload in before.items():
        assert after.get(relative) == payload
    assert material_catalog.find_material(wb_subject.subject_id, pdf["material_id"])[0]["sha256"] == pdf["sha256"]


def test_one_active_pair_per_source_and_stale_revision(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    first = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"])
    assert first.status_code == 201, first.text
    other = _upload(
        wb_client,
        wb_subject,
        [("other.pptx", _pptx_bytes(["OTHER SLIDE"]), "application/vnd.openxmlformats-officedocument.presentationml.presentation")],
    )[0]
    _release(wb_subject)
    conflict = _pair(wb_client, wb_subject, pdf["material_id"], other["material_id"])
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "workbench_document_pair_conflict"

    stale = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": "dp_empty",
            "pdf_material_id": pdf["material_id"],
            "pptx_material_id": other["material_id"],
            "primary_material_id": pdf["material_id"],
        },
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "workbench_revision_conflict"

    idem = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": first.json()["collection_revision"],
            "pdf_material_id": pdf["material_id"],
            "pptx_material_id": other["material_id"],
            "primary_material_id": pdf["material_id"],
        },
    )
    assert idem.status_code == 409, idem.text


def test_project_membership_must_be_unambiguous(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    meta = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    item = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": meta["revision"],
            "kind": "textbook",
            "title": "作业1 多个附件",
            "note": "",
            "material_ids": [pdf["material_id"]],
        },
    )
    assert item.status_code == 201, item.text
    mixed = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"])
    assert mixed.status_code == 409, mixed.text
    assert mixed.json()["error"]["code"] == "workbench_document_pair_project_conflict"
    # The failed write did not move the material or dissolve the project.
    listed = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    assert len(listed["items"]) == 1
    assert [row["material_id"] for row in listed["items"][0]["members"]] == [pdf["material_id"]]
    assert wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs").json()["items"] == []

    # Putting both in the same project is allowed and still leaves the project
    # membership untouched.
    meta = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()
    updated = wb_client.patch(
        f"/api/v1/subjects/{wb_subject.subject_id}/material-items/{listed['items'][0]['item_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": listed["items"][0]["revision"],
            "expected_meta_revision": meta["revision"],
            "material_ids": [pdf["material_id"], pptx["material_id"]],
        },
    )
    assert updated.status_code == 200, updated.text
    paired = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"])
    assert paired.status_code == 201, paired.text
    project = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/material-items").json()["items"][0]
    assert {row["material_id"] for row in project["members"]} == {pdf["material_id"], pptx["material_id"]}


def test_unpair_keeps_materials_and_allows_new_pair(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    paired = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"]).json()
    changed = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{paired['document_id']}/primary",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": paired["collection_revision"],
            "expected_document_revision": paired["revision"],
            "primary_variant_id": next(row["variant_id"] for row in paired["variants"] if row["format"] == "pptx"),
        },
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["primary_material_id"] == pptx["material_id"]
    assert changed.json()["effective_material_id"] is None

    detail = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{paired['document_id']}").json()
    dissolved = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{paired['document_id']}/dissolve",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": detail["collection_revision"],
            "expected_document_revision": detail["revision"],
        },
    )
    assert dissolved.status_code == 200, dissolved.text
    assert dissolved.json()["state"] == "dissolved"
    assert dissolved.json()["effective_material_id"] is None
    active = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs").json()
    assert active["items"] == []
    history = wb_client.get(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs?include_dissolved=true"
    ).json()
    assert len(history["items"]) == 1
    for row in (pdf, pptx):
        assert any(item["material_id"] == row["material_id"] for item in _materials(wb_client, wb_subject))

    # The same sources become independently selectable and may be paired again.
    choices = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/index-build-choices").json()["items"]
    physical = {row["id"] for row in choices}
    assert pdf["material_id"] in physical
    assert pptx["material_id"] in physical
    again = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"])
    assert again.status_code == 201, again.text
    assert again.json()["document_id"] != paired["document_id"]


def test_cross_subject_and_duplicate_request_conflict(wb_client, wb_subject, wb_subject_b, no_worker):
    pdf, _pptx = _seed(wb_client, wb_subject)
    other_pptx = _upload(
        wb_client,
        wb_subject_b,
        [("foreign.pptx", _pptx_bytes(["FOREIGN"]), "application/vnd.openxmlformats-officedocument.presentationml.presentation")],
    )[0]
    _release(wb_subject_b)
    response = _pair(wb_client, wb_subject, pdf["material_id"], other_pptx["material_id"])
    assert response.status_code == 404, response.text

    pptx = next(row for row in _materials(wb_client, wb_subject) if row["filename"] == "lecture.pptx")
    request_id = str(uuid.uuid4())
    first = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"], request_id=request_id)
    assert first.status_code == 201, first.text
    conflicted = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs",
        json={
            "request_id": request_id,
            "expected_revision": first.json()["collection_revision"],
            "pdf_material_id": pdf["material_id"],
            "pptx_material_id": pptx["material_id"],
            "primary_material_id": pptx["material_id"],
        },
    )
    assert conflicted.status_code == 409, conflicted.text
    assert conflicted.json()["error"]["code"] == "workbench_idempotency_conflict"


def test_different_revision_is_never_indexable_by_ordinary_confirmation(wb_client, wb_subject, no_worker):
    pdf, pptx = _seed(wb_client, wb_subject)
    paired = _pair(
        wb_client,
        wb_subject,
        pdf["material_id"],
        pptx["material_id"],
        relationship="different_revision",
    )
    assert paired.status_code == 201, paired.text
    body = paired.json()
    assert body["state"] == "needs_review"
    assert body["ready"] is False
    assert body["effective_material_id"] is None
    choices = wb_client.get(f"/api/v1/subjects/{wb_subject.subject_id}/index-build-choices").json()["items"]
    choice = next(row for row in choices if row.get("kind") == "document_pair")
    assert choice["ready"] is False
    assert choice["build_material_id"] is None
    assert "different_revision" in choice["warnings"]
    # A plain confirmation of page mapping cannot turn this into fused content.
    plan = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{body['document_id']}/alignment/plan",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": body["collection_revision"],
            "expected_document_revision": body["revision"],
            "expected_alignment_revision": None,
        },
    )
    assert plan.status_code == 200, plan.text
    planned = plan.json()
    build = wb_client.post(
        f"/api/v1/subjects/{wb_subject.subject_id}/index-builds",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_catalog_revision": wb_client.get(
                f"/api/v1/subjects/{wb_subject.subject_id}"
            ).json()["revision"],
            "material_ids": [choice["logical_id"]],
            "index_types": ["retrieval"],
        },
    )
    assert build.status_code == 400, build.text
    assert "主来源" in build.text or "配对" in build.text
