"""Partial publication keeps educational figure readings with original anchors and uncertainty."""

import hashlib
import json
import uuid

import pymupdf

from deeptutor.api.routers import courseware
from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import courseware_publication as pub
from deeptutor.subjects import document_visual, material_reader, material_text
from tests.subject_workbench.test_smoke import _upload


def test_page_56_pending_figure_and_missing_page_survive_explicit_partial_confirmation(
    wb_client, wb_subject, no_worker
):
    sid = wb_subject.subject_id
    wb_client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    root = "/api/v1/subjects/" + sid
    with pymupdf.open() as doc:
        for i in range(56):
            page = doc.new_page(width=200, height=200)
            if i == 54:
                page.insert_text((20, 45), "A visible condition absent from transcription.")
            if i == 55:
                page.insert_text((10, 20), "Exercise with a circle and a line.")
                page.draw_circle((100, 100), 35)
                page.draw_line((40, 50), (160, 80))
        pdf = doc.tobytes()
    mid = _upload(
        wb_client, sid, wb_client.get(root).json()["revision"], "geometry.pdf", pdf, "ppt"
    )["materials"][0]["material_id"]
    rec = material_reader.get_material(sid, mid)[1]
    base = root + "/materials/" + mid + "/courseware-draft"
    drafts.begin(sid, rec, total_pages=56)
    source_path = material_reader.resolve_material_file(sid, rec)
    box = [0.14, 0.18, 0.85, 0.72]
    relation = "The slanted line may be tangent to the circle."

    def crop(box, reading):
        pixels, _, _ = document_visual._pdf_page_png(source_path, page=56, bbox=box)
        return figures.validate_reply(
            reading,
            source_sha256=rec["sha256"],
            page=56,
            image_sha256=hashlib.sha256(pixels).hexdigest(),
            bbox=box,
        )

    def diagram(label, bounds):
        return crop(
            bounds,
            {
                "kind": "diagram",
                "objects": [
                    {"id": "l", "label": "oblique line", "bbox": [0.0, 0.0, 0.4, 0.3]},
                    {"id": "c", "label": "circle", "bbox": [0.3, 0.3, 0.8, 0.8]},
                ],
                "relations": [
                    {"from": "l", "to": "c", "description": label, "bbox": [0.0, 0.0, 0.9, 0.9]}
                ],
                "values": [],
                "uncertainties": ["Point of contact not visible."],
            },
        )

    pending = diagram(relation, box)
    excluded = diagram("EXCLUDED-CURRENT", [0.01, 0.01, 0.11, 0.11])
    stale = diagram("EXCLUDED-PREVIOUS", [0.02, 0.68, 0.21, 0.88])
    decoration = crop(
        [0.85, 0.85, 0.98, 0.98],
        {"kind": "decorative", "objects": [], "relations": [], "values": [], "uncertainties": []},
    )
    all_items = (pending, excluded, stale, decoration)
    for item in all_items:
        figures.write_result(sid, mid, item)

    def save_page(num, status, **kw):
        drafts.record_page(
            sid,
            mid,
            source_revision=rec["revision"],
            source_sha256=rec["sha256"],
            physical_page=num,
            status=status,
            **kw,
        )

    for n in range(1, 55):
        save_page(n, "blank")
    save_page(55, "failed", reason="missing_page_transcript")
    text = "Exercise with a circle and a line."
    save_page(
        56,
        "success",
        text=text,
        evidence={"native_text": text, "active_figure_ids": [r["figure_id"] for r in all_items]},
    )
    view = wb_client.get(base).json()
    patch = wb_client.patch(
        base + "/pages/56",
        json={
            "expected_revision": view["revision"],
            "figures": [
                {"action": "exclude", "figure_id": item["figure_id"], "revision": item["revision"]}
                for item in (excluded, stale)
            ],
        },
    )
    assert patch.is_success, patch.text
    changed = diagram("EXCLUDED-AFTER-REVISION", stale["bbox"])
    assert changed["figure_id"] == stale["figure_id"] and changed["revision"] != stale["revision"]
    figures.write_result(sid, mid, changed)
    view = wb_client.get(base).json()
    assert view["pages"][55]["issues"] and view["pages"][54]["issues"]
    assert view["pages"][53]["status"] == "blank" and not view["pages"][53]["issues"]

    def confirm(partial):
        return wb_client.post(
            base + "/confirm",
            json={
                "expected_revision": view["revision"],
                "request_id": str(uuid.uuid4()),
                "accept_partial": partial,
            },
        )

    full = confirm(False)
    assert not full.is_success and not material_text.read_state(sid)["materials"].get(mid)
    response = confirm(True)
    assert response.is_success, response.text
    saved = response.json()
    assert saved["status"] == "partial" and not saved["indexed"]
    rev = saved["text_revision"]
    blocks = material_text.read_revision(sid, mid, rev)["blocks"]
    details = json.loads((drafts._root(sid, mid) / (rev + ".json")).read_text())
    assert len(details["pages"]) == 56
    published_figures = {f["source"]["figure_id"]: f for f in details["pages"][55]["figures"]}
    assert set(published_figures) == {pending["figure_id"], changed["figure_id"]}
    record = published_figures[pending["figure_id"]]
    revised = published_figures[changed["figure_id"]]
    assert revised["source"]["revision"] == changed["revision"] and revised["action"] == "pending"
    assert any(pub.guarded(b) and "EXCLUDED-AFTER-REVISION" in b["text"] for b in blocks)
    assert record["source"]["bbox"] == box and record["source"]["source_sha256"] == rec["sha256"]
    assert record["source"]["image_sha256"] == pending["image_sha256"]
    assert record["source"]["figure_id"] == pending["figure_id"] and record["action"] == "pending"
    assert set(record["block_ids"]) == {b["id"] for b in blocks if relation in b["text"]}
    assert len(record["block_ids"]) == 1
    for b in blocks:
        assert "EXCLUDED-CURRENT" not in b["text"] and "EXCLUDED-PREVIOUS" not in b["text"]
        assert b["page"] in (55, 56)
    [relation_block] = [b for b in blocks if b["id"] in record["block_ids"]]
    assert pub.guarded(relation_block) and relation_block["page"] == 56
    assert relation in relation_block["text"] and "视觉推测" in relation_block["text"]
    assert pub.location(rec["filename"], 56, pending) in relation_block["text"]
    [gap] = [b for b in blocks if b["page"] == 55]
    assert pub.guarded(gap) and "第 55 页" in gap["text"] and "缺少可辨认的正文" in gap["text"]
    assert not details["pages"][53]["figures"]

    # Resolve the independent missing page. The untreated educational figure alone must
    # still stop full confirmation, and the user's existing partial publication survives.
    missing = "A visible condition absent from transcription."
    save_page(55, "success", text=missing, evidence={"native_text": missing})
    view = wb_client.get(base).json()
    assert {row["page"] for row in view["pages"] if row["issues"]} == {56}
    assert "figure_review" in view["pages"][55]["issues"]
    assert not confirm(False).is_success
    assert material_text.read_state(sid)["materials"][mid]["text_revision"] == rev
