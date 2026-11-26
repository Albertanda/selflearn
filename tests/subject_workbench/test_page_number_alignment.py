"""Explicit page order needs only original file identities and physical page metadata."""

import uuid

from deeptutor.subjects import document_pair_sources, document_pairs
from tests.subject_workbench.test_document_pairs import _pair, _seed, _subject_files


def test_explicit_page_order_preview_then_commit(wb_client, wb_subject, no_worker, monkeypatch):
    sid = wb_subject.subject_id
    pdf, pptx = _seed(wb_client, wb_subject, pages=("abc", "def"), slides=("three", "two", "one"))
    pair = _pair(wb_client, wb_subject, pdf["material_id"], pptx["material_id"]).json()
    did = pair["document_id"]
    url = f"/api/v1/subjects/{sid}/document-pairs/{did}/alignment/page-order"
    payload = {
        "expected_revision": pair["collection_revision"],
        "expected_document_revision": pair["revision"],
    }
    before = _subject_files(wb_subject)
    with monkeypatch.context() as patch:

        def forbid(*args, **kwargs):
            raise AssertionError("explicit order should not parse documents")

        patch.setattr(document_pair_sources, "pair_source_views", forbid)
        preview = wb_client.post(url, json=payload)
        assert preview.status_code == 200, preview.text
        assert before == _subject_files(wb_subject)
        proposal = preview.json()
        assert (proposal["one_to_one"], proposal["unmatched"]) == (2, 1)
        cmd = {**payload, "request_id": str(uuid.uuid4()), "preview_id": proposal["preview_id"]}
        result = wb_client.post(url, json=cmd)
        assert result.status_code == 200, result.text
        replay = wb_client.post(url, json=cmd)
        assert (
            replay.status_code == 200
            and replay.json()["alignment_revision"] == result.json()["alignment_revision"]
            and replay.json()["duplicate"]
        )
    saved = document_pairs.read_alignment(sid, did)
    assert not saved["stale"]
    rows = saved["alignment"]["units"]
    assert [r["status"] for r in rows] == ["confirmed", "confirmed", "proposed"]
    assert [[s["physical_number"] for s in r["sources"]] for r in rows] == [[1, 1], [2, 2], [3]]
    from deeptutor.subjects import document_fusion

    document_fusion.build_candidates(
        sid,
        did,
        request_id=str(uuid.uuid4()),
        expected_revision=saved["collection_revision"],
        expected_document_revision=saved["document_revision"],
        expected_alignment_revision=saved["alignment"]["revision"],
    )
    fused = document_fusion.read_fusion(sid, did)
    assert not fused["stale"]
    assert len(fused["units"]) == 3
