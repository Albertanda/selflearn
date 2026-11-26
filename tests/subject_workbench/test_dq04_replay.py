"""DQ-04-02 offline replay, exact 24/270 partition and live-batch budget."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
from scripts import check_document_quality_evidence as replay

EVIDENCE = Path(os.environ.get("SELFLEARN_DQ_REPLAY_DIR", ".phase1-evidence/dl-full-live-xvecjhtk")).resolve()
requires_private_replay = pytest.mark.skipif(
    "SELFLEARN_DQ_REPLAY_DIR" not in os.environ and not EVIDENCE.is_dir(),
    reason="set SELFLEARN_DQ_REPLAY_DIR to run the private four-chapter replay",
)


@requires_private_replay
def test_product_calculation_precedes_labels_and_is_independent_of_label_changes():
    import re
    chapters = {}
    for directory in sorted(EVIDENCE.glob("chapter-*")):
        match = re.fullmatch(r"chapter-(\d+)", directory.name)
        if not match:
            continue
        chapters[int(match.group(1))] = {
            "fusion": json.loads((directory / "fusion-with-visual.json").read_text()),
            "pdf": json.loads((directory / "pdf-source-view.json").read_text()),
            "pptx": json.loads((directory / "pptx-source-view.json").read_text()),
        }
    first = replay._calculate(chapters)
    second = replay._calculate(chapters)
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    pages = replay._page_rows(first)
    assert len(pages) == 294
    assert len({row["page_id"] for row in pages}) == 294
    rejected = json.loads((EVIDENCE / "completeness-rejections.json").read_text())
    selected, remaining = replay._partition(pages, rejected)
    assert len(selected) == 24 and len(remaining) == 270
    assert {(r["chapter"], r["pdf_page"]) for r in selected}.isdisjoint(
        {(r["chapter"], r["pdf_page"]) for r in remaining})
    # Decisions and reasons are already fixed before labels are attached.
    for row in pages:
        assert row["decision"] in {"reuse", "locate", "transcribe", "verify", "manual_review", "unsupported"}
        assert "reason" in row and "source_refs" in row


@requires_private_replay
def test_replay_writes_offline_24_270_batch_and_hash(tmp_path):
    out = tmp_path / "replay"
    assert replay.main(["--evidence", str(EVIDENCE), "--out", str(out)]) == 0
    required = {"offline-replay.json", "LIVE_BATCH.json", "LIVE_BATCH.sha256",
                "replay-24.json", "replay-all-294.json", "receipt.json"}
    assert required <= {path.name for path in out.iterdir()}
    offline = json.loads((out / "offline-replay.json").read_text())
    batch = json.loads((out / "LIVE_BATCH.json").read_text())
    sidecar = (out / "LIVE_BATCH.sha256").read_text().strip()
    assert sidecar == hashlib.sha256((out / "LIVE_BATCH.json").read_bytes()).hexdigest()
    assert offline["partition"] == {**offline["partition"], "rejected_24": 24, "remaining_270": 270,
                                    "total": 294, "disjoint": True}
    assert batch["status"] == "live_pending_authorization"
    assert batch["authorization"]["authorized_calls"] == 0
    assert batch["cost"]["offline_model_calls"] == 0
    assert batch["limits"]["max_retries"] == 0 and batch["limits"]["max_concurrency"] == 1
    ids = [item["item_id"] for item in batch["items"]]
    assert len(ids) == len(set(ids))
    sendable = [item for item in batch["items"] if item["sendable"]]
    assert batch["limits"]["max_total_wire_calls"] == sum(item["recommended_max_wire_calls"] for item in sendable)
    assert batch["limits"]["max_total_output_tokens"] == sum(item["max_output_tokens"] for item in sendable)
    assert all(item["source_ref"].get("source_sha256") for item in sendable)
    assert all(item["source_ref"].get("physical_number") for item in sendable)
    assert offline["summary"]["model_calls"] == 0 and offline["summary"]["index_jobs"] == 0


def test_hashes_without_reviewed_original_pixels_have_zero_budget(tmp_path):
    from scripts.document_quality_batch import build_batch
    row = {"page_id": "ch1:pdf:1", "source_sha256": "a" * 64}
    batch = build_batch([row], [row], {}, tmp_path)
    assert not batch["items"] and batch["limits"]["max_total_wire_calls"] == 0
    assert batch["other_page_ids_no_wire"] == ["ch1:pdf:1"]
    assert "unknown delivery remains unknown" in batch["stop_conditions"]
    assert batch["limits"]["max_retries"] == 0


def test_duplicate_partition_is_rejected_on_either_side():
    row = {"chapter": 1, "pdf_page": 1}
    rejected = {"chapter": 1, "page": 1}
    for rows, labels in (([row, row], [rejected]), ([row], [rejected, rejected])):
        with pytest.raises(ValueError, match="duplicate"):
            replay._partition(rows, {"rows": labels})


def test_aliases_bind_inventory_and_mismatched_bbox_or_hash_fail_closed():
    from copy import deepcopy
    src = {"variant_id": "pdf", "unit_id": "pdf|page:1", "material_id": "mat_a", "material_revision": "rev1",
           "unit_kind": "page", "physical_number": 1, "source_sha256": "a" * 64,
           "source_facts": {"facts_known": True, "has_visible_content": True}}
    ref = {**{k: v for k, v in src.items() if k != "source_facts"}, "variant_id": "uuid", "unit_id": "uuid|page:1"}
    seg = {"segment_id": "s", "sources": [ref], "candidates": [
        {"candidate_id": "c", "text": "Title", "source_unit_refs": [dict(ref)]}]}
    data = {1: {"pdf": {"units": [src]}, "pptx": {"units": []}, "fusion": {"units": [{"segments": [seg]}]}}}
    result = replay._calculate(data)[0]
    assert result["risk"]["code"] == "unlocated_region"
    for field, value in (("bbox", [.2,.3,.4,.5]), ("source_sha256", "c"*64), ("unit_id", "uuid|page:2")):
        other = deepcopy(data)
        other[1]["fusion"]["units"][0]["segments"][0]["candidates"][0]["source_unit_refs"][0][field] = value
        with pytest.raises(ValueError):
            replay._calculate(other)


def test_replay_rejects_output_inside_historical_evidence(tmp_path):
    inside = EVIDENCE / "forbidden-replay"
    if inside.exists():
        return
    with pytest.raises(SystemExit):
        replay.main(["--evidence", str(EVIDENCE), "--out", str(inside)])


def test_source_hash_mismatch_is_rejected_before_routing():
    chapters = {1: {
        "fusion": {"units": [{"logical_unit_id": "lu", "sources": [
            {"variant_id": "pv", "unit_id": "page:1", "unit_kind": "page", "physical_number": 1}],
            "segments": [{"segment_id": "seg", "sources": [
                {"variant_id": "pv", "unit_id": "page:1", "unit_kind": "page", "physical_number": 1}],
                "candidates": [{"candidate_id": "c", "text": "x", "source_unit_refs": [
                    {"variant_id": "pv", "unit_id": "page:1", "unit_kind": "page",
                     "physical_number": 1, "source_sha256": "wrong"}]}]}]}]},
        "pdf": {"units": [{"variant_id": "pv", "unit_id": "page:1", "unit_kind": "page",
                           "physical_number": 1, "source_sha256": "a" * 64,
                           "source_regions": [], "source_facts": {"facts_known": True, "has_visible_content": False}}]},
        "pptx": {"units": []},
    }}
    with pytest.raises(ValueError):
        replay._calculate(chapters)


def test_reviewed_batch_binds_original_pixels_candidate_and_physical_slide(tmp_path):
    import pymupdf
    from pptx import Presentation
    from scripts.document_quality_batch import build_batch, digest
    from shutil import copyfile
    pdf = tmp_path / "a.pdf"
    pptx = tmp_path / "a.pptx"
    deck = Presentation()
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(pptx)
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=100)
        page.insert_text((20, 50), "Independent source")
        doc.save(pdf)
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    folder = tmp_path / "original-images/chapter-1"
    folder.mkdir(parents=True)
    image = folder / "pdf-001.png"
    with pymupdf.open(pdf) as doc:
        doc[0].get_pixmap(matrix=pymupdf.Matrix(10, 10), alpha=False).save(image)
    copyfile(image, folder / "pptx-001.png")
    pic = digest(image.read_bytes())
    hashes = [digest(p.read_bytes()) for p in (pdf, pptx)]
    write(tmp_path / "originals-before.json", [dict(chapter=1, format=p.suffix[1:], filename=p.name, sha256=h)
                                              for p, h in zip((pdf, pptx), hashes)])
    write(tmp_path / "original-images/manifest.json", [dict(chapter=1, order_verified=True, count=1, pptx_sha256=hashes[1])])
    pdf_ref = {"unit_kind": "page", "unit_id": "pv|page:1", "physical_number": 1, "source_sha256": hashes[0]}
    slide = {"unit_kind": "slide", "unit_id": "sv|slide:ppt/slides/slide1.xml",
             "slide_id": "ppt/slides/slide1.xml", "physical_number": 1, "source_sha256": hashes[1]}
    views = {1: {"pdf": {"units": [pdf_ref]}, "pptx": {"units": [slide]}}}
    row = {"chapter": 1, "pdf_page": 1, "page_id": "ch1:pdf:1", "candidate_hashes": ["a"*64, "b"*64],
           "page_source_refs": [pdf_ref, slide]}
    write(tmp_path / "chapter-1/review/page-001.json", dict(chapter=1, page=1, image_sha256=[pic, pic],
                                                           candidate_sha256=row["candidate_hashes"]))
    plan = tmp_path / "review.json"
    write(plan, [{"page_id": row["page_id"], "action": "reread"}])
    def run():
        return build_batch([row], [row], views, tmp_path, tmp_path, plan)
    batch = run()
    assert batch["limits"]["max_total_wire_calls"] == 2
    assert batch["limits"]["max_total_input_tokens"] == 26624
    assert batch["limits"]["max_total_output_tokens"] == 8192
    assert batch["items"][0]["image_sha256"] == pic and batch["authorization"]["authorized_calls"] == 0
    row["candidate_hashes"].pop()
    with pytest.raises(ValueError, match="candidate bytes"):
        run()
    row["candidate_hashes"].append("b"*64)
    image.write_bytes(b"stale")
    with pytest.raises(ValueError, match="pixel"):
        run()
