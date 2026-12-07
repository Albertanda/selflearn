import hashlib
import json
from pathlib import Path

import pymupdf
import pytest

from deeptutor.subjects import (
    courseware_preparation,
    document_visual,
    material_pages,
    material_reader,
    material_text,
    store,
)
from deeptutor.subjects import material_page_evidence as ev


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def ordinary(tmp_path, monkeypatch):
    source = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        for word in ("page one has ordinary text", "page two different pixels"):
            doc.new_page().insert_text((48, 66), word)
        doc.save(source)
    rec = dict(
        material_id="m-test",
        filename="source.pdf",
        sha256=digest(source.read_bytes()),
        revision="1",
    )
    monkeypatch.setattr(material_reader, "resolve_material_file", lambda *args: source)
    monkeypatch.setattr(store, "subject_dir", lambda sid: tmp_path / sid)
    return source, rec


def test_verified_receipt_refuses_wrong_source_page_pixels_truncation_and_modified_cache(
    tmp_path, ordinary
):
    source, rec = ordinary
    image, w, h = document_visual._pdf_page_png(source, page=1, bbox=None)
    body = dict(
        mode="page",
        page=1,
        source_sha256=rec["sha256"],
        pdf_sha256=rec["sha256"],
        bbox=None,
        status="received",
        finish="stop",
        model="archived",
        fingerprint="old-profile",
        prompt_sha256=digest(courseware_preparation.PAGE_BODY_PROMPT.encode()),
        user_prompt="Transcribe the visible page 1.",
        image_size=[w, h],
        image_sha256=digest(image),
        text='{"transcript":"x(t) ≥ 0","figures":[]}',
    )
    receipt = tmp_path / "r.json"

    def attempt(row, sid="A", record=rec):
        receipt.write_text(json.dumps(row))
        return ev.import_visual(sid, record, receipt, receipt_sha256=digest(receipt.read_bytes()))

    key = attempt(body)
    assert key == attempt(body)
    assert len(ev.versions("A", rec, 1)) == 1 and not ev.versions("B", rec, 1)
    assert ev.versions("A", rec, 1)[0]["blocks"] == ["x(t) ≥ 0"]
    for changes in (
        {"finish": "length"},
        {"source_sha256": "0" * 64},
        {"image_sha256": "a" * 64},
        {"page": 2, "user_prompt": "Transcribe the visible page 2."},
        {"status": "unknown_delivery"},
        {"bbox": [0, 0, 1, 1]},
    ):
        with pytest.raises(ValueError):
            attempt(body | changes)
    with pytest.raises(ValueError):
        attempt(body, record=rec | {"sha256": "b" * 64})
    assert not ev.versions("A", rec | {"sha256": "b" * 64}, 1)
    artifact = ev._directory("A", rec) / "1" / (key + ".json")
    artifact.write_text(artifact.read_text().replace(" ≥ ", " < "))
    assert ev.versions("A", rec, 1) == []
    assert attempt(body) == key and ev.versions("A", rec, 1)[0]["blocks"] == ["x(t) ≥ 0"]


def test_draft_preserves_raw_cas_and_requires_independent_same_passage(ordinary):
    _, rec = ordinary
    a = "The orange line peaks at 0.12 s."

    def version(key, kind, text):
        return {"candidate_id": key, "blocks": [text], "provenance": {"kind": kind, "receipt": key}}

    layout, visual = version("A", "layout", a), version("B", "page_image", a)
    unit = {"page": 1, "text": "", "review_state": "unreviewed"}

    def additions(row, entries):
        return ev.review("s", rec, row, entries=entries)["additions"]

    assert additions(unit, [layout, visual]) == [a]
    assert additions(unit, [layout, layout | {"candidate_id": "copy"}]) == []
    assert additions(unit, [layout, version("B", "page_image", a.replace("0.12", "0.21"))]) == []
    assert additions(unit | {"review_state": "confirmed"}, [layout, visual]) == []
    assert additions(unit | {"current_version": {"origin": "user_edit"}}, [layout, visual]) == []
    assert (
        additions(unit | {"text": "Precisely measured existing paragraph."}, [layout, visual]) == []
    )
    assert ev._normalized("H₂") != ev._normalized("H2")
    assert ev._normalized("a") != ev._normalized("α")


def test_local_merge_keeps_unchanged_block_ids_and_uses_unique_anchors(ordinary):
    _, rec = ordinary
    first = {"id": "first", "text": "An original section heading", "page": 1}
    last = {"id": "last", "text": "A final unmodified paragraph", "page": 1}
    missing = "The labelled interval is 0.2 to 0.7 s."
    source = [first["text"], missing, last["text"]]
    for kind in ("layout", "page_image"):
        ev._store(
            "sample",
            rec,
            1,
            source,
            {"kind": kind, "receipt": digest(kind.encode()), "model": kind},
        )
    unit = {
        "page": 1,
        "text": "\n\n".join([first["text"], last["text"]]),
        "parse_blocks": [first, last],
    }
    result = ev.for_preview("sample", rec, unit, [])
    assert result["additions"] == [missing]
    assert (
        result["supported_spans"][0]["insert_at"] == 1
        and len(result["supported_spans"][0]["source_ids"]) == 2
    )
    selected = ev.adopt_supplement("sample", rec, unit, [], result["merge_id"])
    assert [b["text"] for b in selected["blocks"]] == source
    assert selected["blocks"][0]["id"] == "first" and selected["blocks"][-1]["id"] == "last"
    assert ev.adopt_supplement("sample", rec, unit, [], result["merge_id"] + "stale") is None
    changed = unit | {
        "text": unit["text"] + "\n" + first["text"],
        "parse_blocks": [first, last, first],
    }
    assert ev.for_preview("sample", rec, changed, [])["merge_id"] is None
    protected = unit | {"recovery_manual_body": True}
    assert ev.for_preview("sample", rec, protected, [])["additions"] == []


def test_empty_and_heading_receipts_remain_inspectable_without_becoming_text(ordinary):
    _, rec = ordinary
    unit = {"page": 1, "text": "", "review_state": "unreviewed"}
    for label, body in (
        ("page_marker", ["Page 1"]),
        ("heading_only", ["Method 1."]),
        ("empty_receipt", []),
    ):
        ev._store(
            "subject", rec, 1, body, {"model": "archived", "kind": "layout", "receipt": label}
        )
    result = ev.for_preview("subject", rec, unit, [])
    assert result["additions"] == [] and result["merge_id"] is None
    assert {r["status"] for r in result["readings"]} == {
        "page_marker",
        "heading_only",
        "empty_receipt",
    }
    for row in result["readings"]:
        assert row["blocked"] and ev.adoptable("subject", rec, 1, row["candidate_id"]) is None
