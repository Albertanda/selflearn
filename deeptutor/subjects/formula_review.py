"""P0-B formula-line evidence, draft decisions and server-side digest.

The module is deliberately narrower than a document publisher: it never writes a
material-text pointer. It binds a page's native PDF row geometry and a validated
historical visual receipt to a small draft; ``material_text.confirm_textbook``
is still the only path that commits the draft to a formal revision.

No page number, material id, expected value or answer is hard-coded here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

import pymupdf

from deeptutor.subjects import json_store, material_reader, store

SCHEMA_VERSION = 1
POLICY_REVISION = "p0b-formula-review-v2"
STATE_NAME = "formula_reviews.json"
DECISIONS = ("keep", "replace", "exclude", "unresolved")
_NUMBER = r"[+-]?\d+(?:\.\d+)?"
_CONDITION = re.compile(rf"(?P<lower>{_NUMBER})\s*(?P<lop>[≤<])\s*[xX]\s*(?P<rop>[≤<])\s*(?P<upper>{_NUMBER})")
_GE = re.compile(rf"[xX]\s*(?P<op>≥|>)\s*(?P<lower>{_NUMBER})")
_LT = re.compile(rf"[xX]\s*(?P<op>≤|<)\s*(?P<upper>{_NUMBER})")
_FRAC = re.compile(r"\\frac\s*\{\s*([+-]?\d+)\s*\}\s*\{\s*(\d+)\s*\}")
_JUMP = re.compile(r"\(?\s*\\text\s*\{\s*(跳跃|jump)\s*\}\s*" + _FRAC.pattern + r"\s*\)?")
_ROW_TRAIL = re.compile(r"\\\\\s*$")
_FUNCTION_HEADER = re.compile(r"[A-Za-z][A-Za-z0-9]*\([xX]\)=")
_CASES = re.compile(r"\\begin\{(?:cases|array)\}")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _source(sid: str, record: Mapping[str, Any]) -> Path:
    source = material_reader.resolve_material_file(sid, record)
    if source.suffix.lower() != ".pdf" or material_reader._sha(source) != record.get("sha256"):
        raise ValueError("source_identity_mismatch")
    return source


def _root(sid: str, record: Mapping[str, Any]) -> Path:
    base = store.subject_dir(sid)
    mid = json_store.safe_segment(str(record["material_id"]))
    return json_store.confined(base, base / "document_page_evidence" / mid / str(record["sha256"]))


def _state_path(sid: str, record: Mapping[str, Any]) -> Path:
    return json_store.confined(_root(sid, record), _root(sid, record) / STATE_NAME)


def _empty() -> dict:
    return {"schema_version": SCHEMA_VERSION, "pages": {}}


def _read(sid: str, record: Mapping[str, Any]) -> dict:
    path = _state_path(sid, record)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION or not isinstance(value.get("pages"), dict):
        raise json_store.corrupt_error(STATE_NAME, "公式草稿结构非法")
    return value


def _write(sid: str, record: Mapping[str, Any], value: dict) -> None:
    path = _state_path(sid, record)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, value)


def _native_rows(source: Path, page: int, header: str) -> list[dict]:
    with pymupdf.open(source) as pdf:
        if page < 1 or page > pdf.page_count:
            return []
        doc_page = pdf.load_page(page - 1)
        text_blocks = doc_page.get_text("dict").get("blocks") or []
        drawings = list(doc_page.get_drawings())
        rect = doc_page.rect
        rows = []
        headers = []
        for block in text_blocks:
            if block.get("type") != 0:
                continue
            lines = []
            for line in block.get("lines") or []:
                text = "".join(span.get("text") or "" for span in line.get("spans") or []).strip()
                if text:
                    lines.append({"text": text, "bbox": list(line.get("bbox") or [])})
            if not lines:
                continue
            for line in lines:
                if _header_key(line["text"]) == header and len(lines) == 1:
                    headers.append(line["bbox"])
            matches = [line for line in lines if _condition(line["text"]) is not None]
            if len(matches) != 1:
                continue
            condition_line = matches[0]
            condition_text = condition_line["text"]
            condition = _condition(condition_text)
            left = [line for line in lines if line is not condition_line and line["bbox"][2] <= condition_line["bbox"][0] + 1]
            right = [line for line in lines if line is not condition_line and line["bbox"][0] >= condition_line["bbox"][2] - 1]
            left = sorted(left, key=lambda row: (row["bbox"][1], row["bbox"][0]))
            right = sorted(right, key=lambda row: (row["bbox"][1], row["bbox"][0]))
            if len(left) + len(right) + 1 != len(lines):
                continue
            value = None
            fraction = None
            if len(left) == 2:
                fraction = _native_fraction(drawings, *left)
                if fraction:
                    value = {"numerator": left[0]["text"], "denominator": left[1]["text"]}
            elif len(left) == 1 and re.fullmatch(_NUMBER, left[0]["text"]):
                value = {"integer": left[0]["text"]}
            if value is None:
                continue
            note = None
            note_label = None
            note_fraction = None
            if right:
                # The annotation must also be a genuine fraction: the label
                # and two digits by themselves cannot certify a ratio.
                annotation = next((line for line in right if re.fullmatch(r"\(?\s*(跳跃|jump)", line["text"])), None)
                numbers = [dict(line, text=line["text"].rstrip(") ").strip()) for line in right if line is not annotation]
                if not annotation or len(numbers) != 2:
                    continue
                note_fraction = _native_fraction(drawings, *numbers)
                if not note_fraction:
                    continue
                note_label = annotation["text"].lstrip("( ").strip()
                note = {"numerator": numbers[0]["text"], "denominator": numbers[1]["text"]}
            bbox = [
                min(line["bbox"][0] for line in lines), min(line["bbox"][1] for line in lines),
                max(line["bbox"][2] for line in lines), max(line["bbox"][3] for line in lines),
            ]
            normalized_bbox = [
                round(bbox[0] / rect.width, 6), round(bbox[1] / rect.height, 6),
                round(bbox[2] / rect.width, 6), round(bbox[3] / rect.height, 6),
            ]
            rows.append({
                "condition": condition,
                "condition_text": condition_text,
                "value": value,
                "fraction": fraction,
                "note": note,
                "note_label": note_label,
                "note_fraction": note_fraction,
                "bbox_pt": [round(v, 3) for v in bbox],
                "bbox": normalized_bbox,
                "baseline": round(condition_line["bbox"][1], 3),
                "raw_text": " ".join(line["text"] for line in lines),
                "native_lines": lines,
            })
        rows.sort(key=lambda row: (row["bbox_pt"][1], row["bbox_pt"][0]))
        # Avoid combining two nearby equations by collecting arbitrary rows
        # across a column. A supported group has one independent source label,
        # left of the first column and beside the group.
        if len(headers) != 1 or len(rows) < 2:
            return []
        header_box = headers[0]
        if (header_box[2] > min(row["bbox_pt"][0] for row in rows)
                or not rows[0]["bbox_pt"][1] <= header_box[1] <= rows[-1]["bbox_pt"][3]):
            return []
        # Reject multi-column layouts and large inter-formula gaps.
        for before, after in zip(rows, rows[1:]):
            a, b = before["bbox_pt"], after["bbox_pt"]
            height = max(a[3] - a[1], b[3] - b[1])
            if abs(a[0] - b[0]) > height or not 0 < b[1] - a[1] <= 3 * height:
                return []
        return rows


def _native_fraction(drawings, numerator, denominator):
    if not (re.fullmatch(r"[+-]?\d+", numerator["text"])
            and re.fullmatch(r"\d+", denominator["text"])
            and int(denominator["text"])):
        return None
    a, b = numerator["bbox"], denominator["bbox"]
    if len(a) != 4 or len(b) != 4 or a[1] >= b[1]:
        return None
    # The digit glyph boxes may overlap vertically (font ascender/descender).
    # A rule must run through both digit columns between their glyph centers.
    y_min, y_max = (a[1] + a[3]) / 2, (b[1] + b[3]) / 2
    bars = []
    for drawing in drawings:
        rect = drawing.get("rect")
        if rect is None:
            continue
        x0, y0, x1, y1 = rect
        width = max(a[2], b[2]) - min(a[0], b[0])
        if (y1 - y0 <= 1.5 and 0 < x1 - x0 <= width + 4
                and y_min <= (y0 + y1) / 2 <= y_max
                and x0 <= min((a[0] + a[2]) / 2, (b[0] + b[2]) / 2)
                and x1 >= max((a[0] + a[2]) / 2, (b[0] + b[2]) / 2)):
            bars.append([round(v, 3) for v in rect])
    if len(bars) != 1:
        return None
    return {"numerator_bbox": [round(v, 3) for v in a],
            "denominator_bbox": [round(v, 3) for v in b],
            "bar_bbox": bars[0], "structural_evidence": "native_drawing"}


def _header_key(text: str) -> str:
    return re.sub(r"[\s_{}]", "", text)


def _number(text: str) -> int | str:
    return text if "." in text else int(text)


def _condition(text: str) -> dict | None:
    normalized = str(text or "").strip().replace("−", "-")
    for command, glyph in ((r"\\(?:leq|le)(?![A-Za-z])|<=", "≤"),
                           (r"\\(?:geq|ge)(?![A-Za-z])|>=", "≥"),
                           (r"\\lt(?![A-Za-z])", "<"), (r"\\gt(?![A-Za-z])", ">")):
        normalized = re.sub(command, glyph, normalized)
    match = _CONDITION.fullmatch(normalized)
    if match:
        return {
            "lower": _number(match["lower"]), "upper": _number(match["upper"]),
            "left_closed": match["lop"] == "≤", "right_closed": match["rop"] == "≤",
        }
    ge = _GE.fullmatch(normalized)
    if ge:
        return {"lower": _number(ge["lower"]), "upper": None, "left_closed": ge["op"] == "≥", "right_closed": False}
    lt = _LT.fullmatch(normalized)
    if lt:
        return {"lower": None, "upper": _number(lt["upper"]), "left_closed": False, "right_closed": lt["op"] == "≤"}
    return None


def _value_int(value: Mapping[str, Any] | None) -> str | None:
    if not value:
        return None
    if "integer" in value:
        return str(value["integer"])
    if "numerator" in value and "denominator" in value:
        return f"{value['numerator']}/{value['denominator']}"
    return None


def _visual_rows(text: str) -> tuple[list[dict], str]:
    # There may be other tabular information in a full-page receipt.
    # Use one explicitly delimited cases block and its function label.
    matches = list(re.finditer(r"\\begin\{cases\}(.*?)\\end\{cases\}", str(text or ""), re.S))
    if len(matches) != 1:
        return [], ""
    formula = matches[0]
    before = str(text or "")[:formula.start()].rstrip().splitlines()
    prefix = before[-1].strip() if before else ""
    if not _FUNCTION_HEADER.fullmatch(_header_key(prefix)):
        return [], ""
    rows = []
    for line in filter(str.strip, formula[1].splitlines()):
        lhs, separator, rhs = _ROW_TRAIL.sub("", line.strip()).partition("&")
        if not separator:
            return [], ""
        parts = re.split(r"\\(?:qquad|quad)(?![A-Za-z])", rhs, maxsplit=1)
        condition = _condition(parts[0])
        if condition is None:
            return [], ""
        frac = _FRAC.fullmatch(lhs.strip())
        jump = _JUMP.fullmatch(parts[1].strip()) if len(parts) == 2 else None
        value = (
            f"{frac[1]}/{frac[2]}" if frac and int(frac[2])
            else lhs.strip() if re.fullmatch(_NUMBER, lhs.strip())
            else None
        )
        rows.append({
            "condition": condition,
            "value": value,
            "note": {"numerator": jump[2], "denominator": jump[3]} if jump else None,
            "note_label": jump[1] if jump else None,
            "render_text": _ROW_TRAIL.sub("", line.strip()).strip(),
            "raw_text": line.strip(),
            "supported": value is not None and (len(parts) == 1 or bool(jump and int(jump[3]))),
        })
    return rows, prefix


def _line_id(page: int, row: Mapping[str, Any]) -> str:
    return "fl_" + _digest({"page": page, "bbox": row.get("bbox"), "raw": row.get("raw_text")})[:24]


def _parse_identity(projection: Mapping[str, Any]) -> str:
    return _digest({key: projection.get(key) for key in
                    ("parse_revision", "artifact_sha256", "parser_signature")})


def _formula_target(projection: Mapping[str, Any], page: int, header: str) -> dict | None:
    targets = []
    for block in projection.get("blocks") or []:
        if block.get("page") != page or block.get("kind") != "formula":
            continue
        text = str(block.get("text") or "")
        first = _CASES.search(text)
        if first is None:
            continue
        label = re.sub(r"\\left\s*\\\{\s*$", "", text[:first.start()])
        if _header_key(label.strip().removeprefix("$$").removeprefix(r"\[")) == header:
            targets.append(block)
    # A substring/highest-score tie is not a stable formula identity.
    return targets[0] if len(targets) == 1 and targets[0].get("id") else None


def _primary_row_count(text: str) -> int | None:
    match = re.search(
        r"\\begin\{(?P<layout>cases|array)\}(?P<body>.*?)\\end\{(?P=layout)\}", text, re.S,
    )
    if not match:
        return None
    body = match["body"]
    if match["layout"] == "array":
        body = re.sub(r"^\s*\{\s*[lcr|\s]+\}", "", body, count=1)
    rows = {
        "".join(row.split()) for row in re.split(r"\\\\", body) if row.strip()
    }
    # Exact machine-generated duplicate rows can be compared to one native
    # row. Extra distinct source rows need human review before replacement.
    return len(rows) if rows and all("&" in row for row in rows) else None


def _display_condition(condition: Mapping[str, Any]) -> str:
    lower, upper = condition.get("lower"), condition.get("upper")
    if lower is None:
        return f"x{'≤' if condition.get('right_closed') else '<'}{upper}"
    if upper is None:
        return f"x{'≥' if condition.get('left_closed') else '>'}{lower}"
    return f"{lower}{'≤' if condition.get('left_closed') else '<'}x{'≤' if condition.get('right_closed') else '<'}{upper}"


def _native_render(row: Mapping[str, Any]) -> str:
    condition = _display_condition(row["condition"]).replace("≤", r"\le ").replace("≥", r"\ge ")
    value = row["value"]
    lhs = str(value["integer"]) if "integer" in value else rf"\frac{{{value['numerator']}}}{{{value['denominator']}}}"
    note = row.get("note")
    if note:
        condition += rf" \quad (\text{{{row['note_label']} }} \frac{{{note['numerator']}}}{{{note['denominator']}}})"
    return f"{lhs} & {condition}"


def _build_page(sid: str, record: Mapping[str, Any], page: int, visual_text: str,
                provenance: Mapping[str, Any]) -> dict | None:
    visual, prefix = _visual_rows(visual_text)
    if not visual:
        return None
    header = _header_key(prefix)
    projection = material_reader.source_blocks(sid, str(record["material_id"]))
    block = _formula_target(projection, page, header)
    if block is None:
        return None
    native = _native_rows(_source(sid, record), page, header)
    primary_count = _primary_row_count(block["text"])
    if not native or primary_count is None or primary_count > len(native):
        return None
    native_keys = [_canonical(row["condition"]) for row in native]
    visual_by_key = {}
    for row in visual:
        visual_by_key.setdefault(_canonical(row["condition"]), []).append(row)
    lines = []
    for index, native_row in enumerate(native):
        key = native_keys[index]
        choices = visual_by_key.get(key) or []
        visual_row = choices[0] if len(choices) == 1 and native_keys.count(key) == 1 else None
        agree = bool(visual_row and visual_row["supported"]
                     and visual_row["value"] == _value_int(native_row["value"])
                     and visual_row.get("note") == native_row.get("note")
                     and visual_row.get("note_label") == native_row.get("note_label"))
        decision = "keep" if agree else "unresolved"
        alignment = "unique" if agree else "conflict" if choices else "missing"
        native_render = _native_render(native_row)
        line = {
            "line_id": _line_id(page, native_row),
            "order": index,
            "column": 0,
            "bbox": native_row["bbox"],
            "bbox_pt": native_row["bbox_pt"],
            "baseline": native_row["baseline"],
            "source_range": None,
            "raw_text": native_row["raw_text"],
            "native_text": native_row["raw_text"],
            "native_render": native_render,
            "render_text": native_render,
            "condition": native_row["condition"],
            "value": _value_int(native_row["value"]),
            "fraction": native_row["fraction"],
            "note": native_row["note"],
            "note_label": native_row["note_label"],
            "note_fraction": native_row["note_fraction"],
            "visual_text": visual_row["raw_text"] if visual_row else None,
            "alignment": alignment,
            "agreement": "agree" if agree else "conflict" if choices else "missing",
            "decision": decision,
            "default_decision": decision,
            "evidence": [
                {"family": "native_pdf_glyph", "source_kind": "source_structure",
                 "bbox": native_row["bbox"], "independent": True},
                *([
                    {"family": "visual_receipt:" + str(provenance.get("model") or ""),
                     "source_kind": "render_observation",
                     "receipt_sha256": provenance.get("receipt"),
                     "image_sha256": provenance.get("image_sha256"),
                     "bbox": None, "independent": True}
                ] if visual_row else []),
            ],
        }
        lines.append(line)
    return {
        "page": page,
        "block_ids": [block["id"]],
        "block_sha256": _digest(block["text"]),
        "parse_identity": _parse_identity(projection),
        "prefix": prefix,
        "line_count": len(lines),
        "jump_count": sum(1 for row in lines if row.get("note")),
        "lines": lines,
        "provenance": dict(provenance),
        "source_sha256": str(record["sha256"]),
        "material_revision": str(record.get("revision") or ""),
    }


def _revision(record: Mapping[str, Any], page: int, lines: Sequence[Mapping[str, Any]],
              block_ids: Sequence[str] = ()) -> str:
    return "frmrev_" + _digest({
        "schema": SCHEMA_VERSION, "policy": POLICY_REVISION,
        "material_id": record.get("material_id"), "source_sha256": record.get("sha256"),
        "material_revision": record.get("revision"), "page": page,
        "block_ids": list(block_ids),
        "lines": [{"id": row.get("line_id"), "bbox": row.get("bbox"),
                   "value": row.get("value"), "condition": row.get("condition"),
                   "note": row.get("note"), "decision": row.get("decision"),
                   "render_text": row.get("render_text"), "native_render": row.get("native_render"),
                   "manual_decision": bool(row.get("manual_decision")),
                   "evidence": row.get("evidence")} for row in lines],
    })[:24]


def _refresh(page_state, record):
    lines = page_state["lines"]
    page_state["unresolved_count"] = sum(line["decision"] in {"unresolved", "exclude"} for line in lines)
    page_state["formula_review_revision"] = _revision(
        record, page_state["page"], lines,
        [*page_state["block_ids"], page_state["block_sha256"], page_state["parse_identity"]],
    )


def register_visual(sid: str, record: Mapping[str, Any], page: int, visual_text: str,
                    provenance: Mapping[str, Any]) -> dict | None:
    """Create/refresh a page draft after a strict visual import. No pointer write."""
    from deeptutor.subjects import material_catalog

    if record.get("kind") != "textbook" or Path(str(record.get("filename") or "")).suffix.lower() != ".pdf":
        return None
    with json_store.json_transaction(store.subject_dir(sid)):
        current_record, _, _ = material_catalog.find_material(sid, str(record["material_id"]))
        if record.get("sha256") != current_record.get("sha256") or record.get("revision") != current_record.get("revision"):
            raise ValueError("formula_review_stale")
        page_state = _build_page(sid, record, page, visual_text, provenance)
        if page_state is None:
            return None
        state = _read(sid, record)
        old = state["pages"].get(str(page))
        binding_keys = ("block_sha256", "parse_identity", "material_revision", "block_ids")
        if old and all(old.get(key) == page_state[key] for key in binding_keys):
            old_lines = {line["line_id"]: line for line in old.get("lines") or []}
            for row in page_state["lines"]:
                prior = old_lines.get(row["line_id"]) or {}
                if prior.get("manual_decision") or prior.get("decision") in {"replace", "exclude"}:
                    row.update(decision=prior["decision"], manual_decision=True)
                    if prior["decision"] == "replace":
                        row["render_text"] = prior["render_text"]
                elif prior.get("agreement") == "agree" and row.get("agreement") != "agree":
                    # A repeated visual read does not become another family,
                    # yet it should not discard a previously proven reading.
                    row.update(evidence=prior["evidence"], visual_text=prior["visual_text"],
                               alignment="unique", agreement="agree", decision="keep", default_decision="keep")
        _refresh(page_state, record)
        state["pages"][str(page)] = page_state
        _write(sid, record, state)
        return public_page(page_state)


def public_page(page_state: Mapping[str, Any]) -> dict:
    return {
        "page": page_state.get("page"),
        "formula_review_revision": page_state.get("formula_review_revision"),
        "line_count": page_state.get("line_count"),
        "jump_count": page_state.get("jump_count"),
        "unresolved_count": page_state.get("unresolved_count"),
        "block_ids": page_state.get("block_ids") or [],
        "prefix": page_state.get("prefix"),
        "lines": [dict(row, display_text=_display_line(row)) for row in page_state.get("lines") or []],
        "provenance": page_state.get("provenance"),
    }


def _display_line(row: Mapping[str, Any]) -> str:
    if row.get("decision") == "replace":
        return str(row.get("render_text") or "")
    value = row.get("value") or ""
    cond = _display_condition(row.get("condition") or {})
    note = row.get("note")
    jump = f" {row.get('note_label', '跳跃')} {note['numerator']}/{note['denominator']}" if note else ""
    return f"{value}  {cond}{jump}"


def page(sid: str, record: Mapping[str, Any], page_number: int) -> dict | None:
    state = _read(sid, record)
    row = state["pages"].get(str(page_number))
    return public_page(row) if row else None


def summaries(sid: str, record: Mapping[str, Any]) -> list[dict]:
    state = _read(sid, record)
    return [public_page(row) for _, row in sorted(state["pages"].items(), key=lambda item: int(item[0]))]


def confirmation_digest(sid: str, record: Mapping[str, Any]) -> str | None:
    state = _read(sid, record)
    pages = state.get("pages") or {}
    if not pages:
        return None
    return "frdig_" + _digest({
        "source_sha256": record.get("sha256"), "material_revision": record.get("revision"),
        "pages": [{"page": key, "revision": value.get("formula_review_revision"),
                   "block_ids": value.get("block_ids") or [],
                   "decisions": [{"line_id": line.get("line_id"), "decision": line.get("decision"),
                                  "render_text": line.get("render_text")}
                                 for line in value.get("lines") or []]}
                  for key, value in sorted(pages.items(), key=lambda item: int(item[0]))],
    })[:32]


def _verify_binding(record: Mapping[str, Any], page_state: Mapping[str, Any], projection):
    if (page_state.get("source_sha256") != record.get("sha256")
            or page_state.get("material_revision") != record.get("revision")
            or page_state.get("parse_identity") != _parse_identity(projection)):
        raise ValueError("formula_review_stale")
    target = _formula_target(projection, page_state["page"], _header_key(page_state["prefix"]))
    if (not target or [target["id"]] != page_state.get("block_ids")
            or _digest(target["text"]) != page_state.get("block_sha256")):
        raise ValueError("formula_review_stale")


def _context(sid: str, record: Mapping[str, Any], page_number: int) -> tuple[dict, dict]:
    from deeptutor.subjects import material_catalog

    current_record, _, _ = material_catalog.find_material(sid, str(record["material_id"]))
    state = _read(sid, current_record)
    page_state = state["pages"].get(str(page_number))
    if page_state is None:
        raise ValueError("formula_review_missing")
    projection = material_reader.source_blocks(sid, str(current_record["material_id"]))
    _verify_binding(record, page_state, projection)
    if any(current_record.get(key) != record.get(key) for key in ("revision", "sha256")):
        raise ValueError("formula_review_stale")
    return state, page_state


def decide(sid: str, record: Mapping[str, Any], page_number: int, *, line_id: str,
           decision: str, text: str | None, expected_revision: str) -> dict:
    if decision not in DECISIONS + ("auto",):
        raise ValueError("invalid_decision")
    with json_store.json_transaction(store.subject_dir(sid)):
        state, page_state = _context(sid, record, page_number)
        if page_state.get("formula_review_revision") != expected_revision:
            raise ValueError("stale_formula_review")
        line = next((row for row in page_state.get("lines") or [] if row.get("line_id") == line_id), None)
        if line is None:
            raise ValueError("line_not_found")
        if decision == "replace":
            replacement = _ROW_TRAIL.sub("", str(text or "").strip()).rstrip()
            if not replacement:
                raise ValueError("empty_replacement")
            if ("\n" in replacement or "\r" in replacement or r"\\" in replacement
                    or re.search(r"\\(?:begin|end)\s*\{|\$", replacement)):
                raise ValueError("replacement_must_be_single_row")
            line["render_text"] = replacement
        else:
            line["render_text"] = line["native_render"]
        if decision == "auto":
            line["decision"] = line["default_decision"]
            line.pop("manual_decision", None)
        else:
            line["decision"] = decision
            line["manual_decision"] = True
        _refresh(page_state, record)
        _write(sid, record, state)
        return {"page": public_page(page_state),
                "confirmation_digest": confirmation_digest(sid, record)}


def apply_to_blocks(sid: str, record: Mapping[str, Any], blocks: Sequence[Mapping[str, Any]],
                    *, accept_partial: bool) -> tuple[list[dict], list[str]]:
    """Replace only matching page blocks with the reviewed formula draft."""
    from deeptutor.subjects.courseware_publication import PENDING

    state = _read(sid, record)
    pages = state.get("pages") or {}
    if not pages:
        return [dict(row) for row in blocks], []
    by_page = {int(key): value for key, value in pages.items()}
    projection = material_reader.source_blocks(sid, str(record["material_id"]))
    for page_state in by_page.values():
        _verify_binding(record, page_state, projection)
    out: list[dict] = []
    used: set[int] = set()
    warnings: list[str] = []
    for block in blocks:
        page = block.get("page")
        if type(page) is not int or page not in by_page or block.get("id") not in (by_page[page].get("block_ids") or []):
            out.append(dict(block))
            continue
        used.add(page)
        page_state = by_page[page]
        if page_state.get("block_sha256") != _digest(block["text"]):
            raise ValueError("formula_review_stale")
        pending = [row for row in page_state["lines"] if row["decision"] in {"unresolved", "exclude"}]
        if pending and not accept_partial:
            raise ValueError("formula_unresolved")
        rendered = _render_page(page_state)
        if not rendered:
            raise ValueError("formula_unresolved")
        prefix = str(page_state["prefix"])
        body = "$$\n" + prefix + "\n\\begin{cases}\n" + rendered + "\n\\end{cases}\n$$"
        if pending:
            body = f"【公式行待核对 · 第 {page} 页】\n{body}"
            if any(row["decision"] == "exclude" for row in pending):
                body += "\n部分公式行已由用户排除，请查看原页。"
            warnings.append(f"formula_page:{page}")
        new = dict(block)
        new["text"] = body
        new["source_block_id"] = str(block.get("source_block_id") or block.get("id") or "")
        new["source_range"] = None
        new["char_range"] = None
        new["mapping"] = "quality_region"
        new["quality_status"] = "needs_review" if pending else "confirmed"
        new["quality_reason"] = PENDING if pending else "formula_review"
        out.append(new)
    if set(by_page) - used:
        raise ValueError("formula_block_missing")
    return out, warnings


def _render_page(page_state: Mapping[str, Any]) -> str:
    rows = []
    for line in page_state.get("lines") or []:
        if line.get("decision") == "exclude":
            continue
        text = str(line.get("render_text") or "").strip()
        if line.get("decision") == "unresolved":
            text = str(line.get("native_render") or line.get("native_text") or text).strip()
            text += r" \quad \text{（待核对）}"
        rows.append(_ROW_TRAIL.sub("", text).strip())
    return (" " + "\\\\" + "\n").join(rows)



def revision_for_material(sid: str, record: Mapping[str, Any]) -> str | None:
    state = _read(sid, record)
    pages = state.get("pages") or {}
    if not pages:
        return None
    return "frmrev_" + _digest({key: value.get("formula_review_revision") for key, value in pages.items()})[:24]


def requires_guard(sid: str, record: Mapping[str, Any]) -> bool:
    from deeptutor.subjects import material_text

    if not material_text.is_pdf_textbook(record):
        return False
    pointer = material_text.read_state(sid)["materials"].get(str(record["material_id"]))
    if pointer and material_text._pointer_matches(pointer, record):
        return False
    effective = material_text.resolve_material_text(sid, str(record["material_id"]), record=record)
    return bool(material_text.needs_textbook_confirmation(record, effective))
