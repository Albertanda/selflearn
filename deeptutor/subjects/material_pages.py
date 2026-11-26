"""Physical-page review state and complete original-page projection.

The review state is deliberately separate from ``material_text`` pointers.  A
pointer describes the current effective text used by old consumers; a page
review describes one user decision about one physical unit.  A page edit is a
page-local override, so submitting only the loaded page can never truncate the
rest of the file or another item member.
"""

from __future__ import annotations

from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from deeptutor.services.parsing import pptx_formula_objects
from deeptutor.subjects import (
    json_store,
    material_reader,
    material_text,
    pdf_page_candidates,
    store,
)
from deeptutor.subjects.workbench_contracts import decode_bound_cursor, encode_bound_cursor, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

REVIEWS_NAME = "material_pages.json"
REQUESTS_KIND = "page_review"
REVIEW_SCHEMA = 1


def reviews_path(subject_id: str) -> Path:
    directory = store.subject_dir(subject_id)
    return json_store.confined(directory, directory / REVIEWS_NAME)


def _empty() -> dict[str, Any]:
    return {"schema_version": REVIEW_SCHEMA, "revision": "pgrev_empty", "materials": {}}


def read_state(subject_id: str) -> dict[str, Any]:
    from deeptutor.subjects.learning.publication_transactions import assert_readable

    assert_readable(subject_id)
    path = reviews_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, dict) or payload.get("schema_version") != REVIEW_SCHEMA:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="页复核状态版本非法")
    if not isinstance(payload.get("materials"), dict) or not isinstance(
        payload.get("revision"), str
    ):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="页复核状态字段非法")
    return payload


def _parse_identity(projection: Mapping[str, Any]) -> str:
    if not any(
        projection.get(key)
        for key in ("parse_revision", "actual_parser_signature", "parser_signature")
    ):
        return _digest("source-without-parse", projection.get("source_file_sha256"))
    return str(
        projection.get("parse_revision")
        or _digest(
            projection.get("actual_parser_signature"),
            projection.get("artifact_sha256"),
            projection.get("source_file_sha256"),
            projection.get("quality_signature"),
        )
    )


def _review_base(projection):
    if projection.get("parse_revision") or not projection.get("base_artifact_sha256"):
        return _parse_identity(projection)
    return _digest(projection.get("actual_parser_signature"), projection["base_artifact_sha256"],
                   projection.get("source_file_sha256"))


def material_reviews(
    subject_id: str, material_id: str, *, record=None, projection=None
) -> dict[str, Any]:
    row = read_state(subject_id)["materials"].get(str(material_id))
    if not isinstance(row, dict):
        return {"revision": "pgrev_empty", "pages": {}}
    if record is not None and projection is not None:
        pointer = material_text.read_state(subject_id)["materials"].get(material_id) or {}
        if (
            row.get("source_sha256") != record.get("sha256")
            or row.get("material_revision") != record.get("revision")
            or (row.get("parse_identity") != _parse_identity(projection)
                and row.get("review_base") != _review_base(projection))
            or row.get("text_revision") != pointer.get("text_revision")
        ):
            legacy = (
                (not row.get("parse_identity")
                 or (not row.get("review_base") and projection.get("base_artifact_sha256")
                     and row.get("text_revision") == pointer.get("text_revision")))
                and row.get("source_sha256") == record.get("sha256")
                and row.get("material_revision") == record.get("revision")
                and row.get("parse_revision") == projection.get("parse_revision")
            )
            return {
                "revision": "pgrev_empty",
                "pages": {},
                "stale": True,
                "legacy_pages": copy.deepcopy(row.get("pages") or {}) if legacy else {},
            }
    result = copy.deepcopy(row)
    result["revision"] = "pgrev_" + _digest(row)[:24]
    for key, entry in result.get("pages", {}).items():
        if entry.get("origin") != "adopted_candidate" or not key.startswith("page:"):
            continue
        page = int(key.split(":")[1])
        for block in entry.get("blocks") or []:
            if block.get("page") is None and block.get("page_idx") == page - 1:
                block["page"] = page
    return result


@contextmanager
def _transaction(subject_id):
    from deeptutor.subjects.learning import publication_transactions

    with material_text._transaction(subject_id):
        with publication_transactions.transaction(subject_id):
            yield


def _write_state(subject_id: str, state: dict[str, Any]) -> dict[str, Any]:
    state = copy.deepcopy(state)
    body = json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    state["revision"] = "pgrev_" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:24]
    json_store.atomic_write_object(reviews_path(subject_id), state)
    return state


def _digest(*parts: Any) -> str:
    return material_text._digest(REQUESTS_KIND, parts[0] if len(parts) == 1 else list(parts))


def _locator(row: Mapping[str, Any]) -> tuple[int | None, int | None]:
    page = row.get("page")
    slide = row.get("slide")
    if page is not None and type(page) is not int:
        page = None
    if slide is not None and type(slide) is not int:
        slide = None
    if page is not None and page >= 1:
        return page, None
    if slide is not None and slide >= 1:
        return None, slide
    return None, None


def _key(page: int | None, slide: int | None) -> str:
    if page is not None:
        return f"page:{page}"
    if slide is not None:
        return f"slide:{slide}"
    return "text"


def _versioned_block(row):
    if material_text._BLOCK_KEYS.issubset(row):
        block = {key: copy.deepcopy(row[key]) for key in material_text._BLOCK_KEYS}
        if block["mapping"] == "exact" and not block["source_block_id"]:
            block["source_block_id"] = block["id"]
        return block
    return material_text._auto_block(row)


def _validated_blocks(raw: Any, *, page: int | None, slide: int | None) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请提供这一页的正文")
    out: list[dict[str, Any]] = []
    total = 0
    for index, row in enumerate(raw):
        if not isinstance(row, Mapping) or set(row) - {"id", "text", "source_block_id"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文块字段非法")
        text = row.get("text")
        if not isinstance(text, str) or not text.strip():
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文不能为空")
        total += len(text)
        out.append(
            {
                "id": f"page_{page or slide}_"
                + hashlib.sha256((str(index) + text).encode()).hexdigest()[:20],
                "text": text,
                "source_block_id": str(row.get("source_block_id") or row.get("id") or "") or None,
                "page": page,
                "slide": slide,
                "origin": "user_edit",
            }
        )
    if total > material_text.MAX_CODEPOINTS:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页正文超过长度限制")
    return out


def _source_facts(subject_id: str, record: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        path = material_reader.resolve_material_file(subject_id, record)
        return material_reader._source_unit_facts(path, material_reader._sha(path))
    except Exception:
        return []


def _quality_map(projection: Mapping[str, Any]) -> dict[tuple[str, int], dict[str, Any]]:
    result: dict[tuple[str, int], dict[str, Any]] = {}
    for row in projection.get("quality_pages") or []:
        if not isinstance(row, Mapping):
            continue
        page, slide = _locator(row)
        if page is not None:
            result[("page", page)] = dict(row)
        elif slide is not None:
            result[("slide", slide)] = dict(row)
    return result


def _units(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    projection: Mapping[str, Any],
    effective: Mapping[str, Any],
) -> list[dict[str, Any]]:
    facts = _source_facts(subject_id, record)
    parse_by: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for block in projection.get("blocks") or []:
        if not isinstance(block, Mapping):
            continue
        page, slide = _locator(block)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key:
            parse_by.setdefault(key, []).append(dict(block))
    effective_by: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for block in effective.get("blocks") or []:
        if not isinstance(block, Mapping):
            continue
        page, slide = _locator(block)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key:
            effective_by.setdefault(key, []).append(dict(block))
    reviews = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    reviewed = reviews.get("pages") if isinstance(reviews.get("pages"), dict) else {}
    pointer = material_text.read_state(subject_id)["materials"].get(str(record["material_id"])) or {}
    has_published_text = material_text._pointer_matches(pointer, record) or projection.get("parse_selection") == "pinned"
    legacy_pages = reviews.get("legacy_pages") or {}
    reviewed = reviewed or legacy_pages
    stale_review = bool(reviews.get("stale")) and material_reviews(
        subject_id, str(record["material_id"])
    ).get("text_revision") == effective.get("text_revision")
    if stale_review:
        effective_by = {}
    qualities = _quality_map(projection)
    effective_qualities = _quality_map(effective)
    keys: list[tuple[str, int]] = []
    for fact in facts:
        page, slide = _locator(fact)
        key = (
            ("page", page)
            if page is not None
            else (("slide", slide) if slide is not None else None)
        )
        if key and key not in keys:
            keys.append(key)
    for key in (
        list(parse_by)
        + list(effective_by)
        + [
            (
                ("page", int(k.split(":")[1]))
                if k.startswith("page:")
                else ("slide", int(k.split(":")[1]))
            )
            for k in reviewed
        ]
    ):
        if key not in keys and not facts:
            keys.append(key)
    keys.sort(key=lambda item: (item[0] != "page", item[1]))
    from deeptutor.subjects import document_repair_marks

    active_marks, _stale_marks = document_repair_marks.active_marks(subject_id, record, projection)
    units: list[dict[str, Any]] = []
    for key in keys:
        page = key[1] if key[0] == "page" else None
        slide = key[1] if key[0] == "slide" else None
        fact = next((row for row in facts if _locator(row) == (page, slide)), None) or {}
        review = (
            reviewed.get(_key(page, slide))
            if isinstance(reviewed.get(_key(page, slide)), Mapping)
            else None
        )
        review = dict(review) if review else {}
        parse_blocks = [material_text.public_block(row) for row in parse_by.get(key, [])]
        effective_blocks = [material_text.public_block(row) for row in effective_by.get(key, [])]
        review_blocks = [
            dict(row) for row in review.get("blocks") or [] if isinstance(row, Mapping)
        ]
        quality = (effective_qualities.get(key) if effective_blocks else None) or qualities.get(key, {})
        text = (
            "\n\n".join(str(row.get("text") or "") for row in review_blocks)
            if review_blocks
            else (
                "\n\n".join(str(row.get("text") or "") for row in effective_blocks)
                or "\n\n".join(str(row.get("text") or "") for row in parse_blocks)
            )
        )
        review_state = (
            "unreviewed" if legacy_pages else str(review.get("review_state") or "unreviewed")
        )
        source_visible = bool(fact.get("has_visible_content")) if fact else None
        if review_state == "excluded":
            status = "excluded"
        elif review_state == "confirmed":
            status = "confirmed"
        elif (
            not text
            and source_visible is True
            and fact.get("content_kind") in {"image", "vector", "mixed"}
        ):
            status = "unprocessed"
        elif not text and source_visible is False:
            status = "empty"
        elif not text and source_visible is None:
            status = "unknown"
        elif not text:
            status = "missing"
        elif quality.get("status") in {"needs_review", "unreadable", "unknown"}:
            status = "needs_review"
        else:
            status = "recognized"
        units.append(
            {
                "locator": {"kind": key[0], "page": page, "slide": slide},
                "page": page,
                "slide": slide,
                "unit_id": f"{record['material_id']}|{key[0]}:{key[1]}",
                "source_facts": {
                    "has_text": fact.get("has_text"),
                    "has_visual": fact.get("has_visual"),
                    "has_visible_content": fact.get("has_visible_content"),
                    "content_kind": fact.get("content_kind") or "unknown",
                    "source_known": fact.get("facts_known"),
                },
                "parse_revision": projection.get("parse_revision"),
                "current_version": pdf_page_candidates._current_version({
                    "origin": review.get("origin") or (
                        "user_edit" if effective.get("user_edited") else effective.get("origin") or ""
                    ),
                    "published": bool(effective_blocks) and has_published_text, "review_state": review_state,
                    "parse_revision": projection.get("parse_revision"), "text": text,
                    "current_blocks": effective_blocks, "parse_blocks": parse_blocks, "review_blocks": review_blocks,
                }),
                "candidate_summary": None,
                "selected_candidate_id": review.get("candidate_id"),
                "parse_blocks": parse_blocks,
                "current_blocks": effective_blocks,
                "review_blocks": review_blocks,
                "text": text,
                "status": status,
                "repair_marked": _key(page, slide) in active_marks,
                "review_state": review_state,
                "legacy_review": bool(legacy_pages.get(_key(page, slide))),
                "review_revision": str(review.get("review_revision") or ""),
                "origin": str(
                    review.get("origin")
                    or (
                        "user_edit"
                        if effective.get("user_edited")
                        else effective.get("origin") or ""
                    )
                ),
                "auto_quality": {
                    "status": quality.get("status"),
                    "reason": quality.get("reason"),
                    "risk": quality.get("risk"),
                    "review_state": quality.get("review_state"),
                },
                "published": bool(effective_blocks),
                "fact_eligible": not stale_review
                and not legacy_pages.get(_key(page, slide))
                and (
                    review_state == "confirmed"
                    or (
                        review_state != "excluded" and not review.get("adopted_targets")
                        and bool(effective_qualities.get(key, quality).get("fact_eligible"))
                    )
                ),
                "index_status": (
                    "confirmed_pending_update"
                    if review_state == "confirmed"
                    else "excluded"
                    if review_state == "excluded"
                    else "published"
                    if effective_blocks
                    else "not_published"
                ),
            }
        )
    return units


def document_preview(
    subject_id: str,
    material_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
    page_number: int | None = None,
    include_candidate: bool = False,
    _all_item_units: bool = False,
) -> dict[str, Any]:
    detail, record, _revision = material_reader.get_material(subject_id, material_id)
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    projection = material_reader.source_blocks(subject_id, material_id)
    effective = material_text.resolve_material_text(
        subject_id, material_id, record=record, detail=detail
    )
    reviews = material_reviews(subject_id, material_id, record=record, projection=projection)
    units = _units(subject_id, record, projection=projection, effective=effective)
    math_catalog = None
    if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx":
        parse_rev = str(projection.get("parse_revision") or "")
        if parse_rev:
            math_catalog = pptx_formula_objects.objects_for_revision(subject_id, material_id, parse_rev)
        else:
            math_catalog = pptx_formula_objects.objects_for_material(subject_id, record)
        if math_catalog:
            by_slide = pptx_formula_objects.objects_by_slide(math_catalog)
            summaries = {row["slide"]: row for row in math_catalog["slides"]}
            for unit in units:
                number = unit.get("slide")
                if number not in summaries:
                    continue
                visible_blocks = unit["review_blocks"] or unit["current_blocks"] or unit["parse_blocks"]
                objects = pptx_formula_objects.align_slide(by_slide.get(number, []), visible_blocks)
                unit["formula_objects"] = {
                    **summaries[number], "matched": sum(o["alignment"] == "matched" for o in objects),
                    "objects": [{k: v for k, v in o.items() if k != "mathml"} for o in objects],
                    "extractor_version": math_catalog["extractor_version"],
                }
    from deeptutor.subjects import document_visual
    regional = {}
    if Path(str(record.get("filename") or "")).suffix.lower() in {".pptx", ".pdf"}:
        for result in document_visual.regional_results(subject_id, record, projection):
            loc = result["locator"]
            regional.setdefault(_key(loc.get("page"), loc.get("slide")), []).append(result)
    for unit in units:
        key = _key(unit["page"], unit["slide"])
        if key in regional:
            used = (reviews.get("pages", {}).get(key) or {}).get("adopted_targets") or []
            unit["regional_candidates"] = [{**r, "adopted": r["target_id"] in used} for r in regional[key]]
    candidate_rows = pdf_page_candidates.candidates_for_units(subject_id, record, units)
    for unit in units:
        page = unit.get("page")
        row = candidate_rows.get(page) if type(page) is int else None
        if row is None:
            continue
        if row.get("unavailable"):
            unit["candidate_unavailable"] = True
        candidate = row.get("candidate")
        if candidate is not None:
            summary = {
                "candidate_id": candidate["candidate_id"],
                "source_kind": candidate["source_kind"],
                "quality": candidate["quality"],
                "review_required": candidate["review_required"],
                "source_status": candidate["source_status"],
                "ambiguous": bool(row.get("ambiguous")),
                "expected_page_review_revision": unit["review_revision"],
                "risk": candidate["risk"],
                "document_review": candidate["document_review"],
            }
            unit["candidate_summary"] = summary
            if include_candidate and page_number == page:
                unit["candidate"] = {**candidate, **summary}
    version = _digest(
        "document-preview",
        {
            "material_revision": record.get("revision"),
            "source_sha256": record.get("sha256"),
            "parse_revision": projection.get("parse_revision"),
            "effective_signature": effective.get("effective_text_signature"),
            "review_revision": reviews.get("revision"),
            "formula_catalog": pptx_formula_objects.catalog_digest(math_catalog) if math_catalog else None,
            "region_candidates": sorted(r["candidate_id"] for group in regional.values() for r in group),
            "candidates": [(row.get("candidate_summary"), bool(row.get("candidate_unavailable"))) for row in units],
            "marks": [row["page"] for row in units if row.get("repair_marked")],
        },
    )
    page_size = max(1, min(int(limit or 30), 200))
    offset = (
        decode_bound_cursor(cursor, f"document-preview:{material_id}", version) if cursor else 0
    )
    if page_number is not None:
        if cursor or type(page_number) is not int or page_number < 1:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页定位请求非法")
        locator = "slide" if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx" else "page"
        offset = next((index for index, unit in enumerate(units) if unit.get(locator) == page_number), -1)
        if offset < 0:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原件没有这一页")
    page = units if _all_item_units else units[offset : offset + page_size]
    next_offset = offset + len(page)
    known = [int(row["page"]) for row in units if row.get("page") is not None]
    facts = _source_facts(subject_id, record)
    total = len(facts) if facts else projection.get("coverage", {}).get("total")
    return {
        "material_id": material_id,
        "filename": record.get("filename"),
        "display_name": (detail.get("presentation") or {}).get("display_name"),
        "material_revision": record.get("revision"),
        "source_sha256": record.get("sha256"),
        "parse_revision": projection.get("parse_revision"),
        "parse_identity": _parse_identity(projection),
        "effective_text_revision": effective.get("text_revision"),
        "effective_text_signature": effective.get("effective_text_signature"),
        "review_revision": reviews.get("revision"),
        "origin": effective.get("origin"),
        "user_edited": bool(effective.get("user_edited")),
        "total": total,
        "known_pages": known,
        "preview_version": version,
        "units": page,
        "next_cursor": encode_bound_cursor(f"document-preview:{material_id}", next_offset, version)
        if next_offset < len(units)
        else None,
        "total_units": len(units),
        "limit": page_size,
        "coverage_complete": bool(projection.get("coverage", {}).get("complete")),
        "quality": projection.get("quality"),
        "quality_reason": projection.get("quality_reason"),
        "page_reviews_revision": reviews.get("revision"),
        **({"formula_objects": {
            "available": bool(math_catalog), "extractor_version": (math_catalog or {}).get("extractor_version"),
            "counts": (math_catalog or {}).get("counts") or {},
            "slides": (math_catalog or {}).get("slides") or [],
        }} if Path(str(record.get("filename") or "")).suffix.lower() == ".pptx" else {}),
    }


def review_page(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_source_sha256: str,
    expected_parse_revision: str | None,
    expected_effective_text_signature: str,
    locator: Mapping[str, Any],
    action: str,
    blocks: Sequence[Mapping[str, Any]] | None = None,
    candidate_id: str | None = None,
    expected_page_review_revision: str | None = None,
) -> dict[str, Any]:
    from deeptutor.subjects.workbench_contracts import require_uuid4

    request_id = require_uuid4(request_id)
    digest = _digest(
        "review_page",
        {
            "material_id": material_id,
            "material_revision": expected_material_revision,
            "source_sha256": expected_source_sha256,
            "parse_revision": expected_parse_revision,
            "effective": expected_effective_text_signature,
            "locator": dict(locator),
            "action": action,
            "blocks": [dict(row) for row in blocks or []],
            **(({"candidate_id": candidate_id,
                 "expected_page_review_revision": expected_page_review_revision}
                ) if candidate_id is not None else {}),
        },
    )
    if action == "adopt_region":
        if not candidate_id or not isinstance(expected_page_review_revision, str) or blocks:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请重新打开区域候选并核对当前正文。")
    elif action == "adopt_candidate" or candidate_id is not None or expected_page_review_revision is not None:
        if (action not in {"adopt_candidate", "edit_and_confirm"} or not candidate_id
                or not isinstance(expected_page_review_revision, str)
                or set(locator) != {"page"} or type(locator["page"]) is not int):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请打开该页的识别结果，再核对并保存")
    prior = material_text._lookup(subject_id, request_id, digest)
    if prior is not None:
        return {**prior, "duplicate": True}
    if action not in {"confirm", "edit_and_confirm", "exclude", "adopt_candidate", "adopt_region"}:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="未知的页复核动作")
    page = locator.get("page")
    slide = locator.get("slide")
    if type(page) is not int and type(slide) is not int:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页定位必须是物理页码")
    if type(page) is int and type(slide) is int:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页和幻灯片不能同时定位")
    with _transaction(subject_id):
        inside = material_text._lookup(subject_id, request_id, digest)
        if inside is not None:
            return {**inside, "duplicate": True}
        _detail, record, _rev = material_reader.get_material(subject_id, material_id)
        if record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
        if str(record.get("revision") or "") != expected_material_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        if str(record.get("sha256") or "") != expected_source_sha256:
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        projection = material_reader.source_blocks(subject_id, material_id)
        if projection.get("parse_revision") != expected_parse_revision:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        effective = material_text.resolve_material_text(subject_id, material_id, record=record)
        if (
            str(effective.get("effective_text_signature") or "")
            != expected_effective_text_signature
        ):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        current_units = _units(subject_id, record, projection=projection, effective=effective)
        unit = next(
            (row for row in current_units if row["page"] == page and row["slide"] == slide), None
        )
        if unit is None:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="页码不在原件的物理页范围")
        facts = unit["source_facts"]
        if facts.get("source_known") is not True:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="原件页内容无法核验，请检查原件后重试"
            )
        candidate_row = None
        candidate_bundle: dict[str, Any] = {}
        if action != "adopt_region" and (candidate_id is not None or action == "adopt_candidate"):
            if not candidate_id:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用候选需要 candidate_id")
            candidate_map = pdf_page_candidates.candidates_for_units(subject_id, record, current_units)
            candidate_bundle = candidate_map.get(page) or {}
            candidate_row = candidate_bundle.get("candidate")
            if candidate_bundle.get("ambiguous"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="这一页有多个无法排序的识别候选，请刷新核对")
            if candidate_row is None or str(candidate_row.get("candidate_id")) != str(candidate_id):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="识别候选已变化，请刷新后重试")
            if candidate_row["document_review"]:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请在文档识别面板核对整份资料的警告")
            if action == "adopt_candidate" and candidate_row.get("risk") == "error":
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="候选仍有阻断级识别错误，请编辑后确认")
        old_state = read_state(subject_id)
        active = material_reviews(subject_id, material_id, record=record, projection=projection)
        pointer = material_text.read_state(subject_id)["materials"].get(material_id)
        if active.get("pages"):
            material_row = active
        else:
            from deeptutor.subjects.learning.initial_publication import _eligible

            baseline = (
                effective["blocks"]
                if pointer and material_text._pointer_matches(pointer, record)
                else _eligible(material_id, projection)[0]
            )
            material_row = {
                "pages": {
                    key: {**value, "review_state": "unreviewed"}
                    for key, value in active.get("legacy_pages", {}).items()
                },
                "baseline_blocks": [_versioned_block(row) for row in baseline],
            }
        pages = dict(material_row.get("pages") or {})
        entry = dict(pages.get(_key(page, slide)) or {})
        if expected_page_review_revision is not None:
            actual_review_revision = str(entry.get("review_revision") or "")
            if actual_review_revision != str(expected_page_review_revision):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="页复核版本已变化，请刷新后重试")
        current_text = str(unit.get("text") or "")
        if action == "confirm":
            if not current_text.strip() or unit.get("status") in {
                "empty",
                "unprocessed",
                "missing",
                "unknown",
            }:
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="这一页没有可确认的识别正文"
                )
            if unit.get("auto_quality", {}).get("risk") == "error" and not entry.get("blocks"):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="这一页仍有文字识别错误，请修改后确认"
                )
            entry.update(
                {
                    "review_state": "confirmed",
                    "text": current_text,
                    "origin": entry.get("origin") or unit.get("origin") or "parser",
                    "blocks": entry.get("blocks")
                    or unit["review_blocks"]
                    or unit["current_blocks"]
                    or unit["parse_blocks"],
                }
            )
        elif action == "exclude":
            entry.update(
                {
                    "review_state": "excluded",
                    "text": current_text,
                    "origin": entry.get("origin") or unit.get("origin") or "parser",
                    "blocks": entry.get("blocks")
                    or unit["review_blocks"]
                    or unit["current_blocks"]
                    or unit["parse_blocks"],
                }
            )
        elif action == "adopt_region":
            from deeptutor.subjects import document_visual
            choices = document_visual.regional_results(subject_id, record, projection)
            chosen = next((r for r in choices if r["candidate_id"] == candidate_id and r["locator"] == locator), None)
            if (not chosen or chosen["status"] != "success" or not chosen["text"]
                    or entry.get("review_state") == "excluded" or chosen["target_id"] in entry.get("adopted_targets", [])):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="此区域已采用、已变化或所在页已排除。")
            document_visual._result_image(subject_id, chosen["job_id"], chosen)
            if sum(len(b["text"]) for b in (entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])) + len(chosen["text"]) > material_text.MAX_CODEPOINTS:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="本页累计正文已达到长度上限。")
            page_blocks = list(entry.get("blocks") or unit["current_blocks"] or unit["parse_blocks"])
            extra = _validated_blocks([{"text": chosen["text"]}], page=page, slide=slide)[0]
            extra["id"] = chosen["target_id"]
            # Only replace blocks where identity AND text are still exact. Separate
            # supplementary text keeps ambiguous geometry and prior manual edits intact.
            ids = set(chosen["replaced_block_ids"] or [])
            base = document_visual._base_document(subject_id, material_id, chosen["base_parse_revision"], record)
            if base["artifact_sha256"] != chosen["base_artifact_sha256"]:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            matches = set()
            if ids and not entry.get("blocks") and not effective.get("user_edited"):
                for block in base["blocks"]:
                    if block["block_id"] not in ids:
                        continue
                    aliases = {block["block_id"], *block.get("source_block_ids", [])}
                    positions = [i for i, b in enumerate(page_blocks)
                                 if b.get("id") in aliases and b["text"] == block["text"]]
                    if len(positions) != 1 or positions[0] in matches:
                        matches.clear()
                        break
                    matches.add(positions[0])
            if ids and len(matches) == len(ids):
                first = min(matches)
                page_blocks = [b for i,b in enumerate(page_blocks) if i not in matches]
                page_blocks.insert(first, extra)
            else:
                page_blocks.append(extra)
            entry.update(text="\n\n".join(b["text"] for b in page_blocks), blocks=page_blocks,
                         adopted_targets=[*entry.get("adopted_targets", []), chosen["target_id"]],
                         review_state="confirmed" if entry.get("review_state") == "confirmed" else "unreviewed",
                         origin="region_review")
        elif action == "adopt_candidate":
            if blocks:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="采用候选不接受客户端正文")
            page_blocks = [dict(row) for row in candidate_row.get("blocks") or []]
            if not page_blocks:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="识别候选没有可采用的正文")
            entry.update({
                "review_state": "confirmed",
                "text": str(candidate_row.get("text") or "\n\n".join(str(row.get("text") or "") for row in page_blocks)),
                "origin": "adopted_candidate",
                "blocks": page_blocks,
                "candidate_id": str(candidate_row["candidate_id"]),
                "candidate_source_kind": str(candidate_row.get("source_kind") or ""),
                "candidate_generation": str(candidate_row.get("generation") or ""),
                "candidate_source_sha256": str(candidate_row.get("source_sha256") or ""),
                "candidate_blocks_sha256": str(candidate_row.get("blocks_sha256") or ""),
            })
        else:
            page_blocks = _validated_blocks(blocks, page=page, slide=slide)
            entry.update(
                {
                    "review_state": "confirmed",
                    "text": "\n\n".join(row["text"] for row in page_blocks),
                    "origin": "user_edit",
                    "blocks": page_blocks,
                }
            )
            if candidate_row is not None:
                entry.update({
                    "candidate_id": str(candidate_row["candidate_id"]),
                    "candidate_source_kind": str(candidate_row.get("source_kind") or ""),
                    "candidate_generation": str(candidate_row.get("generation") or ""),
                    "candidate_source_sha256": str(candidate_row.get("source_sha256") or ""),
                    "candidate_blocks_sha256": str(candidate_row.get("blocks_sha256") or ""),
                })
        entry["review_revision"] = (
            "pgrev_"
            + hashlib.sha256(
                json.dumps(
                    {**entry, "material_id": material_id}, ensure_ascii=False, sort_keys=True
                ).encode()
            ).hexdigest()[:24]
        )
        entry["updated_at"] = utc_now()
        pages[_key(page, slide)] = entry
        material_row.update(
            {
                "source_sha256": record.get("sha256"),
                "material_revision": record.get("revision"),
                "parse_revision": projection.get("parse_revision"),
                "parse_identity": _parse_identity(projection),
                "review_base": _review_base(projection),
                "pages": pages,
                "text_revision": effective.get("text_revision"),
            }
        )
        chosen = _review_blocks(material_row, projection=projection, effective=effective, include_supplements=True)
        normalized = []
        for row in chosen:
            block = _versioned_block(row)
            if row.get("origin") == "user_edit":
                block.update(
                    mapping="user_edited_unlocated", quality_status="user_edited", quality_reason=""
                )
            normalized.append(block)
        stored = material_text._new_user_revision(
            subject_id=subject_id, record=record, auto=effective, base=effective, blocks=normalized
        )
        if not material_text.TEXT_REVISION_RE.fullmatch(
            str(stored.get("base_text_revision") or "")
        ):
            stored["base_text_revision"] = None
        material_text._write_revision(subject_id, stored)
        states = material_text.read_state(subject_id)
        states["materials"][material_id] = material_text._pointer(
            text_revision=stored["text_revision"],
            signature="pending",
            material_revision=record["revision"],
            source_sha256=record["sha256"],
        )
        material_text._write_state(subject_id, states["materials"])
        material_row["text_revision"] = stored["text_revision"]
        old_state["materials"][material_id] = material_row
        new_state = _write_state(subject_id, old_state)
        effective = material_text.resolve_material_text(subject_id, material_id, record=record)
        states["materials"][material_id]["effective_text_signature"] = effective[
            "effective_text_signature"
        ]
        material_text._write_state(subject_id, states["materials"])
        result = {
            "material_id": material_id,
            "material_revision": record.get("revision"),
            "source_sha256": record.get("sha256"),
            "parse_revision": projection.get("parse_revision"),
            "effective_text_revision": effective.get("text_revision"),
            "effective_text_signature": effective.get("effective_text_signature"),
            "review_revision": new_state["revision"],
            "page_review_revision": entry["review_revision"],
            "locator": {"page": page, "slide": slide},
            "action": action,
            "status": entry["review_state"],
            **({"selected_candidate_id": candidate_id} if candidate_row is not None else {}),
            "page_text": entry["text"],
            "fact_eligible": entry["review_state"] == "confirmed",
            "index_status": "pending_update" if action != "exclude" else "excluded",
            "duplicate": False,
        }
        material_text._remember(subject_id, request_id, digest, result)
    material_text._invalidate_indexes(subject_id, [record])
    return result


def index_page_blocks(
    subject_id: str,
    record: Mapping[str, Any],
    *,
    projection: Mapping[str, Any],
    effective: Mapping[str, Any],
    has_pointer: bool,
) -> list[dict[str, Any]] | None:
    """Page-gated index input; ``None`` means no page decisions exist.

    With an existing text pointer, the already-published blocks retain their
    historical meaning and only explicit exclusions/confirmations alter them.
    Without a pointer, only pages the user confirmed are admitted; confirming
    one page cannot admit its unconfirmed neighbours.
    """

    from deeptutor.subjects import courseware_drafts
    if courseware_drafts.eligible(record):
        result = courseware_drafts.index_override(subject_id, record, effective)
        if result is not None:
            return result

    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if not lesson_signal_publication.is_current(subject_id, record):
            return []
        return list(effective.get("blocks") or [])
    if record.get("representation") == "cleaned_transcript":
        from deeptutor.subjects import lecture_projection
        if not lecture_projection.is_current(subject_id, record):
            candidates = (effective if has_pointer else projection).get("blocks") or []
            fragments = lecture_projection.surviving_fragments(subject_id, record)
            return [b for b in candidates if str(b.get("text") or "").strip() and all(any(piece in text for text in fragments) for piece in str(b["text"]).split("\n\n") if piece.strip())]

    reviews = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    if not reviews.get("pages"):
        old = material_reviews(subject_id, str(record["material_id"]))
        if reviews.get("stale") and old.get("text_revision") == effective.get("text_revision"):
            return []
        return None
    return _review_blocks(reviews, projection=projection, effective=effective)


def _review_blocks(reviews, *, projection, effective, include_supplements=False):
    pages = reviews.get("pages") or {}
    baseline = [dict(row) for row in reviews.get("baseline_blocks") or []]
    out = [row for row in baseline if _key(*_locator(row)) not in pages]
    for key, review in pages.items():
        if review.get("review_state") != "confirmed" and not (include_supplements and
                review.get("review_state") == "unreviewed" and review.get("adopted_targets")):
            continue
        out.extend(dict(row) for row in review.get("blocks") or [])
    return sorted(
        out, key=lambda row: (row.get("page") is None, row.get("page") or row.get("slide") or 0)
    )


def item_document_preview(
    subject_id: str,
    item_id: str,
    *,
    limit: int | None = None,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Full physical-unit view across an item's members in authoritative order."""

    from deeptutor.subjects import material_presentation

    meta = material_presentation.read_meta(subject_id)
    item = next((row for row in meta.get("items") or [] if row.get("item_id") == item_id), None)
    if item is None:
        raise WorkbenchError(WorkbenchCode.MATERIAL_NOT_FOUND)
    rows: list[dict[str, Any]] = []
    members: list[dict[str, Any]] = []
    for member in item.get("members") or []:
        mid = str(member.get("material_id") or "")
        try:
            preview = document_preview(subject_id, mid, _all_item_units=True)
        except WorkbenchError:
            members.append({"material_id": mid, "status": "missing", "units": 0})
            continue
        members.append(
            {
                "material_id": mid,
                "filename": preview["filename"],
                "material_revision": preview["material_revision"],
                "source_sha256": preview["source_sha256"],
                "review_revision": preview["review_revision"],
                "parse_revision": preview["parse_revision"],
                "parse_identity": preview["parse_identity"],
                "preview_version": preview["preview_version"],
                "effective_text_revision": preview["effective_text_revision"],
                "effective_text_signature": preview["effective_text_signature"],
                "total": preview["total"],
                "units": preview["total_units"],
            }
        )
        for unit in preview["units"]:
            rows.append(
                {
                    **unit,
                    "member_material_id": mid,
                    "member_filename": preview["display_name"] or preview["filename"],
                    "unit_id": f"{mid}|{unit['locator']['kind']}:{unit['page'] if unit['page'] is not None else unit['slide']}",
                }
            )
    version = _digest(
        "item-document-preview",
        {
            "item_id": item_id,
            "item_revision": item.get("revision"),
            "members": members,
        },
    )
    size = max(1, min(int(limit or 30), 200))
    offset = (
        decode_bound_cursor(cursor, f"item-document-preview:{item_id}", version) if cursor else 0
    )
    selected = rows[offset : offset + size]
    next_offset = offset + len(selected)
    return {
        "item_id": item_id,
        "item_revision": item.get("revision"),
        "preview_version": version,
        "members": members,
        "units": selected,
        "total_units": len(rows),
        "next_cursor": encode_bound_cursor(f"item-document-preview:{item_id}", next_offset, version)
        if next_offset < len(rows)
        else None,
    }


def annotate_effective(subject_id, record, effective):
    """Project page review onto the shared C03 gate without changing auto evidence."""
    from deeptutor.subjects.learning import quality_policy

    raw = material_reviews(subject_id, str(record["material_id"]))
    if not raw.get("pages"):
        return effective
    projection = material_reader.source_blocks(subject_id, str(record["material_id"]))
    active = material_reviews(
        subject_id, str(record["material_id"]), record=record, projection=projection
    )
    raw = material_reviews(subject_id, str(record["material_id"]))
    stale = active.get("stale") and raw.get("text_revision") == effective.get("text_revision")
    if not active.get("pages") and not stale:
        return effective
    rows = [dict(row) for row in effective.get("quality_pages") or []]
    by_key = {_key(*_locator(row)): row for row in rows}
    for key, review in active.get("pages", {}).items():
        if key not in by_key:
            locator_kind, number = key.split(":")
            by_key[key] = {locator_kind: int(number)}
        row = by_key[key]
        excluded = review.get("review_state") == "excluded"
        row.update(
            status="needs_review",
            reason="" if not excluded else "user_excluded",
            reasons=[],
            review_state="rejected" if excluded else "accepted",
            empty=False,
            has_visual_content=False,
            has_image_content=False,
            has_substantial_vector=False,
            validity="current",
        )
    if stale:
        for row in by_key.values():
            row.update(status="unknown", reason="quality_unmeasured", review_state="unreviewed")
    pages = quality_policy.annotate_legacy_pages(list(by_key.values()))
    return {
        **effective,
        "quality_pages": pages,
        "quality_summary": material_reader._quality_summary(pages),
    }
