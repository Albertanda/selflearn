"""Read-only physical source views for a DL-03 pair.

The view is built from:
* the current material catalog record (identity, revision, source hash),
* existing parse/text artifacts (candidate and adopted text are separate),
* read-only physical facts read directly from the original file when available.

It never starts parsing, OCR, rendering, a model call or an index job.  A page
that is missing a cache is still listed with ``not_recognized``/``unprocessed``;
it is never silently dropped or called empty.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Mapping
import zipfile

from deeptutor.subjects import (
    document_pair_contracts as contracts,
)
from deeptutor.subjects import (
    material_catalog,
    material_reader,
    material_text,
)
from deeptutor.subjects.workbench_errors import WorkbenchError


def _material(subject_id: str, material_id: str) -> dict:
    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    return dict(record)


def _safe_text(value: Any) -> str:
    return str(value or "").strip()


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _digest_text(text: str) -> str:
    return contracts.text_signature(text)


def pptx_slide_structure(path: Path) -> list[dict]:
    """Presentation order, relationship id and stable slide part name.

    Slide numbers are only the current display order; the part name remains the
    stable identity when slides are re-ordered.  We follow the existing helper
    that resolves relationships rather than sorting ``slideN.xml`` filenames.
    """

    try:
        from deeptutor.utils.document_images import pptx_ordered_slide_names

        with zipfile.ZipFile(path) as archive:
            names = pptx_ordered_slide_names(archive)
            rel_ids: list[str | None] = [None] * len(names)
            try:
                import posixpath

                from deeptutor.utils.document_images import _parse_xml

                presentation = _parse_xml(archive.read("ppt/presentation.xml"))
                rels = _parse_xml(archive.read("ppt/_rels/presentation.xml.rels"))
                targets = {
                    str(node.get("Id")): str(node.get("Target") or "")
                    for node in rels
                    if node.get("Id") and str(node.get("TargetMode") or "").lower() != "external"
                }
                ordered_ids: list[str | None] = []
                for node in presentation.iter():
                    if not node.tag.endswith("}sldId"):
                        continue
                    rid = None
                    for key, value in node.attrib.items():
                        if key.endswith("}id"):
                            rid = str(value)
                            break
                    ordered_ids.append(rid)
                if len(ordered_ids) == len(names):
                    rel_ids = ordered_ids
                # The ordered names are already archive-normalized; relationship
                # ids are only an extra provenance field for the UI.
                for index, name in enumerate(names):
                    if rel_ids[index]:
                        continue
                    rel_ids[index] = next(
                        (
                            key
                            for key, target in targets.items()
                            if posixpath.normpath(
                                target.lstrip("/")
                                if target.startswith("/")
                                else posixpath.join("ppt", target)
                            )
                            == name
                        ),
                        None,
                    )
            except Exception:
                pass
            rows = []
            for order, name in enumerate(names, start=1):
                if not name:
                    # A broken presentation relationship is still a physical
                    # slide slot.  Keep it list-visible with unknown identity.
                    rows.append({
                        "order": order,
                        "slide_id": f"ppt/slides/unknown{order}.xml",
                        "relationship_id": None,
                        "hidden": None,
                    })
                    continue
                hidden = None
                try:
                    from deeptutor.utils.document_images import _parse_xml

                    root = _parse_xml(archive.read(name))
                    hidden = str(root.get("show") or "1").lower() in {"0", "false"}
                except Exception:
                    pass
                rows.append(
                    {
                        "order": order,
                        "slide_id": str(name),
                        "relationship_id": rel_ids[order - 1] if order - 1 < len(rel_ids) else None,
                        "hidden": hidden,
                    }
                )
            if rows:
                return rows
    except Exception:
        pass
    return []


def _pptx_structural_text(path: Path) -> dict[int, str]:
    try:
        from pptx import Presentation

        presentation = Presentation(str(path))
        def shape_text(shapes):
            parts = []
            for shape in shapes:
                children = getattr(shape, 'shapes', None)
                if children is not None:
                    parts.extend(shape_text(children))
                elif getattr(shape, 'has_table', False):
                    parts.extend(cell.text for row in shape.table.rows for cell in row.cells if cell.text.strip())
                else:
                    text = getattr(shape, 'text', '')
                    if isinstance(text, str) and text.strip():
                        parts.append(text)
            return parts
        return {
            index: "\n".join(shape_text(slide.shapes))
            for index, slide in enumerate(presentation.slides, start=1)
        }
    except Exception:
        return {}


def _pdf_structural_text(path: Path, *, blocks: bool = False) -> dict[int, Any]:
    try:
        import pymupdf

        out: dict[int, Any] = {}
        with pymupdf.open(path) as document:
            for index in range(document.page_count):
                try:
                    page = document[index]
                    if blocks:
                        rows = []
                        width = float(page.rect.width or 0) or 1.0
                        height = float(page.rect.height or 0) or 1.0
                        for block in page.get_text("blocks") or []:
                            if len(block) < 5:
                                continue
                            x0, y0, x1, y1, text = block[:5]
                            # MuPDF text geometry is unrotated; our public
                            # normalized boxes and rendered pixels use the
                            # displayed (rotated, CropBox-relative) page.
                            x0, y0, x1, y1 = pymupdf.Rect(x0, y0, x1, y1) * page.rotation_matrix
                            if not str(text or "").strip():
                                continue
                            rows.append(
                                {
                                    "text": str(text),
                                    "bbox": [
                                        max(0.0, min(1.0, float(x0) / width)),
                                        max(0.0, min(1.0, float(y0) / height)),
                                        max(0.0, min(1.0, float(x1) / width)),
                                        max(0.0, min(1.0, float(y1) / height)),
                                    ],
                                }
                            )
                        out[index + 1] = rows
                    else:
                        out[index + 1] = page.get_text("text") or ""
                except Exception:
                    out.setdefault(index + 1, [] if blocks else "")
        return out
    except Exception:
        return {}


def pdf_page_blocks(path: Path) -> dict[int, list[dict]]:
    return _pdf_structural_text(path, blocks=True)  # type: ignore[return-value]


def _facts_by_key(facts: list[dict]) -> dict[tuple[str, int], dict]:
    out = {}
    for row in facts:
        page = row.get("page")
        slide = row.get("slide")
        if type(page) is int and page >= 1:
            out[("page", page)] = dict(row)
        elif type(slide) is int and slide >= 1:
            out[("slide", slide)] = dict(row)
    return out


def _blocks_by_key(blocks: Any) -> dict[tuple[str, int], list[dict]]:
    out: dict[tuple[str, int], list[dict]] = {}
    for block in blocks or []:
        if not isinstance(block, Mapping):
            continue
        page = block.get("page")
        slide = block.get("slide")
        if type(page) is int and page >= 1 and slide is None:
            out.setdefault(("page", page), []).append(dict(block))
        elif type(slide) is int and slide >= 1 and page is None:
            out.setdefault(("slide", slide), []).append(dict(block))
    return out


def _quality_by_key(projection: Mapping[str, Any]) -> dict[tuple[str, int], dict]:
    out = {}
    for row in projection.get("quality_pages") or []:
        if not isinstance(row, Mapping):
            continue
        page = row.get("page")
        slide = row.get("slide")
        if type(page) is int:
            out[("page", page)] = dict(row)
        elif type(slide) is int:
            out[("slide", slide)] = dict(row)
    return out


def _status_for(
    *,
    adopted: str,
    candidate: str,
    fact: Mapping[str, Any] | None,
    quality: Mapping[str, Any] | None,
    structural: str,
) -> tuple[str, str]:
    if adopted.strip():
        return "recognized", "adopted_text"
    if candidate.strip():
        return "recognized", "parse_candidate"
    if quality and str(quality.get("status") or "") in {"failed", "error", "unreadable"}:
        return "failed", str(quality.get("reason") or "parse_failed")
    if not fact:
        if structural.strip():
            return "not_recognized", "source_text_without_cache"
        return "unknown", "physical_facts_unknown"
    known = fact.get("facts_known")
    if known is False:
        return "unknown", str(fact.get("reason") or "physical_facts_unknown")
    if fact.get("has_visible_content") is False:
        return "empty", str(fact.get("reason") or "blank_page")
    if fact.get("has_text") is True:
        return "not_recognized", "source_text_without_cache"
    if fact.get("has_visible_content") is True:
        return "unprocessed", str(fact.get("reason") or "visual_content_not_recognized")
    return "unknown", str(fact.get("reason") or "physical_facts_unknown")


def _unit_row(
    *,
    variant: Mapping[str, Any],
    key: tuple[str, int],
    fact: Mapping[str, Any] | None,
    adopted: str,
    candidate: str,
    structural: str,
    quality: Mapping[str, Any] | None,
    projection: Mapping[str, Any],
    effective: Mapping[str, Any],
    pptx: Mapping[str, Any] | None,
    source_sha: str,
    source_regions: Sequence[Mapping[str, Any]] | None = None,
    repeated: set[str] | None = None,
) -> dict:
    kind, number = key
    status, reason = _status_for(
        adopted=adopted, candidate=candidate, fact=fact, quality=quality, structural=structural
    )
    text = adopted or candidate
    if kind == "slide":
        identity = (pptx or {}).get("slide_id") or f"ppt/slides/slide{number}.xml"
        unit_id = f"{variant['variant_id']}|slide:{identity}"
        hidden = (pptx or {}).get("hidden")
        if hidden is None and fact is not None:
            hidden = fact.get("hidden")
        parser_position = int(number)
        media_type = "application/vnd.openxmlformats-officedocument.presentationml.slide"
    else:
        unit_id = f"{variant['variant_id']}|page:{number}"
        hidden = None
        parser_position = int(number)
        media_type = "application/pdf"
    base = {
        "variant_id": str(variant["variant_id"]),
        "material_id": str(variant["material_id"]),
        "material_revision": str(variant.get("material_revision") or ""),
        "source_sha256": source_sha,
        "unit_id": unit_id,
        "physical_number": int(number),
        "unit_kind": kind,
        "parser_position": parser_position,
        "hidden": hidden,
        "slide_id": (pptx or {}).get("slide_id") if kind == "slide" else None,
        "slide_order": int(number) if kind == "slide" else None,
        "relationship_id": (pptx or {}).get("relationship_id") if kind == "slide" else None,
        "parse_signature": str(projection.get("parser_signature") or ""),
        "parse_revision": projection.get("parse_revision"),
        "text_revision": str(effective.get("text_revision") or ""),
        # Raw structure is pinned by source_sha256. Reading it for alignment
        # must not change the identity returned by the ordinary read endpoint.
        "text_signature": contracts.digest("pair-unit-text", {
            "adopted": adopted, "candidate": candidate,
            "effective_signature": effective.get("effective_text_signature"),
            "parse_revision": projection.get("parse_revision"),
        }),
        "media_type": media_type,
        "status": status,
        "reason": reason,
        "text_basis": "adopted"
        if adopted
        else "parse_candidate"
        if candidate
        else "source_structure"
        if structural
        else "none",
        "text": text,
        "text_preview": _normal(text or structural)[:240],
        "structural_text": structural if not text else "",
        "candidate_text": candidate,
        "adopted_text": adopted,
        "candidate_blocks": len(_blocks_by_key(projection.get("blocks"))[(kind, number)])
        if (kind, number) in _blocks_by_key(projection.get("blocks"))
        else 0,
        "source_facts": {
            **dict(fact or {}),
            "has_text": (fact or {}).get("has_text"),
            "has_visual": (fact or {}).get("has_visual"),
            "has_visible_content": (fact or {}).get("has_visible_content"),
            "content_kind": (fact or {}).get("content_kind") or "unknown",
            "facts_known": (fact or {}).get("facts_known"),
            "text_chars": (fact or {}).get("text_chars"),
        },
        "quality_status": (quality or {}).get("status"),
        "quality_reason": (quality or {}).get("reason"),
    }
    try:
        from deeptutor.subjects import document_content_inventory as inventory_module

        inventory = inventory_module.unit_inventory(
            base, source_regions=source_regions, structural_text=structural,
            repeated=repeated,
        )
        base["source_regions"] = inventory["regions"]
        base["region_texts"] = inventory.get("region_texts") or {}
        base["inventory_scope"] = inventory["scope_state"]
        base["inventory_digest"] = inventory_module.contracts.digest("unit-inventory", inventory)
    except Exception:
        base["source_regions"] = []
        base["region_texts"] = {}
        base["inventory_scope"] = "unknown"
    return base


def _variant_availability(record: Mapping[str, Any], variant: Mapping[str, Any]) -> tuple[bool, str | None]:
    if record.get("deleted"):
        return False, "source_deleted"
    if str(record.get("revision") or "") != str(variant.get("material_revision") or ""):
        return False, "source_changed"
    if str(record.get("sha256") or "") != str(variant.get("source_sha256") or ""):
        return False, "source_changed"
    return True, None


def source_view(
    subject_id: str,
    variant: Mapping[str, Any],
    *,
    for_alignment: bool = False,
) -> dict:
    """Return one variant's full physical unit list and cache state."""

    try:
        record = _material(subject_id, str(variant["material_id"]))
    except WorkbenchError:
        return {
            "variant_id": str(variant.get("variant_id") or ""),
            "material_id": str(variant.get("material_id") or ""),
            "format": str(variant.get("format") or ""),
            "filename": None,
            "available": False,
            "reason": "source_missing",
            "total": None,
            "coverage": "unknown",
            "units": [],
            "parse_status": "unavailable",
            "source_sha256": None,
        }
    available, unavailable_reason = _variant_availability(record, variant)
    path: Path | None
    try:
        path = material_reader.resolve_material_file(subject_id, record)
    except Exception:
        path = None
        available = False
        unavailable_reason = unavailable_reason or "source_missing"
    if available and path is not None:
        try:
            if material_reader._sha(path) != str(variant.get("source_sha256") or ""):
                available = False
                unavailable_reason = "source_changed"
                path = None
        except OSError:
            available = False
            unavailable_reason = "source_missing"
            path = None
    fmt = contracts.format_for_filename(record.get("filename")) or str(variant.get("format") or "")
    projection: dict = {
        "status": "unavailable",
        "parser_signature": None,
        "parse_revision": None,
        "blocks": [],
        "quality_pages": [],
        "coverage": {"total": None, "complete": False},
    }
    effective: dict = {
        "status": "unavailable",
        "text_revision": "",
        "effective_text_signature": "",
        "blocks": [],
        "origin": "",
        "user_edited": False,
    }
    if available and path is not None:
        try:
            projection = material_reader.source_blocks(subject_id, str(record["material_id"]))
        except Exception:
            pass
        try:
            effective = material_text.resolve_material_text(
                subject_id, str(record["material_id"]), record=record
            )
        except Exception:
            pass
    facts: list[dict] = []
    if path is not None and available:
        try:
            from deeptutor.services.parsing.recognition_quality import source_units

            facts = [dict(row) for row in source_units(path) if isinstance(row, Mapping)]
        except Exception:
            facts = []
    fact_by_key = _facts_by_key(facts)
    adopted_by_key = _blocks_by_key(effective.get("blocks"))
    candidate_by_key = _blocks_by_key(projection.get("blocks"))
    quality_by_key = _quality_by_key(projection)
    pptx_rows: list[dict] = []
    pptx_by_order: dict[int, dict] = {}
    if fmt == "pptx" and path is not None:
        pptx_rows = pptx_slide_structure(path)
        pptx_by_order = {int(row["order"]): row for row in pptx_rows}
    pdf_blocks: dict[int, list[dict]] = {}
    pptx_regions: dict[int, list[tuple[dict, str]]] = {}
    repeated: set[str] = set()
    try:
        from deeptutor.subjects import document_content_inventory as inventory_module
        if path is not None and available and fmt == "pdf":
            pdf_blocks = pdf_page_blocks(path)
            repeated = inventory_module.repeated_texts([
                [str(row.get("text") or "") for row in pdf_blocks.get(number, [])]
                for number in sorted(pdf_blocks)
            ])
        elif path is not None and available and fmt == "pptx":
            pptx_regions = inventory_module.pptx_shape_regions(path)
    except Exception:
        pdf_blocks, pptx_regions, repeated = {}, {}, set()
    structural_by_key: dict[tuple[str, int], str] = {}
    if for_alignment and path is not None and available:
        if fmt == "pptx":
            for order, text in _pptx_structural_text(path).items():
                structural_by_key[("slide", order)] = text
        elif fmt == "pdf":
            for page, text in _pdf_structural_text(path).items():
                structural_by_key[("page", page)] = str(text or "")
    keys: list[tuple[str, int]] = list(fact_by_key)
    for key in list(adopted_by_key) + list(candidate_by_key):
        if key not in fact_by_key and key not in keys:
            keys.append(key)
    if fmt == "pptx":
        for order in pptx_by_order:
            if ("slide", order) not in keys:
                keys.append(("slide", order))
    keys.sort(key=lambda item: (item[0] != "page", item[1]))
    units: list[dict] = []
    for key in keys:
        pdf_regions = []
        if key[0] == "page":
            try:
                from deeptutor.subjects import document_content_inventory as inventory_module
                pdf_regions = inventory_module.pdf_regions(
                    pdf_blocks.get(key[1], []), page_text=structural_by_key.get(key, ""),
                    repeated=repeated,
                )
            except Exception:
                pdf_regions = []
        adopted = "\n\n".join(_safe_text(row.get("text")) for row in adopted_by_key.get(key, []))
        candidate = "\n\n".join(_safe_text(row.get("text")) for row in candidate_by_key.get(key, []))
        units.append(
            _unit_row(
                variant=variant,
                key=key,
                fact=fact_by_key.get(key),
                adopted=adopted,
                candidate=candidate,
                structural=structural_by_key.get(key, ""),
                quality=quality_by_key.get(key),
                projection=projection,
                effective=effective,
                pptx=pptx_by_order.get(key[1]) if key[0] == "slide" else None,
                source_sha=str(record.get("sha256") or ""),
                source_regions=(pdf_regions if key[0] == "page" else pptx_regions.get(key[1], [])),
                repeated=repeated,
            )
        )
    total: int | None = None
    if fmt == "pdf" and facts:
        total = len(facts)
    elif fmt == "pptx" and (pptx_rows or facts):
        total = len(pptx_rows) if pptx_rows else len(facts)
    coverage = "complete" if total is not None and len(units) == total else "partial" if units else "unknown"
    if total is not None and len(units) > total:
        coverage = "partial"
    return {
        "variant_id": str(variant["variant_id"]),
        "material_id": str(record["material_id"]),
        "format": fmt,
        "filename": record.get("filename"),
        "display_name": None,
        "available": available,
        "availability_reason": unavailable_reason,
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "parse_status": str(projection.get("status") or "unavailable"),
        "parse_signature": projection.get("parser_signature"),
        "parse_revision": projection.get("parse_revision"),
        "text_revision": str(effective.get("text_revision") or ""),
        "effective_text_signature": str(effective.get("effective_text_signature") or ""),
        "text_origin": str(effective.get("origin") or ""),
        "user_edited": bool(effective.get("user_edited")),
        "total": total,
        "unit_count": len(units),
        "coverage": coverage,
        "units": units,
        "notes": (
            ["source_changed"]
            if unavailable_reason == "source_changed"
            else ["source_missing"]
            if unavailable_reason == "source_missing"
            else []
        ),
    }


def pair_source_views(subject_id: str, document: Mapping[str, Any], *, for_alignment: bool = False) -> dict:
    views = {
        str(variant["format"]): source_view(subject_id, variant, for_alignment=for_alignment)
        for variant in document.get("variants") or []
    }
    all_units = [unit for view in views.values() for unit in view.get("units") or []]
    digest = (
        contracts.source_set_digest(document, all_units)
        if all_units and all(view.get("available") and view.get("coverage") == "complete" for view in views.values())
        else None
    )
    return {
        "document_id": document.get("document_id"),
        "source_set_digest": digest,
        "coverage": "complete"
        if digest
        else "unknown"
        if any(view.get("coverage") == "unknown" for view in views.values())
        else "partial",
        "sources": views,
    }
