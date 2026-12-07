"""Prepare actual PDF uploads for the isolated P0 browser acceptance."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path

import pymupdf

run_root, evidence, case = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3]
source_root = run_root / "src"
if (not run_root.name.startswith("selflearn-s15-") or Path.cwd() != source_root
        or Path(os.environ["DEEPTUTOR_HOME"]).resolve() != source_root):
    raise RuntimeError("P0 browser fixtures are only allowed under the owned S15 source copy")

from deeptutor.services.config import runtime_settings as runtime
from deeptutor.services.parsing import cache
from deeptutor.subjects import material_mutations, material_page_evidence, material_reader, material_text
from deeptutor.subjects import exam_rows, source_preparation, store
from deeptutor.subjects.learning import initial_publication
from tests.subject_workbench.conftest import workbench_client


def sha(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def get_json(path: Path) -> dict:
    return json.loads(path.read_text())


def set_parser(engine: str):
    config = runtime.get_runtime_settings_service().path_for(runtime.DOCUMENT_PARSING_SETTINGS_NAME)
    if not config.resolve().is_relative_to(run_root):
        raise RuntimeError("Configuration path escapes browser isolation")
    config.write_text(json.dumps({"engine": engine, "engines": {"mineru": {"mode": "cloud"}}}))


def seed_mineru(document, source, volumes):
    """Restore the verified MinerU output using the same cache entry as preparation."""
    source_sha = sha(source)
    signature = material_reader._desired_parse()["signature"]
    parse_root = store.current_subject_paths().get_parse_cache_root()
    if not parse_root.resolve().is_relative_to(run_root):
        raise RuntimeError("Parse cache path escapes browser isolation")
    directory = cache.signature_dir(parse_root, source_sha[:16], signature)
    directory.mkdir(parents=True, exist_ok=True)
    blocks, markdown = [], []
    for volume in volumes:
        if volume["id"] != document:
            continue
        assert volume["source_sha256"] == source_sha
        assert sha(Path(volume["path"])) == volume["upload_sha256"]
        text, source_blocks, _ = cache.load_ir(Path(volume["part"]) / "raw")
        markdown.append(text)
        for block in source_blocks:
            page = block["page_idx"] + volume["first"]
            assert volume["first"] <= page <= volume["last"]
            blocks.append(dict(block, page_idx=page - 1))
    (directory / "frozen_content_list.json").write_text(json.dumps(blocks, ensure_ascii=False))
    (directory / "full.md").write_text("\n".join(markdown))
    cache.write_manifest(directory, {
        "engine": "mineru", "signature": signature, "source_hash": source_sha[:16],
        "source_sha256": source_sha, "source_name": source.name, "model_version": "3.4.4",
        "backend_mode": "cloud",
    })


originals = evidence / "focus-question-7KIPbZp9/holdout"
live = evidence / "holdout-product-live-20261201"
volumes = get_json(evidence / "mineru-holdout-renewed-20261201/manifest.json")
manifest = {row["id"]: row for row in get_json(originals / "original-manifest.json")}
document, kind, pages = {
    "en_textbook": ("en_textbook", "textbook", [5]),
    "en_report": ("en_report", "assignment", [6, 7]),
    "cn_textbook": ("cn_textbook", "textbook", [176]),
    "p1_fractions": ("en_textbook", "textbook", [5, 6, 7]),
    "p1_steel": ("cn_report", "assignment", [2, 3, 4]),
    "p1_exam": ("en_exam", "past_exam", [2, 3]),
}[case]
source = originals / "sources" / manifest[document]["file"]
assert sha(source) == manifest[document]["source_sha256"]
set_parser("mineru" if document == "cn_textbook" else "text_only")
if document == "cn_textbook":
    seed_mineru(document, source, volumes)

with workbench_client() as client:
    subject = client.post("/api/v1/subjects", data={"name": f"P0 browser {case}", "term": "test"})
    subject.raise_for_status()
    sid = subject.json()["subject"]["id"]
    assert store.subject_dir(sid).resolve().is_relative_to(run_root)
    base = f"/api/v1/subjects/{sid}"
    schedule = material_mutations._schedule_worker
    material_mutations._schedule_worker = lambda *args, **kwargs: None
    try:
        upload = client.post(base + "/materials/upload",
            files=[("files", (source.name, source.read_bytes(), "application/pdf"))],
            data={"kind": kind, "request_id": str(uuid.uuid4()),
                  "expected_revision": client.get(base).json()["revision"]})
        upload.raise_for_status()
    finally:
        material_mutations._schedule_worker = schedule
    mid = upload.json()["materials"][0]["material_id"]
    record = material_reader.get_material(sid, mid)[1]
    if document != "cn_textbook":
        local = live / "local-paddle"
        page_ids = {item["id"]: item for item in get_json(local / "pixels/pages.json")}
        local_model = get_json(local / "summary.json")["model"]
    for page in pages:
        if document != "cn_textbook":
            volume = next(v for v in volumes if v["id"] == document and v["first"] <= page <= v["last"])
            material_page_evidence.import_layout(sid, record, raw=Path(volume["part"]) / "raw",
                upload=volume["path"], upload_sha256=volume["upload_sha256"], first=volume["first"], pages=[page])
            key = f"{document}-{page}"
            reading = local / "results" / f"{key}-layout.json"
            if reading.is_file():
                material_page_evidence.import_local_layout(sid, record, reading,
                    page_identity=page_ids[key], model=local_model, receipt_sha256=sha(reading))
        receipt = live / f"vision/raw/{document}/page-{page:04d}.json"
        if receipt.is_file():
            material_page_evidence.import_visual(sid, record, receipt, receipt_sha256=sha(receipt))
    if document == "en_exam":
        receipts = evidence / "material-four-20261203"
        with pymupdf.open(source) as pdf:
            for name in ("wash-q1", "wash-q3", "wash-q4", "wash-cancellation"):
                wire = get_json(receipts / (name + "-live.json"))
                expected = wire["image_sha256"]
                assert sha(receipts / (name + ".png")) == expected
                assert wire["source_sha256"] == record["sha256"] and wire["finish_reason"] == "stop"
                page = pdf[wire["page"] - 1]
                width, height = page.rect.width, page.rect.height
                box = pymupdf.Rect(*(value * scale for value, scale in zip(wire["bbox"], (width, height, width, height))))
                scales = [min(1400 / box.width, 1400 / box.height, cap) for cap in (3.0, 6.0)]
                assert any(
                    hashlib.sha256(page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=box, alpha=False)
                                   .tobytes("png")).hexdigest() == expected for scale in scales
                )
                exam_rows.record_reply(sid, source_sha256=record["sha256"], page=wire["page"],
                    raw=wire["text"], image_sha256=expected, model_identity=wire["model"], crop_bbox=wire["bbox"])
    asyncio.run(source_preparation.prepare_materials(sid, [mid], operation="upload"))
    if not case.startswith("p1_"):
        initial_publication.publish_after_preparation(sid, [mid], job_id="p0-browser", auto_publish=True)
    if document == "cn_textbook" or case.startswith("p1_"):
        assert mid not in material_text.read_state(sid)["materials"], "an unconfirmed source acquired a pointer"
    print("P0_BROWSER_RESULT=" + json.dumps({"subject": sid, "material": mid, "filename": source.name}))
