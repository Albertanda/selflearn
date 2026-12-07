"""Long textbook publication remains bounded, atomic and page-addressable."""
import json
import uuid

import pytest

from deeptutor.subjects import material_pages, material_reader, material_text as mt
from deeptutor.subjects import study_index, text_revision_segments as segments, workbench_jobs
from tests.subject_workbench.test_sd04_pages import _prepare


def test_interrupted_segmented_publication_replay_and_anchors(wb_client, wb_subject, tmp_path, monkeypatch):
    # A normal multi-page source exercises the exact large-textbook branch with
    # small test limits, including the preparation worker and public API.
    monkeypatch.setattr(mt, "MAX_CODEPOINTS", 8)
    monkeypatch.setattr(segments, "MAX_SEGMENT_BLOCKS", 2)
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=6)
    sid, mid = wb_subject.subject_id, row["material_id"]
    base = f"/api/v1/subjects/{sid}/materials/{mid}"
    view = wb_client.get(base + "/text-preview").json()
    signature = view["effective_text_signature"]
    assert view["textbook_confirmation"]["available_pages"] == list(range(1, 7))
    assert view["text_revision"].startswith("auto_")
    before = mt.read_state(sid)
    inp = {"request_id": str(uuid.uuid4()), "base_signature": signature, "expected_material_revision": row["revision"],
           "expected_text_revision": view["text_revision"], "accept_partial": True, "reviewed_pages": list(range(1, 7))}
    assert material_pages.index_page_blocks(sid, row, effective=mt.resolve_material_text(sid, mid),
            projection=material_reader.source_blocks(sid, mid), has_pointer=False) == []

    written = []
    write_list = segments.json_store.atomic_write_list
    def fail_next(path, data):
        if path.parent.name == "segments":
            written.append(path)
            if len(written) == 2:
                raise OSError("injected interrupted write")
        write_list(path, data)
    with monkeypatch.context() as m:
        m.setattr(segments.json_store, "atomic_write_list", fail_next)
        with pytest.raises(OSError, match="injected interrupted"):
            mt.confirm_textbook(sid, mid, **inp)
    assert before == mt.read_state(sid)
    assert mt._lookup(sid, inp["request_id"], "uncommitted") is None
    assert len(written) == 2 and written[0].is_file()

    def fail_receipt(*args, **kwargs):
        assert mt.read_state(sid)["materials"].get(mid) is not None
        raise OSError("injected receipt interruption")

    with monkeypatch.context() as m:
        m.setattr(mt, "_remember", fail_receipt)
        with pytest.raises(OSError, match="injected receipt interruption"):
            mt.confirm_textbook(sid, mid, **inp)
    assert mt.read_state(sid) == before
    assert mt._lookup(sid, inp["request_id"], "uncommitted") is None
    result = wb_client.post(base + "/text-revisions/confirm-textbook", json=inp)
    assert result.status_code == 200, result.text
    assert wb_client.post(base + "/text-revisions/confirm-textbook", json=inp).json() == result.json()
    assert wb_client.post(base + "/text-revisions/confirm-textbook", json={**inp, "accept_partial": False}).status_code == 409
    rev = mt.read_revision(sid, mid, result.json()["text_revision"])
    assert [b["id"] for b in rev["blocks"]] == [b["id"] for b in view["blocks"]]
    path = mt._revision_path(sid, mid, rev["text_revision"])
    manifest = json.loads(path.read_text())
    assert len(manifest["block_segments"]) >= 3 and "blocks" not in manifest
    new = wb_client.get(base + "/text-preview", params={"block_id":rev["blocks"][1]["id"],"text_revision":rev["text_revision"],"material_revision":row["revision"],"limit":1}).json()
    assert new["neighbor_blocks"]["previous"]["block_id"] == rev["blocks"][0]["id"]
    assert new["neighbor_blocks"]["next"]["block_id"] == rev["blocks"][2]["id"]
    assert not any(j["kind"] in ("retrieval_index", "study_index") for j in workbench_jobs.list_job_records(sid))
    written[0].write_text("[]")
    with pytest.raises(Exception, match="教材正文分段"):
        mt.read_revision(sid, mid, rev["text_revision"])


def test_remaining_pages_preserve_ranges_and_completed_window_overlap():
    windows = [{"index": 0, "blocks":[{"page": 1}, {"page": 2}]},
               {"index": 1, "blocks":[{"page": 2}, {"page": 3}, {"page": 5}]}]
    assert study_index._remaining_page_ranges(windows, {0: {}}) == [[2, 3], [5, 5]]
    assert study_index._remaining_page_ranges(windows, {0: {}, 1: {}}) == []


def test_empty_interval_must_differ_from_the_original(tmp_path):
    import pymupdf
    from deeptutor.subjects.textbook_evidence import inspect_pdf

    pdf = tmp_path / "intervals.pdf"
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((60, 80), "4 < t < 6")
        p.insert_text((60, 100), "3 < s < 3")
        doc.save(pdf)
    sections, conflicts = inspect_pdf(pdf, [
        {"id": "collapsed", "text": "4 < t < 4", "page": 1},
        {"id": "intentional", "text": "3 < s < 3", "page": 1},
        {"id": "no_source", "text": "7 < u < 7", "page": 1},
    ], 1)
    assert sections == [{"title": "", "start": 1, "end": 1}]
    assert set(conflicts) == {"collapsed"}
    assert conflicts["collapsed"]["native"] == "4<t<6"


def test_disputed_interval_warns_about_values_and_notes_in_entire_block(wb_client, wb_subject, tmp_path, monkeypatch):
    from deeptutor.subjects import textbook_evidence

    monkeypatch.setattr(mt, "MAX_CODEPOINTS", 8)
    row, _ = _prepare(wb_client, wb_subject, tmp_path, pages=3)
    sid, mid = wb_subject.subject_id, row["material_id"]
    base = f"/api/v1/subjects/{sid}/materials/{mid}"
    view = wb_client.get(base + "/text-preview").json()
    key = view["blocks"][0]["id"]
    monkeypatch.setattr(textbook_evidence, "inspect_pdf", lambda *args: ([], {
        key: {"page": 1, "code": "interval_source_mismatch", "read": "3≤t<3", "native": "3≤t<5"},
    }))
    cmd = {"request_id": str(uuid.uuid4()), "expected_text_revision": view["text_revision"],
           "expected_material_revision": row["revision"], "base_signature": view["effective_text_signature"],
           "accept_partial": True, "reviewed_pages": [1, 2, 3]}
    res = wb_client.post(base + "/text-revisions/confirm-textbook", json=cmd)
    assert res.status_code == 200, res.text
    blocks = mt.read_revision(sid, mid, res.json()["text_revision"])["blocks"]
    first = next(b for b in blocks if b["id"] == key)
    assert first["quality_status"] == "needs_review"
    assert "本块各行的条件、数值和附注均需对照原页" in first["text"]
    assert "任何一行作为唯一答案" in first["text"]
    assert first["text"].endswith(view["blocks"][0]["text"])
    assert all("本块各行" not in b["text"] for b in blocks if b["id"] != key)
