"""Build a proposal from local originals and a post-replay page review. No sender."""
from __future__ import annotations

import hashlib
import json
import posixpath
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
from PIL import Image, ImageChops


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def slide_order(path):
    with ZipFile(path) as archive:
        rels = ElementTree.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
        names = {r.attrib["Id"]: posixpath.normpath(posixpath.join("ppt", r.attrib["Target"])).lstrip("/")
                 for r in rels if r.attrib["Type"].endswith("/slide") and r.get("TargetMode") != "External"}
        root = ElementTree.fromstring(archive.read("ppt/presentation.xml"))
        members = [names[r.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]]
                   for r in root.findall("./{*}sldIdLst/{*}sldId")]
        if len(set(members)) != len(members) or any(name not in archive.namelist() for name in members):
            raise ValueError("missing or duplicate original slide")
        return members


def body_pixels(path):
    # Used only for an explicitly suggested duplicate. Ignore the bottom 5%
    # (footer); trim outer whitespace, but compare the full RGB interior.
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        part = rgb.crop((0, 0, rgb.width, int(rgb.height * 0.95)))
        bounds = ImageChops.invert(part.convert("L")).point(lambda v: 255 if v > 45 else 0).getbbox()
        if not bounds:
            raise ValueError("missing visible body")
        body = part.crop(bounds)
        return {"bbox_pixels": bounds, "width": body.width, "height": body.height,
                "sha256_rgb": digest(body.tobytes())}


def _steps(send):
    if not send:
        return []
    # Per full-page product job: local locate, independent transcription,
    # then verify its exact raw bytes against the same image. No expansion.
    return [{"action": name, "max_calls": 1, "max_input_tokens": cap, "max_output_tokens": 4096}
            for name, cap in (("transcribe_image_only", 4096), ("verify_image_and_new_transcript", 22528))]


def build_batch(rows, selected, chapters, evidence, originals=None, review_path=None):
    auth = {"authorized": False, "authorized_calls": 0, "previous_159_calls": "exhausted"}
    items = []
    if originals is not None and review_path is not None:
        review = read(review_path)
        decisions = {r["page_id"]: r for r in review}
        if len(decisions) != len(review) or set(decisions) != {r["page_id"] for r in selected}:
            raise ValueError("review does not exactly cover the withheld pages")
        frozen = read(evidence / "originals-before.json")
        source_manifest = {(r["chapter"], r["format"]): r for r in frozen}
        if len(source_manifest) != 2 * len(chapters) or len(source_manifest) != len(frozen):
            raise ValueError("incomplete original manifest")
        raster_manifest = read(evidence / "original-images/manifest.json")
        rendered = {r["chapter"]: r for r in raster_manifest}
        if len(rendered) != len(raster_manifest) or set(rendered) != set(chapters):
            raise ValueError("incomplete PPTX rendering manifest")
        for chapter, views in chapters.items():
            lookup = {}
            for fmt in ("pdf", "pptx"):
                record = source_manifest[chapter, fmt]
                name = record["filename"]
                if Path(name).name != name:
                    raise ValueError("invalid original filename")
                path = originals / name
                if digest(path.read_bytes()) != record["sha256"]:
                    raise ValueError("original file changed")
                units = views[fmt]["units"]
                if any(u["source_sha256"] != record["sha256"] for u in units):
                    raise ValueError("source view belongs to another original")
                lookup[fmt] = path
            slides = slide_order(lookup["pptx"])
            renderer = rendered[chapter]
            if (renderer["order_verified"] is not True or renderer["count"] != len(slides)
                    or renderer["pptx_sha256"] != source_manifest[chapter, "pptx"]["sha256"]):
                raise ValueError("PPTX cached pixels lack original render/order binding")
            slide_units = views["pptx"]["units"]
            if sorted((u["physical_number"], u["slide_id"]) for u in slide_units) != list(enumerate(slides, 1)):
                raise ValueError("original PPTX presentation order differs")
            with pymupdf.open(lookup["pdf"]) as document:
                pages = {r["pdf_page"] for r in rows if r["chapter"] == chapter}
                if pages != set(range(1, len(document) + 1)):
                    raise ValueError("replay does not cover original PDF")
                for row in (r for r in selected if r["chapter"] == chapter):
                    page = row["pdf_page"]
                    decision = decisions[row["page_id"]]
                    action = decision["action"]
                    if action not in {"reread", "manual", "local_layout", "reuse_verified_body"}:
                        raise ValueError("unknown page disposition")
                    ref, = {r["unit_id"]: r for r in row["page_source_refs"] if r["unit_kind"] == "page"}.values()
                    src = document[page - 1]
                    scale = 2000 / max(src.rect.width, src.rect.height)
                    pixel_hash = digest(src.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png"))
                    image = evidence / f"original-images/chapter-{chapter}/pdf-{page:03d}.png"
                    history = read(evidence / f"chapter-{chapter}/review/page-{page:03d}.json")
                    if (history["chapter"], history["page"]) != (chapter, page) or pixel_hash != digest(image.read_bytes()) or pixel_hash != history["image_sha256"][0]:
                        raise ValueError("PDF pixel chain mismatch")
                    refs = {r["unit_id"]: r for r in row["page_source_refs"] if r["unit_kind"] == "slide"}
                    cached_slides = []
                    for slide in refs.values():
                        number = slide["physical_number"]
                        slide_image = evidence / f"original-images/chapter-{chapter}/pptx-{number:03d}.png"
                        slide_hash = digest(slide_image.read_bytes())
                        if len(refs) != 1 or slide_hash != history["image_sha256"][1]:
                            raise ValueError("PPTX review pixel binding is ambiguous")
                        cached_slides.append({"slide_id": slide["unit_id"], "image_sha256": slide_hash})
                    if not set(history["candidate_sha256"]).issubset(row["candidate_hashes"]):
                        raise ValueError("historical review concerns different candidate bytes")
                    steps = _steps(action == "reread")
                    item = {"item_id": row["page_id"], "chapter": chapter, "pdf_page": page,
                            "source_ref": ref, "bbox_normalized": [0, 0, 1, 1],
                            "image_path": str(image.relative_to(evidence)), "image_sha256": pixel_hash,
                            "local_comparison_slides": cached_slides, "candidate_sha256": row["candidate_hashes"],
                            "disposition": decision, "sendable": bool(steps), "steps": steps,
                            "recommended_max_wire_calls": len(steps),
                            "max_output_tokens": sum(s["max_output_tokens"] for s in steps)}
                    if action == "reuse_verified_body":
                        peer = decisions[decision["reuse_from"]]
                        if peer["action"] != "reread":
                            raise ValueError("reuse requires a representative review")
                        original = next(r for r in selected if r["page_id"] == peer["page_id"])
                        other = evidence / f"original-images/chapter-{original['chapter']}/pdf-{original['pdf_page']:03d}.png"
                        first, second = body_pixels(image), body_pixels(other)
                        if any(first[k] != second[k] for k in ("width", "height", "sha256_rgb")):
                            raise ValueError("two bodies do not have identical pixels")
                        item["duplicate_body"] = {"this_page": first, "representative": second}
                    items.append(item)
    steps = [step for item in items for step in item["steps"]]
    costs = evidence / "additional-budget-receipt.json"
    old = read(costs) if costs.is_file() else {}
    return {"schema_version": 2, "status": "live_pending_authorization", "authorization": auth,
            "receiver": {"origin": "https://api.deepseek.com", "model": "deepseek-flash",
                         "profile_model_id": "deepseek-flash-vision", "fallback": False},
            "scope": "Only the sendable PDF PNGs below. Verifier may also receive the new transcript of that image. No existing candidates, PPTX, original documents, cloud OCR or other pages.",
            "items": items, "other_page_ids_no_wire": sorted({r["page_id"] for r in rows} - {r["item_id"] for r in items}),
            "review_sha256": digest(review_path.read_bytes()) if review_path else None,
            "limits": {"max_total_wire_calls": sum(s["max_calls"] for s in steps),
                       "max_total_input_tokens": sum(s["max_input_tokens"] for s in steps),
                       "max_total_output_tokens": sum(s["max_output_tokens"] for s in steps),
                       "max_single_output": max((s["max_output_tokens"] for s in steps), default=0),
                       "max_concurrency": 1, "timeout_seconds_per_call": 120, "max_retries": 0},
            "cost": {"offline_model_calls": 0, "offline_tokens": 0, "previous_verification_usage": old.get("verification_reported_usage"),
                     "previous_transcription_actual_tokens": None},
            "isolation": "New temporary subject/data home and ledger; separate job per page under one shared batch cap. Never write to real subjects or publish or trigger indexing.",
            "stop_conditions": ["no matching explicit authorization", "source/pixels/plan/receiver or model changed",
                                "cannot bound wire input including image and prompt", "step or batch cap reached",
                                "cancelled or withdrawn", "unknown delivery remains unknown", "truncation or unverifiable output: manual review"],
            "model_calls": 0, "index_jobs": 0}
