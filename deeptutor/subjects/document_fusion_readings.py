"""Attach verified same-page readings to a fusion draft without changing its adopted text."""

from __future__ import annotations

from collections import defaultdict
import uuid
import logging

from deeptutor.subjects import document_fusion_contracts as contracts
from deeptutor.subjects import document_visual, material_reader, source_ocr, workbench_jobs
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)


def _readings(subject_id, document, metadata=None):
    by_page = defaultdict(list)
    current = source_ocr.current_ocr_identity()
    for variant in document["variants"]:
        mid = variant["material_id"]
        try:
            record = material_reader.get_material(subject_id, mid)[1]
            path = material_reader.resolve_material_file(subject_id, record)
            sha = record["sha256"]
            if sha != variant["source_sha256"] or source_ocr._sha(path) != sha:
                continue
        except (WorkbenchError, OSError):
            continue
        if variant["format"] == "pdf":
            for item in source_ocr.load_pdf_page_artifact_versions(path, full_sha=sha):
                if item["page_idx"] < 0 or any(
                    b.get("page_idx") != item["page_idx"] for b in item["blocks"]
                ):
                    continue
                if metadata is not None:
                    metadata[mid, item["page"], item["artifact_sha256"]] = {
                        "model": item.get("model"), "configuration": item.get("cache_identity"),
                        "artifact_sha256": item["artifact_sha256"], "engine": "pdf_page_ocr",
                    }
                text = item["text"]
                header = f"【PDF第{item['page']}页派生OCR，需人工核对】"
                if text.startswith(header):
                    text = text[len(header) :]
                by_page[mid, item["page"]].append(
                    (
                        text.strip(),
                        item["artifact_sha256"],
                        bool(
                            current
                            and source_ocr.page_cache_identity(current, sha, item["page"])
                            == item["cache_identity"]
                        ),
                        None,
                    )
                )
        else:
            for job in workbench_jobs.list_job_records(subject_id):
                meta = job.get("metadata") or {}
                if (
                    job["kind"] != "document_visual"
                    or meta.get("material_id") != mid
                    or meta.get("expected_source_sha256") != sha
                ):
                    continue
                targets = {
                    t["target_id"]: t
                    for t in document_visual._read_visual_targets(subject_id, job["job_id"], meta)
                    if t.get("target_id")
                }
                for item in document_visual._read_visual_results(subject_id, job["job_id"], meta):
                    if item.get("status") != "success" or item.get("render_source") not in {
                        "original_slide",
                        "embedded_slide_picture",
                    }:
                        continue
                    target = targets.get(item.get("target_id")) or {}
                    if (
                        target.get("page") != item.get("page")
                        or target.get("source_sha256") != sha
                        or (
                            target.get("render_source") != item.get("render_source")
                            and not (
                                target.get("reason") == "image_only"
                                and item.get("render_source") == "original_slide"
                                and item.get("bbox") is None
                            )
                        )
                    ):
                        continue
                    text = (item.get("text") or "").strip()
                    image_hash = str(item.get("input_sha256") or "")
                    if len(image_hash) != 64 or any(
                        c not in "0123456789abcdef" for c in image_hash
                    ):
                        continue
                    image = (
                        document_visual._visual_batches_root(subject_id, job["job_id"])
                        / "images"
                        / (image_hash + ".png")
                    )
                    if (
                        image.is_symlink()
                        or not image.is_file()
                        or source_ocr._sha(image) != image_hash
                    ):
                        continue
                    if text:
                        signature = contracts.digest(
                            "visual-reading", [item["input_sha256"], text, item["target_id"]]
                        )
                        if metadata is not None:
                            model_ref = meta.get("model_ref") or {}
                            metadata[mid, item["page"], signature] = {
                                "model": model_ref.get("model_id"), "configuration": model_ref.get("fingerprint"),
                                "artifact_sha256": image_hash, "engine": "document_visual",
                            }
                        by_page[mid, item["page"]].append(
                            (text, signature, False, item.get("bbox"))
                        )
    return by_page


def append_readings(subject_id, document, units, *, inventories=None):
    metadata = {}
    readings = _readings(subject_id, document, metadata)
    inventories = dict(inventories or {})
    originals = {}
    for variant in document["variants"]:
        record = material_reader.get_material(subject_id, variant["material_id"])[1]
        if record.get("sha256") == variant.get("source_sha256"):
            originals[variant["material_id"]] = material_reader.original_parser_pages(subject_id, record)
    added = 0
    for unit in units:
        for segment in unit["segments"]:
            for ref in segment["sources"]:
                # A reading of the entire page cannot supply a crop or a multi-page source.
                if (
                    ref.get("bbox")
                    or sum(r["variant_id"] == ref["variant_id"] for r in segment["sources"]) != 1
                ):
                    continue
                candidates = segment["candidates"]
                known = {(c["text"], tuple(c["source_unit_refs"][0].get("bbox") or []))
                         for c in candidates if c["variant_id"] == ref["variant_id"]
                         and len(c["source_unit_refs"]) == 1}
                original = originals.get(ref["material_id"], {}).get(ref["physical_number"])
                if original and len(original["text"]) <= contracts.MAX_TEXT:
                    match = next((c for c in candidates if c["variant_id"] == ref["variant_id"]
                                  and c["text"] == original["text"]
                                  and all(not r.get("bbox") for r in c["source_unit_refs"])), None)
                    meta = {key: original[key] for key in
                            ("engine", "model_version", "parser_signature", "artifact_sha256")}
                    if not match:
                        from deeptutor.subjects import document_candidate_quality, document_content_inventory, document_state
                        key = (ref["variant_id"], ref["unit_id"])
                        if key not in inventories and (ref["variant_id"], ref["physical_number"]) not in inventories:
                            mid = ref["material_id"]
                            record = material_reader.get_material(subject_id, mid)[1]
                            snapshot = document_state.pinned_revision(subject_id, record) or {}
                            inventory = document_content_inventory.material_inventory(subject_id, mid, record, snapshot)
                            for row in inventory.get("units") or []:
                                number = row["source_ref"].get("physical_number")
                                inventories[ref["variant_id"], number] = row
                            inventories[key] = inventories.get((ref["variant_id"], ref["physical_number"]), {})
                        source_inventory = inventories.get(key, inventories.get((ref["variant_id"], ref["physical_number"]), {}))
                        assessment = document_candidate_quality.assess(candidate_id="", text=original["text"],
                            inventory={**source_inventory, "source_ref":ref}, source_refs=[ref])
                        match = contracts.candidate({
                            "method": "parse_candidate", "variant_id": ref["variant_id"],
                            "source_unit_refs": [ref], "source_signature": original["artifact_sha256"],
                            "text": original["text"], "quality_assessment": assessment, "quality_flags": ["original_parser", "needs_review"],
                        }, segment_id=segment["segment_id"], logical_unit_id=unit["logical_unit_id"])
                        candidates.append(match)
                        known.add((original["text"], ()))
                        added += 1
                    if match.get("parser_origin") != meta:
                        match["parser_origin"] = meta
                        added += 1
                for text, signature, matches, bbox in sorted(
                    readings.get((ref["material_id"], ref["physical_number"]), []),
                    key=lambda row: (not row[2], row[1]),
                ):
                    info = metadata.get((ref["material_id"], ref["physical_number"], signature)) or {}
                    existing = next((c for c in candidates if c["method"] == "cached_ocr"
                                     and c["variant_id"] == ref["variant_id"] and c["source_signature"] == signature), None)
                    if info and existing and existing.get("reading_origin") != info:
                        existing["reading_origin"] = info
                        added += 1
                    if (
                        not text
                        or (text, tuple(bbox or [])) in known
                        or len(text) > contracts.MAX_TEXT
                    ):
                        continue
                    candidate = contracts.candidate(
                        {
                            "method": "cached_ocr", "reading_origin": info,
                            "variant_id": ref["variant_id"],
                            "source_unit_refs": [{**ref, "bbox": bbox}],
                            "source_signature": signature,
                            "text": text,
                            "quality_flags": [
                                "needs_review",
                                "current_ocr" if matches else "historical_ocr",
                            ],
                        },
                        segment_id=segment["segment_id"],
                        logical_unit_id=unit["logical_unit_id"],
                    )
                    candidates.append(candidate)
                    known.add((text, tuple(bbox or [])))
                    added += 1
    return added


def refresh(subject_id, document_id):
    from deeptutor.subjects import document_fusion as fusion, document_pairs

    _, document, doc = fusion._current_fusion(subject_id, document_id)
    if not doc.get("candidate_digest") or fusion._stale(
        doc,
        document,
        document_pairs.document_view(
            subject_id,
            document,
            state=document_pairs.read_state(subject_id),
            include_alignment=False,
        ),
    ):
        return 0
    added = append_readings(subject_id, document, doc["units"])
    if not added:
        return 0
    with fusion._transaction(subject_id):
        state, current_pair, current = fusion._current_fusion(subject_id, document_id)
        if (
            current["revision"] != doc["revision"]
            or current_pair["revision"] != document["revision"]
        ):
            return 0
        current["units"] = doc["units"]
        current["candidate_digest"] = contracts.digest("fusion-candidates", current["units"])
        current["summary"] = contracts.public_projection(current["units"])
        fusion._write(
            subject_id,
            fusion.read_state(subject_id),
            current,
            request_id=str(uuid.uuid4()),
            digest=current["candidate_digest"],
            result={"added": added},
        )
    return added


def refresh_materials(subject_id, material_ids):
    from deeptutor.subjects import document_pairs

    pairs = document_pairs.read_state(subject_id)["documents"]
    for pair in pairs:
        if not pair.get("dissolved_at") and any(
            v["material_id"] in material_ids for v in pair["variants"]
        ):
            try:
                refresh(subject_id, pair["document_id"])
            except (WorkbenchError, OSError):
                logger.warning("Could not attach completed readings to a pair", exc_info=True)


def original_pixels(subject_id, document_id, material_id, page):
    from deeptutor.subjects import document_fusion, visual_regions

    _, document, _ = document_fusion._current_fusion(subject_id, document_id)
    variant = next((v for v in document["variants"] if v["material_id"] == material_id), None)
    if not variant or page < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择当前配对中的原页。")
    record = material_reader.get_material(subject_id, material_id)[1]
    path = document_visual.document_recognition._verify_source(
        subject_id, record, expected_sha=variant["source_sha256"]
    )
    if variant["format"] == "pptx":
        for target in visual_regions.inventory(subject_id, record, {}, path):
            if target["page"] == page and target["render_source"] == "embedded_slide_picture":
                pixels = visual_regions.render(path, target)
                if pixels:
                    return pixels, "picture"
    evidence = document_visual.render_region_evidence(path, source_ref=variant, page=page)
    return evidence["image_bytes"], "page"


def annotate_sources(subject_id, document, units):
    """Decorate absent source columns on reads, including fusion files written before this feature."""
    from deeptutor.subjects import material_catalog, material_pages

    facts = {}
    variants = {v["material_id"]: v for v in document["variants"]}
    for unit in units:
        for segment in unit["segments"]:
            present = {c["variant_id"] for c in segment["candidates"]}
            states = {}
            for ref in segment["sources"]:
                if ref["variant_id"] in present:
                    continue
                mid = ref["material_id"]
                if mid not in facts:
                    try:
                        record, _, _ = material_catalog.find_material(subject_id, mid)
                        rows = (
                            material_pages._source_facts(subject_id, record)
                            if record["sha256"] == variants[mid]["source_sha256"]
                            else []
                        )
                    except (WorkbenchError, OSError, KeyError):
                        rows = []
                    facts[mid] = {r.get("page") or r.get("slide"): r for r in rows}
                fact = facts[mid].get(ref["physical_number"], {})
                if fact.get("facts_known") and fact.get("has_visible_content") is False:
                    state = "blank"
                elif fact.get("has_image") and not fact.get("has_text"):
                    state = "imageOnly"
                else:
                    state = "noReading"
                states[ref["variant_id"]] = state
            segment["source_readiness"] = states
