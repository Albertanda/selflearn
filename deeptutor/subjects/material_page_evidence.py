"""Read-only page drafts from source-bound visual and layout receipts.

Only ingestion writes. Reading, comparing and reopening a material never sends a
request or changes its current text, page decisions or published revision.
"""

from __future__ import annotations

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import unicodedata

from deeptutor.subjects import json_store, material_reader, store
from deeptutor.subjects.errors import StorageCorruptError
from deeptutor.subjects.workbench_errors import WorkbenchError


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _json_digest(value):
    return digest(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    )


def _source(sid, record):
    source = material_reader.resolve_material_file(sid, record)
    if source.suffix.lower() != ".pdf" or material_reader._sha(source) != record.get("sha256"):
        raise ValueError("source_identity_mismatch")
    return source


def _directory(sid, record):
    root = store.subject_dir(sid)
    sha = record.get("sha256") or ""
    if not re.fullmatch("[0-9a-f]{64}", sha):
        raise ValueError("invalid_source_digest")
    mid = json_store.safe_segment(record["material_id"])
    return json_store.confined(root, root / "document_page_evidence" / mid / sha)


def reading_status(texts, page):
    text = " ".join(t.strip() for t in texts if t.strip()).strip()
    if not text:
        return "empty_receipt"
    if re.fullmatch(rf"(?:page\s*{page}|第\s*{page}\s*页|{page})[.:。]?", text, re.I):
        return "page_marker"
    if re.fullmatch(
        r"(?:method|step|exercise|question|problem|q)\s*[0-9ivx]+[.:]?|(?:方法|步骤|例题|题)\s*[\d一二三四五六七八九十]+[.。:：]?",
        text,
        re.I,
    ):
        return "heading_only"
    return "readable"


def _store(sid, record, page, texts, provenance, geometry=None):
    texts = [t.strip() for t in texts if isinstance(t, str) and t.strip()]
    reading = dict(
        page=page,
        source_sha256=record["sha256"],
        material_id=record["material_id"],
        blocks=texts,
        provenance=provenance,
    )
    if geometry is not None:
        reading["geometry"] = geometry
    key = _json_digest(reading)
    root = _directory(sid, record)
    folder = json_store.confined(root, root / str(page))
    json_store.make_directory(folder)
    path = json_store.confined(folder, folder / (key + ".json"))
    if path.is_file():
        try:
            if json_store.read_object(path, default={}) == reading:
                return key
        except StorageCorruptError:
            pass
    json_store.atomic_write_object(path, reading)
    return key


def import_visual(sid, record, receipt, *, receipt_sha256):
    """Import a trusted historical full-page receipt after independently rendering its pixels."""
    from deeptutor.subjects import courseware_preparation, courseware_receipts, document_visual

    source = _source(sid, record)
    data = Path(receipt).read_bytes()
    if digest(data) != receipt_sha256:
        raise ValueError("receipt_digest_mismatch")
    row = json.loads(data)
    page = row.get("page")
    if (
        row.get("mode") != "page"
        or row.get("bbox") is not None
        or type(page) is not int
        or page < 1
        or row.get("status") != "received"
        or row.get("finish") != "stop"
    ):
        raise ValueError("not_completed_full_page")
    if any(row.get(field) != record["sha256"] for field in ("source_sha256", "pdf_sha256")):
        raise ValueError("source_identity_mismatch")
    if (
        row.get("prompt_sha256")
        not in {
            digest(prompt.encode())
            for prompt in (
                courseware_preparation.PAGE_BODY_PROMPT,
                courseware_preparation.TRANSCRIPT_ONLY_PROMPT,
            )
        }
        or row.get("user_prompt") != f"Transcribe the visible page {page}."
        or not row.get("model")
        or not row.get("fingerprint")
    ):
        raise ValueError("unknown_transcript_request")
    png, width, height = document_visual._pdf_page_png(source, page=page, bbox=None)
    if digest(png) != row.get("image_sha256") or row.get("image_size") != [width, height]:
        raise ValueError("wrong_page_pixels")
    decoded = courseware_receipts.decode_page(row.get("text"), structured=True)
    if (not decoded.transcript or decoded.issue) and str(row.get("text") or "").strip():
        raise ValueError("unreadable_transcript_receipt")
    paragraphs = re.split(r"\n\s*\n", decoded.transcript)
    provenance = dict(
        kind="page_image",
        model=row["model"],
        config=row["fingerprint"],
        image_sha256=row["image_sha256"],
        receipt=receipt_sha256,
        prompt_sha256=row["prompt_sha256"],
        scope="page",
    )
    key = _store(sid, record, page, paragraphs, provenance)
    # P0-B: a formula-bearing page gets a review-only draft. This writes no
    # material-text pointer and is tolerant of ordinary prose pages.
    from deeptutor.subjects import formula_review
    formula_review.register_visual(
        sid, record, page, decoded.transcript,
        {"model": row["model"], "fingerprint": row["fingerprint"],
         "receipt": receipt_sha256, "image_sha256": row["image_sha256"],
         "prompt_sha256": row["prompt_sha256"], "scope": "page"},
    )
    return key


def import_layout(sid, record, *, raw, upload, upload_sha256, first, pages):
    """Bind a complete or split layout archive to actual pages in the original PDF."""
    import pymupdf

    from deeptutor.services.parsing.cache import load_ir

    source = _source(sid, record)
    raw, upload = Path(raw), Path(upload)
    if material_reader._sha(upload) != upload_sha256 or type(first) is not int or first < 1:
        raise ValueError("upload_identity_mismatch")
    origins = list(raw.glob("*_origin.pdf"))
    lists = list(raw.glob("*_content_list.json"))
    if len(origins) != 1 or len(lists) != 1 or not (raw / "full.md").is_file():
        raise ValueError("layout_artifacts_missing")
    receipt = digest(lists[0].read_bytes())
    layout = json.loads((raw / "layout.json").read_bytes())
    signature = (
        f"mineru/{layout.get('_backend') or 'unknown'}/{layout.get('_version_name') or 'unknown'}"
    )
    md, blocks, _ = load_ir(raw)
    rows = defaultdict(list)
    for block in material_reader._blocks_from_ir(md, blocks):
        if type(block.get("page")) is int:
            rows[block["page"]].append(block["text"])
    result = {}
    with (
        pymupdf.open(source) as original,
        pymupdf.open(upload) as sent,
        pymupdf.open(origins[0]) as returned,
    ):
        if len(sent) != len(returned) or first + len(sent) - 1 > len(original):
            raise ValueError("layout_page_count_mismatch")
        for page in sorted(set(pages)):
            if type(page) is not int or not first <= page < first + len(sent):
                raise ValueError("layout_page_identity_mismatch")
            local = page - first

            def image_id(pdf_page):
                pix = pdf_page.get_pixmap(alpha=False)
                return _json_digest([pix.width, pix.height, digest(pix.samples)])

            image = image_id(original[page - 1])
            if image != image_id(sent[local]) or image != image_id(returned[local]):
                raise ValueError(f"layout_page_pixels_mismatch:{page}")
            result[page] = _store(
                sid,
                record,
                page,
                rows[local + 1],
                dict(
                    kind="layout",
                    model=signature,
                    config=signature,
                    receipt=receipt,
                    image_sha256=image,
                    upload_sha256=upload_sha256,
                    first=first,
                    local_page=local + 1,
                    scope="page",
                ),
            )
    return result


def import_local_layout(sid, record, receipt, *, page_identity, model, receipt_sha256):
    """Recover local Paddle layout output only when the renderer and source page reproduce its input."""
    import math

    import pymupdf

    source = _source(sid, record)
    data = Path(receipt).read_bytes()
    row = json.loads(data)
    page = page_identity.get("source_page")
    if (
        digest(data) != receipt_sha256
        or type(page) is not int
        or page < 1
        or not model
        or page_identity.get("source_sha256") != record["sha256"]
        or page_identity.get("rendered_pdf_sha256") != record["sha256"]
        or Path(str(row.get("input_path"))).name != page_identity.get("filename")
    ):
        raise ValueError("local_layout_identity_mismatch")
    with pymupdf.open(source) as original:
        if page > len(original):
            raise ValueError("local_layout_page_mismatch")
        pix = original[page - 1].get_pixmap(
            matrix=pymupdf.Matrix(1.8, 1.8), colorspace=pymupdf.csRGB, alpha=False
        )
        image = digest(pix.tobytes("png"))
    if (
        image != page_identity.get("image_sha256")
        or pix.width != row.get("width")
        or pix.height != row.get("height")
    ):
        raise ValueError("local_layout_pixels_mismatch")
    parsed = [
        b for b in row.get("parsing_res_list", [])
        if isinstance(b, dict) and isinstance(b.get("block_content"), str)
    ]
    blocks = [b["block_content"] for b in parsed]
    width, height = float(row.get("width") or pix.width), float(row.get("height") or pix.height)
    geometry = []
    for index, b in enumerate(parsed):
        box = b.get("block_bbox")
        if (not isinstance(box, (list, tuple)) or len(box) != 4 or not width or not height
                or not all(type(value) in (int, float) and math.isfinite(value) for value in box)
                or not (0 <= box[0] < box[2] <= width and 0 <= box[1] < box[3] <= height)):
            continue
        norm = [round(value / (height if i % 2 else width), 7) for i, value in enumerate(box)]
        if norm[0] < norm[2] and norm[1] < norm[3]:
            geometry.append({"block_index": index, "text": b["block_content"], "bbox": norm,
                             "label": str(b.get("block_label") or "")})
    return _store(
        sid,
        record,
        page,
        blocks,
        dict(
            kind="local_layout",
            model="PaddleOCR",
            config=_json_digest(model),
            image_sha256=image,
            receipt=receipt_sha256,
            scope="page",
        ),
        geometry=geometry,
    )


def versions(sid, record, page):
    if type(page) is not int or page < 1:
        return []
    root = _directory(sid, record)
    directory = json_store.confined(root, root / str(page))
    result = []
    for file in sorted(directory.glob("*.json")):
        if not re.fullmatch("[0-9a-f]{64}", file.stem):
            continue
        try:
            row = json_store.read_object(json_store.confined(root, file), default={})
        except StorageCorruptError:
            continue
        if (
            _json_digest(row) != file.stem
            or row.get("source_sha256") != record["sha256"]
            or row.get("material_id") != record["material_id"]
            or row.get("page") != page
        ):
            continue
        result.append(dict(**row, candidate_id="archive:" + file.stem))
    return result


def _normalized(text):
    # Preserve case, units, signs, numbers and subscripts. Collapse layout whitespace only.
    plain = unicodedata.normalize("NFC", text)
    # Fullwidth punctuation commonly differs between text layers and OCR. Retain operators,
    # superscripts, decimal points, commas and minus signs as distinct evidence.
    plain = plain.translate(str.maketrans({"（": "(", "）": ")", "，": ",", "：": ":", "；": ";"}))
    plain = re.sub(
        r"\$(?!\$)([^$\n]+)\$(?!\$)|\\\(([^\n]*?)\\\)",
        lambda m: m.group(1) or m.group(2) or "",
        plain,
    )
    plain = re.sub(r"([_^])\s*\{\s*([a-zA-Z0-9])\s*\}", r"\1\2", plain)
    plain = re.sub(r"(?<=[\u3400-\u9fff])——(?=[\u3400-\u9fff])", "", plain)
    plain = plain.replace("−", "-")
    plain = re.sub(r"(?<=[A-Za-z])\s+(?=[A-Za-z])", "␠", plain)
    return "".join(plain.split())


def _parts(block):
    # Bound sentences within their own source block. Table cells stay intact so values cannot
    # detach from their original headers and axes. Numeric dots/inequalities stay significant.
    if "<table" in block or re.search(r"^\s*\|", block, re.M):
        return [block]
    segments = re.split(
        r"(?<=[。？！])|(?<=[\u3400-\u9fff）)]，)(?=[\u3400-\u9fff])|(?<=[a-z)]\.) (?=[A-Z])|\n(?=\s*(?:\d+[.)]|[一二三四五六七八九十]+、|[A-Z][a-z]))|(?<=[）)])\n(?=[\u3400-\u9fff])",
        block,
    )
    return list(dict.fromkeys(p.strip() for p in [block, *segments] if p.strip()))


def review(sid, record, unit, *, entries=None):
    page = unit.get("page")
    candidates = versions(sid, record, page) if entries is None else entries
    if not candidates:
        return None
    previous = unit.get("text") or ""
    protected = (
        unit.get("review_state") in {"confirmed", "excluded"}
        or unit.get(
            "recovery_manual_body", unit.get("current_version", {}).get("origin") == "user_edit"
        )
        or unit.get("review_blocks")
    )
    normalized = _normalized(previous)
    candidates = sorted(
        candidates, key=lambda r: (r["provenance"]["kind"], r["provenance"]["receipt"])
    )
    candidate_texts = [(row, _normalized("\n".join(row["blocks"]))) for row in candidates]
    baseline = unit.get("current_blocks") or unit.get("parse_blocks") or []
    placement = defaultdict(set)
    support = defaultdict(set)
    proposals = []
    for row in candidates:
        if protected or row["provenance"].get("independent") is False:
            continue
        # Only append anchored blocks found independently in the page image transcription.
        # A non-empty existing paragraph with a different value stays in candidate review.
        empty = not normalized or re.fullmatch(
            r"(?i:(?:page|method|step|exercise|question)?\d+[.:]?)", normalized
        )
        source_blocks = row["blocks"]
        if not empty:
            current_blocks = [
                _normalized(b["text"])
                for b in (unit.get("current_blocks") or unit.get("parse_blocks") or [])
            ]
            # Only insert between two unchanged neighbouring anchors. Replacing an
            # incompatible value would require removing an existing block.
            sequence = [_normalized(b) for b in source_blocks]
            gaps = []
            for index, (left, right) in enumerate(zip(current_blocks, current_blocks[1:]), 1):
                if (
                    len(left) < 8
                    or len(right) < 8
                    or current_blocks.count(left) != 1
                    or current_blocks.count(right) != 1
                    or sequence.count(left) != 1
                    or sequence.count(right) != 1
                ):
                    continue
                lo, hi = sequence.index(left) + 1, sequence.index(right)
                gaps.extend(source_blocks[lo:hi])
                for block in source_blocks[lo:hi]:
                    for part in _parts(block):
                        placement[_normalized(part)].add(index)
            source_blocks = gaps
        additions = []
        for paragraph in (part for block in source_blocks for part in _parts(block)):
            key = _normalized(paragraph)
            if len(key) < 8 or key in normalized or any(key == _normalized(a) for a in additions):
                continue
            structured = (
                "<table" in paragraph
                or "~~~" in paragraph
                or chr(96) * 3 in paragraph
                or re.search(r"^\s*\|", paragraph, re.M)
            )
            backers = {
                other["candidate_id"]
                for other, text in candidate_texts
                if other["provenance"]["kind"] != row["provenance"]["kind"]
                and other["provenance"].get("independent") is not False
                and other["provenance"].get("receipt") != row["provenance"].get("receipt")
                and key in text
                and (not structured or paragraph in other["blocks"])
            }
            if backers:
                if empty:
                    placement[key].add(len(baseline))
                support[key].update({row["candidate_id"], *backers})
                additions.append(paragraph)
        proposals.append(additions)
    # Resolve each corroborated passage inside one full reading. This retains a short
    # heading even when another parser merged it into a neighbouring paragraph.
    supported = {_normalized(part): part for proposal in proposals for part in proposal}
    displays = []
    for _, page_text in candidate_texts:
        spans = []
        for key, part in supported.items():
            start = page_text.find(key)
            if start >= 0 and page_text.find(key, start + 1) < 0:
                spans.append((start, start + len(key), part))
        chosen = []
        for start, end, part in sorted(spans, key=lambda s: (-len(_normalized(s[2])), s[0])):
            if all(end <= a or start >= b for a, b, _ in chosen):
                chosen.append((start, end, part))
        displays.append([part for _, _, part in sorted(chosen)])
    additions = max(displays, key=lambda parts: sum(map(len, parts)), default=[])
    proposals = [
        {
            "text": part,
            "insert_at": next(iter(placement[_normalized(part)])),
            "source_ids": sorted(support[_normalized(part)]),
        }
        for part in additions
        if len(placement[_normalized(part)]) == 1
    ]
    return {
        "merge_id": (
            "supplement:"
            + _json_digest([record["revision"], record["sha256"], page, baseline, proposals])
        )
        if proposals
        else None,
        "supported_spans": proposals,
        "additions": [item["text"] for item in proposals],
        "readings": [
            {
                "candidate_id": r["candidate_id"],
                "source": r["provenance"],
                "text": "\n\n".join(r["blocks"]),
            }
            for r in candidates
        ],
        "page": page,
    }


def adoptable(sid, record, page, candidate_id):
    from deeptutor.subjects import pdf_page_candidates

    reading = next(
        (row for row in versions(sid, record, page) if row["candidate_id"] == candidate_id), None
    )
    if not reading or reading_status(reading["blocks"], page) != "readable":
        return None
    rows = material_reader._blocks_from_ir(
        "", [{"type": "text", "text": text, "page_idx": page - 1} for text in reading["blocks"]]
    )
    for i, block in enumerate(rows):
        block["id"] = f"reading_{candidate_id[8:24]}_{i}"
    result = pdf_page_candidates._candidate(
        sid,
        record,
        page,
        "document_parse" if reading["provenance"]["kind"] == "layout" else "page_ocr",
        candidate_id,
        reading["provenance"]["receipt"],
        rows,
    )
    return {**result, "candidate_id": candidate_id}


def adopt_supplement(sid, record, unit, live, candidate_id):
    from deeptutor.subjects import pdf_page_candidates

    current = for_preview(sid, record, unit, live)
    if not current or current["merge_id"] != candidate_id:
        return None
    page = unit["page"]
    base = unit.get("current_blocks") or unit.get("parse_blocks") or []
    if unit.get("text") and not base:
        return None
    new_blocks = []
    spans = current["supported_spans"]
    for index in range(len(base) + 1):
        for span in (s for s in spans if s["insert_at"] == index):
            new_blocks.append(
                {
                    "id": "supp_" + _json_digest([page, span])[:24],
                    "text": span["text"],
                    "page": page,
                    "slide": None,
                    "kind": "text",
                    "origin": "page_supplement",
                }
            )
        if index < len(base):
            new_blocks.append(dict(base[index]))
    result = pdf_page_candidates._candidate(
        sid, record, page, "page_supplement", candidate_id, _json_digest(spans), new_blocks
    )
    return {**result, "candidate_id": candidate_id, "supported_spans": spans}


def verify_source(sid, record):
    from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

    try:
        return _source(sid, record)
    except (OSError, ValueError) as exc:
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED) from exc


def index(sid, record):
    if Path(str(record.get("filename") or "")).suffix.lower() != ".pdf":
        return {}
    root = _directory(sid, record)
    if not root.is_dir():
        return {}
    try:
        verify_source(sid, record)
    except (OSError, ValueError, RuntimeError, WorkbenchError):
        return {}
    return {
        int(d.name): sorted(
            p.stem for p in d.glob("*.json") if re.fullmatch("[a-f0-9]{64}", p.stem)
        )
        for d in root.iterdir()
        if not d.is_symlink() and d.is_dir() and re.fullmatch("[1-9][0-9]*", d.name)
    }


def for_preview(sid, record, unit, live):
    """Use the same representation for the normal job store and imported historical receipts."""
    entries = versions(sid, record, unit.get("page"))
    for row in live:
        if row.get("source_sha256") != record["sha256"] or row.get("page") != unit.get("page"):
            continue
        entries.append(
            {
                "candidate_id": row["candidate_id"],
                "blocks": [b["text"] for b in row["blocks"]],
                "provenance": {
                    "kind": "layout" if row["source_kind"] == "document_parse" else "page_image",
                    "model": row["source_kind"],
                    "scope": "page",
                    "receipt": row["artifact_sha256"],
                    "independent": row["source_kind"] != "document_visual",
                },
                "blocked": row["risk"] == "error" or row["document_review"],
            }
        )
    if not entries:
        return None
    clean = []
    unavailable = []
    for row in entries:
        status = reading_status(row["blocks"], unit["page"])
        if row.get("blocked") or status != "readable":
            unavailable.append(
                {
                    "candidate_id": row["candidate_id"],
                    "source": row["provenance"],
                    "text": "\n\n".join(row["blocks"]),
                    "blocked": True,
                    "status": status if status != "readable" else "needs_edit",
                }
            )
        else:
            clean.append(row)
    result = review(sid, record, unit, entries=clean) or {
        "page": unit["page"],
        "merge_id": None,
        "additions": [],
        "supported_spans": [],
        "readings": [],
    }
    result["readings"].extend(unavailable)
    return result
