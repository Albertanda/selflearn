"""Read-only material projections for the SUB-R1 workbench.

Everything here is GET-safe: no directory is created, no lock is taken for a
write, no parser/LLM/embedder is invoked and no vector is returned.  Missing
parse artifacts are reported as ``unavailable``; a saved original remains
downloadable even when its KB is in ``error``.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping, NamedTuple, Sequence
import unicodedata

from deeptutor.services.parsing import cache as parse_cache
from deeptutor.services.parsing import recognition_contracts as recognition_contracts
from deeptutor.services.parsing.office_math import math_formula_status
from deeptutor.services.parsing.recognition_normalize import legacy_text_for_block
from deeptutor.services.parsing.recognition_quality import (
    QUALITY_VERSION,
    private_use_is_suspicious,
)
from deeptutor.subjects import (
    document_state,
    json_store,
    material_catalog,
    material_manifest,
    material_presentation,
    store,
    uploads,
)
from deeptutor.subjects.learning import quality_policy
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

_VIEWS = {
    "document": False,
    "recording": False,
    "raw_transcript": True,
    "cleaned_transcript": True,
}


def _regular(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _confined_subject_path(subject_id: str, relative: str) -> Path:
    directory = store.subject_dir(subject_id)
    return json_store.confined(directory, directory / relative)


def resolve_material_file(subject_id: str, record: Mapping[str, Any]) -> Path:
    if record.get("deleted"):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    relative = str(record.get("storage_path") or "")
    if not relative:
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    path = _confined_subject_path(subject_id, relative)
    if not _regular(path):
        raise WorkbenchError(WorkbenchCode.SOURCE_UNAVAILABLE)
    return path


def available_views(record: Mapping[str, Any]) -> dict:
    filename = str(record.get("filename") or "")
    lower = filename.lower()
    previewable = lower.endswith((".txt", ".md", ".markdown", ".json", ".csv"))
    mime = str(record.get("mime_type") or "application/octet-stream")
    return {
        "original": not bool(record.get("deleted")),
        "download": not bool(record.get("deleted")),
        # Only inert text is previewable inline.  HTML/PDF/office are served as
        # attachments; a browser must not execute uploaded content in the app
        # origin.
        "inline_text": bool(previewable and mime.startswith("text/") or previewable and lower.endswith(".txt")),
        "parsed": None,
        "retrieval_chunks": None,
    }


def _kb_paths(subject_id: str, kb_name: str) -> tuple[Path, Path] | None:
    try:
        return uploads.kb_paths(subject_id, kb_name, create=False)
    except Exception:
        return None


def _index_state(record: Mapping[str, Any]) -> str:
    if record.get("deleted"):
        return "stale"
    from deeptutor.subjects import document_pairs, index_publications
    sid, mid = str(record.get('subject_id') or ''), str(record.get('material_id') or '')
    if sid and mid:
        publication = index_publications.read_state(sid).get('retrieval', {}).get(mid) or {}
        if document_pairs.active_variant_context(sid, mid) is not None or publication.get('document_pair_id'):
            if not document_pairs.publication_current(sid, record, publication):
                return 'stale' if publication else 'not_indexed'
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if record.get("index_state") == "empty":
            return "empty"
        if not lesson_signal_publication.is_current(str(record.get("subject_id")), record):
            return "stale"
    kb_name = record.get("kb_name")
    if not isinstance(kb_name, str) or not kb_name:
        return "not_indexed"
    paths = _kb_paths(str(record.get("subject_id")), kb_name)
    if paths is None:
        return "failed"
    kb_dir, raw_dir = paths
    if not kb_dir.is_dir():
        return "not_indexed"
    try:
        busy = uploads.busy_state(kb_dir)
    except Exception:
        busy = {"busy": False, "worker_alive": False, "queued": False}
    active_job = record.get("active_job_id")
    if active_job and busy.get("busy"):
        return "indexing" if busy.get("worker_alive") else "queued"
    try:
        status = (uploads.read_kb_status(paths[0].parent, kb_name) or {}).get("status")
    except Exception:
        status = None
    try:
        state = material_manifest.load_index_state(
            kb_dir, subject_id=str(record.get("subject_id")), kb_name=kb_name
        )
    except Exception:
        return "failed"
    if state is not None:
        if state.get("status") == "error":
            # Invalidation is a retrieval safety marker, not a failed build.
            # Editing/adopting parsed text must not claim an index job failed.
            if state.get("reason") == "source_text_changed":
                return "stale" if state.get("last_ready") else "not_indexed"
            return "failed"
        try:
            current = material_manifest.fingerprint(material_manifest.source_files(raw_dir))
        except Exception:
            return "failed"
        if state.get("fingerprint") != current:
            return "stale"
        from deeptutor.subjects import material_text

        if state.get("text_set_digest"):
            if state.get("text_set_digest") != material_text.text_set_digest_for_kb(
                str(record.get("subject_id")), kb_name
            ):
                return "stale"
        elif material_text.kb_has_user_edits(str(record.get("subject_id")), kb_name):
            return "stale"
        return "indexed" if status == "ready" else ("queued" if status in ("initializing", "rebuilding", "processing") else "failed")
    if status == "ready":
        return "indexed"
    if status in ("initializing", "rebuilding", "processing"):
        # Prepare-only jobs clear the catalog's active job and explicitly leave
        # retrieval unbuilt. Their legacy KB progress label can remain pending;
        # it is not evidence of a queued index when no work or publication exists.
        if record.get("index_state") == "not_indexed" and not active_job and not busy.get("busy"):
            return "not_indexed"
        return "queued"
    if status == "error":
        return "failed"
    return "not_indexed"


def project_material(
    record: Mapping[str, Any],
    presentation: Mapping[str, Any] | None = None,
    *,
    index_state: str | None = None,
    learning: Mapping[str, Any] | None = None,
) -> dict:
    payload = material_catalog.public_material(record)
    payload["index_state"] = index_state if index_state is not None else _index_state(record)
    payload["presentation"] = dict(presentation or material_presentation.public_file(None))
    if record.get("representation") == "lecture_signals" and not payload["presentation"].get("display_name"):
        payload["presentation"]["display_name"] = record.get("display_name") or record.get("filename")
    payload["learning"] = dict(learning) if learning is not None else None
    return payload


def list_materials(
    subject_id: str,
    *,
    kind: str | None = None,
    include_deleted: bool = False,
) -> tuple[list[dict], str]:
    rows, revision, _legacy = material_catalog.effective_materials(
        subject_id, include_deleted=include_deleted
    )
    if kind is not None:
        rows = [row for row in rows if row.get("kind") == kind]
    rows.sort(key=lambda row: (str(row.get("kind")), str(row.get("filename")).lower(), str(row.get("material_id"))))
    meta = material_presentation.read_meta(subject_id)
    materials_by_id = {str(row["material_id"]): row for row in rows}
    projection = material_presentation.project(subject_id, meta=meta, materials=materials_by_id)
    # Local import avoids the material_text -> material_reader import cycle.
    from deeptutor.subjects.learning import material_semantics

    try:
        semantic_map = material_semantics.effective_material_map(
            subject_id, materials=materials_by_id, presentation_meta=meta
        )
    except store.SubjectNotFoundError:
        # Existing low-level projection tests intentionally use a bare id; the
        # semantic layer is an additive projection and must not turn a read-only
        # material list into a subject-existence requirement.
        semantic_map = {}
    views = []
    index_states = {}
    for row in rows:
        # Fingerprinting and resolving text for a KB can read all of its sources.
        # Rows of the same subject/KB share the result within this request.
        key = (row.get("kb_name"), bool(row.get("active_job_id")), bool(row.get("deleted")), row.get("index_state"),
               row.get("material_id") if row.get("representation") == "lecture_signals" else None)
        if key not in index_states:
            index_states[key] = _index_state(row)
        material_id = str(row["material_id"])
        presentation = projection["presentations"].get(material_id) or material_presentation.file_presentation(
            subject_id, material_id, meta=meta
        )
        views.append(
            project_material(
                row,
                presentation,
                index_state=index_states[key],
                learning=semantic_map.get(material_id),
            )
        )
    return views, revision


def get_material(subject_id: str, material_id: str) -> tuple[dict, dict, str]:
    record, revision, legacy = material_catalog.find_material(subject_id, material_id)
    meta = material_presentation.read_meta(subject_id)
    presentation = material_presentation.file_presentation(subject_id, material_id, meta=meta)
    from deeptutor.subjects.learning import material_semantics

    try:
        learning = material_semantics.effective_material(
            subject_id, material_id, record=record, presentation_meta=meta
        )
    except store.SubjectNotFoundError:
        learning = None
    public = project_material(record, presentation, learning=learning)
    detail = {
        **public,
        "available_views": available_views(record),
        "legacy_projection": bool(legacy),
    }
    return detail, record, revision


def _parse_candidates(cache_root: Path, source_hash: str) -> list[Path]:
    cache_root = json_store.confined(cache_root, cache_root)
    directory = cache_root / source_hash[:2] / source_hash
    directory = json_store.confined(cache_root, directory)
    if not directory.is_dir():
        return []
    out = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return []
    for child in children:
        if not child.name.startswith(".") and child.is_dir() and not child.is_symlink() and (child / parse_cache.MANIFEST_FILENAME).is_file():
            manifest = _read_parse_manifest(child)
            signature = str(manifest.get("signature") or child.name)
            if (directory / f"{signature}.current.json").is_file():
                if parse_cache.lookup(cache_root, source_hash, signature) != child:
                    continue
            out.append(child)
    # The directory name is the parser signature, a stable content-addressed
    # identity. Directory mtime is deliberately not part of this ordering.
    out.sort(key=lambda item: item.name)
    return out


def _read_parse_manifest(directory: Path) -> dict:
    try:
        payload = json.loads((directory / parse_cache.MANIFEST_FILENAME).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _blocks_from_ir(markdown: str, blocks: Sequence[Mapping[str, Any]] | None, *, default_unit: str = "page") -> list[dict]:
    out: list[dict] = []
    def append_text(text: str, *, block_index: int, start: int | None, page=None, slide=None, parser_position=None, section=None, formula_kind=False, formula_status=None, derived_from=None, image_status=None, quality_status=None, quality_reason=None):
        for part, offset in enumerate(range(0, len(text), 4000)):
            chunk = text[offset:offset + 4000]
            item = {"id": f"blk_{block_index + 1:05d}_{part:04d}", "text": chunk,
                    "page": page, "slide": slide, "section": section,
                    "parser_position": parser_position,
                    "char_range": None if start is None else
                    {"start": start + offset, "end": start + offset + len(chunk), "unit": "codepoint"}}
            if formula_kind:
                item["kind"] = "formula"
            if formula_status:
                item["formula_status"] = str(formula_status)
            if image_status:
                item["image_status"] = str(image_status)
            if quality_status:
                item["quality_status"] = str(quality_status)
            if quality_reason:
                item["quality_reason"] = str(quality_reason)
            if isinstance(derived_from, dict) and derived_from:
                item["derived_from"] = dict(derived_from)
            out.append(item)
    if blocks:
        for index, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            # The old projection copied only ``text``/``content``, which
            # silently dropped MinerU list_items, table_body, captions and
            # formulas. The shared normalizer returns exactly one readable
            # text value per upstream block (never the raw HTML and never the
            # whole Markdown as a duplicate).
            text, structurally_complete = legacy_text_for_block(block)
            if not text:
                continue
            page = None
            position = None
            raw_page = block.get("page_idx")
            if type(raw_page) is int and raw_page >= 0:
                page = raw_page + 1
                position = {"field": "page_idx", "value": raw_page, "basis": "zero_based"}
            elif type(block.get("page")) is int:
                # Generic `page` has no engine-independent basis. Retain the
                # parser's fact without inventing a physical page number.
                position = {"field": "page", "value": block["page"], "basis": "unknown"}
            raw_slide = block.get("slide_idx")
            slide = raw_slide + 1 if type(raw_slide) is int and raw_slide >= 0 else None
            if default_unit == "slide" and page is not None and slide is None:
                slide, page = page, None
            if position is None and type(raw_slide) is int and raw_slide >= 0:
                position = {"field": "slide_idx", "value": raw_slide, "basis": "zero_based"}
            section = block.get("section")
            if not isinstance(section, str) or not section.strip():
                section = None
            else:
                section = section.strip()[:1000]
            quality_status = block.get("quality_status")
            quality_reason = block.get("quality_reason")
            if not structurally_complete and not quality_status:
                quality_status = "needs_review"
                quality_reason = "unsupported_table_structure"
            kind = str(block.get("type") or "").lower()
            image_status = block.get("image_status")
            if kind in {"image", "chart", "figure", "diagram"}:
                image_status = image_status or "needs_review"
            append_text(
                text,
                block_index=index,
                start=None,
                page=page,
                slide=slide,
                parser_position=position,
                section=section,
                formula_kind=kind in {"formula", "equation", "interline_equation", "inline_equation"},
                formula_status=block.get("formula_status"),
                image_status=image_status,
                quality_status=quality_status,
                quality_reason=quality_reason,
                derived_from=block.get("derived_from"),
            )
        if out:
            return out
    paragraphs = re.split(r"\r?\n[ \t]*\r?\n", markdown)
    cursor = 0
    for index, text in enumerate(part.strip() for part in paragraphs if part.strip()):
        start = markdown.find(text, cursor)
        if start < 0:
            start = cursor
        cursor = start + len(text)
        append_text(text, block_index=index, start=start)
    return out


PAGE_QUALITY_STRATEGY = "pdf-page-quality-v1"


@lru_cache(maxsize=16)
def _source_unit_facts(path: Path, source_hash: str) -> list[dict[str, Any]]:
    try:
        from deeptutor.services.parsing.recognition_quality import source_units

        return [dict(row) for row in source_units(path) if isinstance(row, dict)]
    except Exception:
        return []


def _merge_source_unit_pages(
    pages: Sequence[Mapping[str, Any]], source_facts: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Keep legacy quality rows and add physical units missing from old sidecars.

    A missing sidecar row is unknown evidence, not an empty page and not a
    healthy page. Existing rows keep their stored status/reason.
    """

    by_key: dict[tuple[str, int], dict[str, Any]] = {}
    for raw in pages:
        row = dict(raw)
        page = row.get("page")
        slide = row.get("slide")
        if type(page) is int and page >= 1:
            by_key[("page", page)] = row
        elif type(slide) is int and slide >= 1:
            by_key[("slide", slide)] = row
    for fact in source_facts:
        page = fact.get("page")
        slide = fact.get("slide")
        key = ("page", page) if type(page) is int else ("slide", slide)
        if key[0] == "page" and type(key[1]) is not int:
            continue
        if key[0] == "slide" and type(key[1]) is not int:
            continue
        current = by_key.get(key)
        source_fields = {
            "has_source_text": fact.get("has_text"),
            "has_source_visual": fact.get("has_visual"),
            "has_visible_content": fact.get("has_visible_content"),
            "content_kind": fact.get("content_kind"),
            "source_fonts": list(fact.get("source_fonts") or []),
            "source_private_use_count": fact.get("private_use_count"),
            "source_facts_known": fact.get("facts_known"),
        }
        if current is not None:
            current.update(source_fields)
            continue
        row = {
            "page": page if key[0] == "page" else None,
            "page_idx": page - 1 if key[0] == "page" else None,
            "slide": slide if key[0] == "slide" else None,
            "chars": 0,
            "replacement_count": 0,
            "replacement_ratio": 0.0,
            "isolated_surrogate_count": 0,
            "control_character_count": 0,
            "private_use_count": None,
            "empty": False,
            "has_visual_content": fact.get("has_visual"),
            "source_fonts": list(fact.get("source_fonts") or []),
            "source_private_use_count": fact.get("private_use_count"),
            "source_facts_known": fact.get("facts_known"),
            "content_kind": fact.get("content_kind"),
            "has_visible_content": fact.get("has_visible_content"),
            "has_source_text": fact.get("has_text"),
            "has_source_visual": fact.get("has_visual"),
            "status": "unknown",
            "reason": "legacy_page_missing",
            "strategy": "legacy-source-unit",
            "derived": False,
        }
        by_key[key] = row
    out = list(by_key.values())
    out.sort(key=lambda row: (
        row.get("page") is None,
        int(row.get("page") or 0),
        row.get("slide") is None,
        int(row.get("slide") or 0),
    ))
    return out


def _read_page_quality(candidate: Path) -> dict | None:
    for path in candidate.rglob("*_page_quality.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("pages"), list):
            return payload
    return None


def _page_quality_from_legacy_blocks(
    projected: Sequence[Mapping[str, Any]], *, parser_signature: str, unit: str = "page"
) -> list[dict]:
    pages: dict[int, dict] = {}
    for row in projected:
        page = row.get(unit)
        if not isinstance(page, int) or page < 1:
            continue
        text = str(row.get("text") or "")
        item = pages.setdefault(
            page,
            {
                unit: page,
                "page_idx": page - 1 if unit == "page" else None,
                "chars": 0,
                "replacement_count": 0,
                "isolated_surrogate_count": 0,
                "control_character_count": 0,
                "private_use_count": 0,
                "_text": [],
            },
        )
        item["chars"] += len(text)
        item["replacement_count"] += text.count("\ufffd")
        item["isolated_surrogate_count"] += sum(
            1 for char in text if unicodedata.category(char) == "Cs"
        )
        item["control_character_count"] += sum(
            1
            for char in text
            if unicodedata.category(char) == "Cc" and char not in "\n\r\t"
        )
        item["private_use_count"] += sum(
            1 for char in text if unicodedata.category(char) == "Co"
        )
        item["_text"].append(text)
    out: list[dict] = []
    for page in sorted(pages):
        item = dict(pages[page])
        joined = "\n".join(item.pop("_text", []))
        ratios = item["replacement_count"] / item["chars"] if item["chars"] else 0.0
        reasons: list[str] = []
        if item["isolated_surrogate_count"]:
            reasons.append("isolated_surrogate")
        if item["control_character_count"]:
            reasons.append("control_character")
        if item["private_use_count"] and private_use_is_suspicious(joined):
            reasons.append("private_use_characters")
        if math_formula_status(joined):
            reasons.append("math_syntax_error")
        if item["replacement_count"] >= 3 and ratios >= 0.01:
            reasons.append("replacement_characters")
        elif item["replacement_count"]:
            reasons.append("replacement_characters_minor")
        if any(
            code in {
                "isolated_surrogate",
                "control_character",
                "private_use_characters",
                "math_syntax_error",
                "replacement_characters",
            }
            for code in reasons
        ):
            status = "needs_review"
        elif reasons:
            status = "warning"
        else:
            status = "complete"
        out.append(
            {
                **item,
                "replacement_ratio": round(ratios, 6),
                "reasons": reasons,
                "empty": False,
                "has_visual_content": None,
                "parser_signature": str(parser_signature)[:200],
                "strategy": "legacy-block-recompute",
                "private_use_count": item.get("private_use_count", 0),
                "status": status,
                "reason": reasons[0] if reasons else "",
            }
        )
    return out


def _quality_signature(pages: Sequence[Mapping[str, Any]], parser_signature: str) -> str:
    payload = {
        "parser_signature": str(parser_signature),
        "pages": [
            {
                "page": row.get("page"),
                "chars": row.get("chars"),
                "replacement_count": row.get("replacement_count"),
                "status": row.get("status"),
                "reason": row.get("reason"),
                "strategy": row.get("strategy"),
            }
            for row in pages
        ],
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()


def _quality_summary(pages: Sequence[Mapping[str, Any]]) -> dict:
    hard = [row for row in pages if row.get("status") in ("needs_review", "unreadable")]
    warnings = [row for row in pages if row.get("status") == "warning"]
    empty = [row for row in pages if row.get("status") == "empty"]
    physical_pages = [row for row in pages if isinstance(row.get("page"), int)]
    physical_slides = [row for row in pages if isinstance(row.get("slide"), int)]
    return {
        "page_count": len(physical_pages),
        "slide_count": len(physical_slides),
        "needs_review_pages": [int(row["page"]) for row in hard if isinstance(row.get("page"), int)],
        "needs_review_slides": [int(row["slide"]) for row in hard if isinstance(row.get("slide"), int)],
        "warning_pages": [int(row["page"]) for row in warnings if isinstance(row.get("page"), int)],
        "warning_slides": [int(row["slide"]) for row in warnings if isinstance(row.get("slide"), int)],
        "empty_pages": [int(row["page"]) for row in empty if isinstance(row.get("page"), int)],
        "empty_slides": [int(row["slide"]) for row in empty if isinstance(row.get("slide"), int)],
    }


def _projection_quality(
    projected: Sequence[Mapping[str, Any]],
    manifest: Mapping[str, Any],
    *,
    page_quality: Sequence[Mapping[str, Any]] = (),
    legacy_pdf_quality: bool = False,
) -> tuple[str, str, list[dict], dict]:
    image_derived_pages = {
        int(row["page"])
        for row in projected
        if isinstance(row.get("page"), int)
        and isinstance(row.get("derived_from"), dict)
        and row["derived_from"].get("kind") == "image_ocr"
    }
    normalized_pages: list[dict] = []
    for raw in page_quality:
        row = dict(raw)
        page = row.get("page")
        if page in image_derived_pages and str(row.get("status") or "") not in {"unreadable", "empty"}:
            row["status"] = "needs_review"
            row["reason"] = "artifact_needs_review"
        normalized_pages.append(row)
    pages = quality_policy.annotate_legacy_pages(normalized_pages)
    hard = [row for row in pages if row.get("status") in ("needs_review", "unreadable")]
    warnings = [row for row in pages if row.get("status") == "warning"]
    status = str(manifest.get("status") or "")
    if status in ("needs_review", "partial"):
        quality, reason = "needs_review", "artifact_needs_review"
    elif hard:
        quality = "needs_review"
        reason = str(hard[0].get("reason") or "replacement_characters")
    elif warnings:
        quality, reason = "warning", str(warnings[0].get("reason") or "replacement_characters_minor")
    elif legacy_pdf_quality:
        # Missing page rows mean blank-page/physical-page coverage is unproven.
        # Do not let an old cache look complete merely because its selected
        # pages happened to contain no U+FFFD.
        quality, reason = "needs_review", "quality_unmeasured"
    elif any(
        row.get("formula_status") == "needs_review"
        or row.get("image_status") == "needs_review"
        or (
            isinstance(row.get("derived_from"), dict)
            and row["derived_from"].get("kind") in ("image_ocr", "pdf_page_ocr")
        )
        for row in projected
    ):
        quality, reason = "needs_review", "artifact_needs_review"
    else:
        quality, reason = "complete", ""
    return quality, reason, pages, _quality_summary(pages)



def _read_document_parsing_readonly() -> dict:
    """Load document-parsing settings without migration/create writes.

    The normal loader intentionally creates/normalizes its JSON file on first
    access. A material GET must not do that, so this helper reads the existing
    file (or in-memory defaults), applies the same pure normalizer and process
    overrides, and never calls the save/migrate paths.
    """

    from deeptutor.services.config import runtime_settings as rs

    service = rs.get_runtime_settings_service()
    path = service.path_for(rs.DOCUMENT_PARSING_SETTINGS_NAME)
    raw: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except Exception:
            raw = {}
    normalized = service._normalize_document_parsing(
        {**rs.DEFAULT_DOCUMENT_PARSING_SETTINGS, **raw}
    )
    engines = dict(normalized.get("engines") or {})
    mineru = dict(engines.get("mineru") or {})
    engines["mineru"] = service._apply_mineru_process_overrides(mineru)
    return {**normalized, "engines": engines}


def _desired_parse() -> dict:
    """Resolve the current output-affecting parser identity read-only."""

    engine = ""
    try:
        from deeptutor.services.parsing.engines.factory import get_parser

        settings = _read_document_parsing_readonly()
        engine = str(settings.get("engine") or "text_only").strip().lower()
        slice_ = dict((settings.get("engines") or {}).get(engine) or {})
        if engine == "text_only":
            config: Any = {}
        elif engine == "deepseek":
            from deeptutor.services.parsing.engines.deepseek.engine import DeepSeekConfig

            config = DeepSeekConfig(purpose=str(slice_.get("purpose") or "text_recognition"))
        elif engine == "mineru":
            from deeptutor.services.parsing.engines.mineru.config import MinerUConfig

            config = MinerUConfig(
                mode=str(slice_.get("mode") or "local"),
                api_base_url=str(slice_.get("api_base_url") or "https://mineru.net"),
                api_token="",
                local_cli_path=str(slice_.get("local_cli_path") or ""),
                model_download_source=str(slice_.get("model_download_source") or "huggingface"),
                model_download_endpoint=str(slice_.get("model_download_endpoint") or ""),
                model_version=str(slice_.get("model_version") or "pipeline"),
                language=str(slice_.get("language") or "auto"),
                enable_formula=bool(slice_.get("enable_formula", True)),
                enable_table=bool(slice_.get("enable_table", True)),
                is_ocr=bool(slice_.get("is_ocr", False)),
                allow_local_model_download=bool(
                    slice_.get("allow_local_model_download", False)
                ),
            )
        else:
            # Other engines are outside DOC-R1's explicit cloud/local matrix.
            # Do not fall back to a loader that may create settings files on GET.
            return {
                "engine": engine,
                "backend_mode": str(slice_.get("mode") or ""),
                "model_version": slice_.get("model_version"),
                "signature": None,
            }
        parser = get_parser(engine)
        mode = getattr(config, "mode", None)
        if not isinstance(mode, str):
            mode = "builtin" if engine == "text_only" else ""
        return {
            "engine": engine,
            "backend_mode": mode,
            "model_version": getattr(config, "model_version", None),
            "signature": parser.signature(config).hash(),
        }
    except Exception:
        return {
            "engine": engine,
            "backend_mode": "",
            "model_version": None,
            "signature": None,
        }


def _settings_issue() -> dict:
    return {
        "code": "settings_outdated",
        "severity": "info",
        "page": None,
        "slide": None,
        "block_ids": [],
        "evidence_kind": "deterministic",
    }


def _coverage_from_pages(
    pages: Sequence[Mapping[str, Any]],
    *,
    complete: bool,
) -> dict:
    units: list[dict] = []
    for row in pages:
        page = row.get("page") if type(row.get("page")) is int else None
        slide = row.get("slide") if type(row.get("slide")) is int else None
        if page is None and slide is None:
            continue
        status = str(row.get("status") or "")
        state = {
            "complete": "recognized",
            "warning": "needs_review",
            "needs_review": "needs_review",
            "unreadable": "unprocessed",
            "empty": "empty_confirmed",
        }.get(status, "unprocessed")
        units.append({"page": page, "slide": slide, "state": state})
    return {
        "total": len(units) if units else None,
        "units": units,
        "complete": bool(complete and units),
    }


def _document_recognition(projection: Mapping[str, Any]) -> dict:
    """Namespaced status fields shared by preview and the future status API."""

    return {
        "parse_selection": projection.get("parse_selection"),
        "parse_revision": projection.get("parse_revision"),
        "legacy_state": projection.get("legacy_state"),
        "actual_engine": projection.get("actual_engine"),
        "actual_backend_mode": projection.get("actual_backend_mode"),
        "actual_model_version": projection.get("actual_model_version"),
        "actual_parser_signature": projection.get("actual_parser_signature"),
        "desired_engine": projection.get("desired_engine"),
        "desired_backend_mode": projection.get("desired_backend_mode"),
        "desired_model_version": projection.get("desired_model_version"),
        "desired_parser_signature": projection.get("desired_parser_signature"),
        "settings_match": bool(projection.get("settings_match")),
        "needs_reparse": bool(projection.get("needs_reparse")),
        "parse_required": bool(projection.get("parse_required", True)),
        "selection_error": projection.get("selection_error"),
        "coverage": dict(projection.get("coverage") or {}),
        "issues": [dict(row) for row in projection.get("document_issues") or []],
    }


def _pinned_projection(
    document: Mapping[str, Any],
    *,
    desired: Mapping[str, Any],
) -> dict:
    pages = quality_policy.annotate_recognition_pages(
        document_state.quality_pages(document), document
    )
    issues = quality_policy.recognition_issues(document)
    request = document.get("engine_request") or {}
    actual_engine = str(request.get("engine") or "")
    actual_mode = str(request.get("backend_mode") or "")
    actual_signature = str(request.get("parser_signature") or "")
    settings_match = bool(
        desired.get("signature")
        and actual_engine == str(desired.get("engine") or "")
        and actual_signature == str(desired.get("signature") or "")
    )
    if not settings_match:
        issues.append(_settings_issue())
    quality = recognition_contracts.to_legacy_quality(str(document.get("quality") or "unknown"))
    hard = [row for row in issues if row.get("severity") in {"warning", "error"}]
    if quality == "complete" and hard:
        quality = "needs_review"
    quality_reason = str(hard[0].get("code") or "") if hard else ""
    if not quality_reason and quality != "complete":
        quality_reason = "coverage_needs_review"
    coverage = dict(document.get("coverage") or {})
    summary = _quality_summary(pages)
    summary["coverage_complete"] = bool(coverage.get("complete"))
    summary["coverage_total"] = coverage.get("total")
    return {
        "status": "available",
        "parser_signature": actual_signature,
        "artifact_sha256": str(document.get("artifact_sha256") or ""),
        "source_file_sha256": str(document.get("source_sha256") or ""),
        "quality": quality,
        "quality_reason": quality_reason,
        "quality_pages": pages,
        "quality_summary": summary,
        "quality_signature": document_state.quality_signature(document),
        "quality_basis": "document-recognition-v1",
        "quality_version": request.get("quality_version") or "unknown",
        "evaluated_quality_version": QUALITY_VERSION,
        "quality_version_current": request.get("quality_version") == QUALITY_VERSION,
        "page_ocr_pages": [],
        "legacy_parser": False,
        "derived": any(
            isinstance(block, Mapping) and block.get("formula_source") == "vision"
            for block in document.get("blocks") or []
        ),
        "blocks": document_state.text_blocks(document),
        "parse_selection": "pinned",
        "parse_revision": str(document.get("parse_revision") or ""),
        "legacy_state": "pinned",
        "actual_engine": actual_engine,
        "actual_backend_mode": actual_mode,
        "actual_model_version": request.get("model_version"),
        "actual_parser_signature": actual_signature,
        "desired_engine": desired.get("engine"),
        "desired_backend_mode": desired.get("backend_mode"),
        "desired_model_version": desired.get("model_version"),
        "desired_parser_signature": desired.get("signature"),
        "settings_match": settings_match,
        "needs_reparse": not settings_match,
        "parse_required": True,
        "selection_error": None,
        "coverage": coverage,
        "document_issues": issues,
        "recognition_block_count": len(document.get("blocks") or []),
        "documents_asset_count": len(document.get("assets") or []),
    }


def _error_projection(
    *,
    source_hash: str,
    desired: Mapping[str, Any],
    status: str,
    code: str,
    legacy_state: str,
    candidates: Sequence[Mapping[str, Any]] = (),
) -> dict:
    return {
        "status": status,
        "parser_signature": None,
        "artifact_sha256": source_hash,
        "source_file_sha256": source_hash,
        "quality": "needs_review",
        "quality_reason": code,
        "quality_pages": [],
        "quality_summary": _quality_summary([]),
        "quality_signature": "",
        "quality_basis": "",
        "page_ocr_pages": [],
        "legacy_parser": False,
        "derived": False,
        "blocks": [],
        "parse_selection": legacy_state,
        "parse_revision": None,
        "legacy_state": legacy_state,
        "actual_engine": None,
        "actual_backend_mode": None,
        "actual_model_version": None,
        "actual_parser_signature": None,
        "desired_engine": desired.get("engine"),
        "desired_backend_mode": desired.get("backend_mode"),
        "desired_model_version": desired.get("model_version"),
        "desired_parser_signature": desired.get("signature"),
        "settings_match": False,
        "needs_reparse": True,
        "parse_required": True,
        "selection_error": code,
        "coverage": {"total": None, "units": [], "complete": False},
        "document_issues": [],
        "recognition_block_count": 0,
        "documents_asset_count": 0,
        "legacy_candidates": [dict(row) for row in candidates],
    }


class OriginalParserIR(NamedTuple):
    path: Path
    source_sha256: str
    signature: str
    manifest: dict
    markdown: str
    blocks: list[dict] | None


def original_parser_ir(subject_id: str, record: Mapping[str, Any]) -> OriginalParserIR | None:
    """Read the parser IR before page OCR overlays, using the verified material's cache."""
    try:
        path = resolve_material_file(subject_id, record)
        full_hash = _sha(path)
        if full_hash != record.get("sha256"):
            return None
        pinned = document_state.pinned_revision(subject_id, record)
    except (OSError, WorkbenchError, document_state.DocumentStateError):
        return None
    cache_root = store.current_subject_paths().get_parse_cache_root()
    pinned_signature = ((pinned or {}).get("engine_request") or {}).get("parser_signature")
    wanted = pinned_signature or _desired_parse().get("signature")
    available = []
    for key in (full_hash, full_hash[:16]):
        for directory in _parse_candidates(cache_root, key):
            manifest = _read_parse_manifest(directory)
            engine = manifest.get("engine")
            signature = str(manifest.get("signature") or "")
            if (not engine or engine in {"source_ocr", "pdf_page_ocr"} or not signature
                    or manifest.get("source_hash") not in (full_hash, key)
                    or manifest.get("source_sha256", full_hash) != full_hash
                    or not (directory.name == signature or directory.name.startswith((signature+"-", signature+"_")))):
                continue
            available.append((signature, directory, manifest))
    matching = [entry for entry in available if entry[0] == wanted]
    # A pinned parser identity is authoritative when other engines share the cache.
    choices = matching if pinned_signature else (matching or available)
    if len(choices) != 1:
        return None
    signature, directory, manifest = choices[0]
    try:
        markdown, blocks, _ = parse_cache.load_ir(directory)
    except (OSError, ValueError, TypeError):
        return None
    return OriginalParserIR(path, full_hash, signature, manifest, markdown, blocks)


def original_parser_pages(subject_id: str, record: Mapping[str, Any]) -> dict[int, dict]:
    """Project pages from the parser cache, before OCR overlays."""
    ir = original_parser_ir(subject_id, record)
    if ir is None:
        return {}
    path, full_hash, signature, manifest, markdown, blocks = ir
    unit = "slide" if path.suffix.lower() == ".pptx" else "page"
    rows = _blocks_from_ir(markdown, blocks, default_unit=unit)
    grouped: dict[int, list[str]] = {}
    for row in rows:
        page = row.get(unit)
        if type(page) is int and page > 0 and row.get("text", "").strip():
            grouped.setdefault(page, []).append(row["text"].strip())
    result = {}
    for page, texts in grouped.items():
        text = "\n\n".join(texts)
        checksum = hashlib.sha256(text.encode("utf-8")).hexdigest()
        result[page] = {"text": text, "source_sha256": full_hash, "parser_signature": signature,
                        "artifact_sha256": checksum, "engine": manifest["engine"],
                        "model_version": manifest.get("model_version"), "physical_number": page}
    return result


def _legacy_candidate_projection(
    subject_id: str,
    record: Mapping[str, Any],
    path: Path,
    source_hash: str,
    candidate: Path,
    *,
    desired: Mapping[str, Any],
) -> dict | None:
    """Read one legacy cache candidate without choosing it by mtime."""

    manifest = _read_parse_manifest(candidate)
    manifest_hash = str(manifest.get("source_hash") or "")
    if manifest_hash and manifest_hash not in {source_hash, source_hash[:16]}:
        return None
    manifest_signature = str(manifest.get("signature") or "")
    if manifest_signature and not (
        candidate.name == manifest_signature
        or candidate.name.startswith(manifest_signature + "_")
        or candidate.name.startswith(manifest_signature + "-")
    ):
        return None
    if manifest.get("engine") == "pdf_page_ocr":
        # Page OCR is an override keyed by physical page, not a replacement
        # full-document source. It is merged below onto the base parse.
        return None
    if manifest.get("engine") == "source_ocr":
        from deeptutor.subjects import source_ocr

        if source_ocr.load_ocr_artifact_directory(path, candidate, full_sha=source_hash) is None:
            return None
    legacy_signatures: dict[str, str] = {}
    try:
        from deeptutor.services.parsing.engines.text_only.engine import TextOnlyParser
        from deeptutor.services.parsing.signature import ParserSignature

        text_only_signature = TextOnlyParser().signature({}).hash()
        for version in ("builtin-v2", "builtin-v3", "builtin-v4", "builtin-v5", "builtin-v6"):
            legacy_signatures[ParserSignature.build("text_only", version, {}).hash()] = version
    except Exception:
        text_only_signature = None
    legacy_parser = False
    if (
        str(manifest.get("engine") or "").lower() == "text_only"
        and text_only_signature
        and str(manifest.get("signature") or "") != text_only_signature
    ):
        legacy_version = legacy_signatures.get(str(manifest.get("signature") or ""))
        is_pdf = path.suffix.lower() == ".pdf"
        if legacy_version in {"builtin-v3", "builtin-v4", "builtin-v5", "builtin-v6"} or (
            is_pdf and legacy_version == "builtin-v2"
        ):
            legacy_parser = True
        else:
            return None
    try:
        markdown, blocks, _asset = parse_cache.load_ir(candidate)
    except Exception:
        return None
    page_payload = _read_page_quality(candidate)
    if not markdown and not blocks and not page_payload:
        return None
    # A picture-only slide has a physical position even when the only Markdown
    # is the parser's diagnostic note. Keep that note out of the source text.
    empty_slide_numbers = {
        block["slide_idx"] + 1 for block in blocks or []
        if path.suffix.lower() == ".pptx" and manifest.get("engine") == "text_only"
        and isinstance(block, dict) and block.get("type") == "empty_slide"
        and type(block.get("slide_idx")) is int and block["slide_idx"] >= 0
    }
    projected = _blocks_from_ir(
        "" if empty_slide_numbers and all(isinstance(b, dict) and b.get("type") == "empty_slide"
                                         for b in blocks) else markdown, blocks,
        default_unit="slide" if path.suffix.lower() == ".pptx" else "page",
    )
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
        # A single image is physical page 1; OCR blocks produced by the image
        # adapter carry no page index and must still be locatable.
        for row in projected:
            if row.get("page") is None and row.get("slide") is None:
                row["page"] = 1
    if not projected and not page_payload and not empty_slide_numbers:
        return None
    pages: list[dict] = []
    legacy_pdf_quality = False
    suffix = path.suffix.lower()
    unit = "slide" if suffix == ".pptx" else "page"
    source_facts = _source_unit_facts(path, source_hash)
    measured = _page_quality_from_legacy_blocks(
        projected, parser_signature=str(manifest.get("signature") or ""), unit=unit,
    ) if source_facts or suffix == ".pdf" else []
    if page_payload is not None:
        pages = [dict(row) for row in page_payload.get("pages") or [] if isinstance(row, dict)]
    elif measured:
        pages = measured
        legacy_pdf_quality = suffix == ".pdf"
    measured_by_unit = {row[unit]: row for row in measured}
    text_by_unit: dict[int, list[str]] = {}
    for block in projected:
        if type(block.get(unit)) is int:
            text_by_unit.setdefault(block[unit], []).append(block["text"])
    facts_by_unit = {row[unit]: row for row in source_facts}
    if page_payload is not None:
        existing_numbers = {row.get(unit) for row in pages}
        pages.extend(row for row in measured if row[unit] not in existing_numbers
                     and row["status"] in {"needs_review", "warning"})
    slide_issues = {}
    if suffix == ".pptx":
        from deeptutor.services.parsing import pptx_formula_objects as formulas
        catalog = formulas.objects_for_material(subject_id, record)
        if catalog:
            objects = formulas.objects_by_slide(catalog)
            slide_blocks = {}
            for block in projected:
                slide_blocks.setdefault(block.get("slide"), []).append(block)
            for slide in catalog["slides"]:
                number = slide["slide"]
                aligned = formulas.align_slide(objects.get(number, []), slide_blocks.get(number, []))
                slide_issues[number] = formulas.alignment_issues(aligned, not slide["inventory_complete"])
    for row in pages:
        number = row.get(unit)
        metrics = measured_by_unit.get(number, {})
        fact = facts_by_unit.get(number, {})
        row["evaluated_quality_version"] = QUALITY_VERSION
        if (page_payload is not None and not text_by_unit.get(number)
                and fact.get("facts_known") and fact.get("has_visible_content")
                and fact.get("content_kind") != "decorative"
                and row.get("status") in {"complete", "empty"}):
            # Cached page metadata is not proof that the corresponding text
            # survived. A known nonblank source cannot be a green empty row.
            reason = "missing_page" if fact.get("has_text") else "no_text_visual"
            row.update(status="unreadable", reason=reason, reasons=[reason])
        if metrics:
            row["private_use_count"] = metrics["private_use_count"]
        extra = list(slide_issues.get(number, []))
        if "private_use_characters" in metrics.get("reasons", []):
            extra.append("private_use_characters")
        if any(char in text for char in fact.get("math_private_chars", "")
               for text in text_by_unit.get(number, [])):
            extra.append("symbol_font_suspected")
        if (manifest.get("engine") == "text_only" and (fact.get("has_substantial_image") or fact.get("has_substantial_vector"))
                and row.get("status") in {"complete", "warning", "needs_review"}):
            extra.append("unprocessed_visual")
        if extra:
            reasons = list(row.get("reasons") or ([row["reason"]] if row.get("reason") else []))
            row["reasons"] = list(dict.fromkeys(reasons + extra))
            if row.get("status") in {"complete", "empty", "warning", "needs_review"}:
                row["status"] = "needs_review"
                row["reason"] = row["reasons"][0]
    source_unit_added = bool(set(facts_by_unit).difference(row.get(unit) for row in pages))
    if source_facts:
        pages = _merge_source_unit_pages(pages, source_facts)
    for row in pages:
        if (row.get("slide") in empty_slide_numbers and row.get("status") == "unknown"
                and row.get("source_facts_known") and row.get("has_source_visual")
                and row.get("content_kind") in {"image", "vector", "mixed"}):
            row.update(status="unreadable", reason="no_text_visual", reasons=["no_text_visual"])
    page_ocr_pages: list[int] = []
    override_digest = ""
    if path.suffix.lower() == ".pdf":
        from deeptutor.subjects.pdf_page_candidates import material_ocr_overrides

        overrides = material_ocr_overrides(subject_id, record, path, source_hash)
        if overrides:
            page_ocr_pages = [int(row["page"]) for row in overrides]
            override_digest = hashlib.sha256(
                "|".join(
                    f"{row['page']}:{row.get('artifact_sha256')}" for row in overrides
                ).encode("utf-8")
            ).hexdigest()
            override_rows: list[dict] = []
            for artifact in overrides:
                ocr_rows = _blocks_from_ir(
                    str(artifact.get("text") or ""), artifact.get("blocks") or []
                )
                for row in ocr_rows:
                    row["id"] = f"pdfocr_p{int(artifact['page']):04d}_{row['id']}"
                    row["quality_status"] = "needs_review"
                    row["quality_reason"] = "pdf_page_ocr_reprocessed"
                override_rows.extend(ocr_rows)
            replaced = set(page_ocr_pages)
            projected = [
                row
                for row in projected
                if not (isinstance(row.get("page"), int) and int(row["page"]) in replaced)
            ]
            projected.extend(override_rows)
            projected.sort(
                key=lambda row: (
                    row.get("page") is None,
                    int(row.get("page") or 0),
                )
            )
            by_page_existing = {
                int(row["page"]): row
                for row in pages
                if isinstance(row.get("page"), int)
            }
            for artifact in overrides:
                page_number = int(artifact["page"])
                text = str(artifact.get("text") or "")
                by_page_existing[page_number] = {
                    "page": page_number,
                    "page_idx": page_number - 1,
                    "chars": len(text),
                    "replacement_count": text.count("\ufffd"),
                    "replacement_ratio": round(text.count("\ufffd") / max(1, len(text)), 6),
                    "empty": not bool(text),
                    "has_visual_content": True,
                    "status": "needs_review",
                    "reason": "pdf_page_ocr_reprocessed",
                    "strategy": "pdf-page-ocr-v1",
                    "derived": True,
                }
            pages = [by_page_existing[key] for key in sorted(by_page_existing)]
            # A selected-page override cannot prove coverage of omitted legacy pages.
    by_page = {row[unit]: row for row in pages if type(row.get(unit)) is int}
    for row in projected:
        page = row.get(unit)
        if isinstance(page, int) and page in by_page:
            row["quality_status"] = str(by_page[page].get("status") or "")
            row["quality_reason"] = str(by_page[page].get("reason") or "")
    quality, quality_reason, pages, quality_summary = _projection_quality(
        projected,
        manifest,
        page_quality=pages,
        legacy_pdf_quality=legacy_pdf_quality,
    )
    if page_ocr_pages and quality == "needs_review":
        quality_reason = "pdf_page_ocr_reprocessed"
    signature = manifest.get("signature") or candidate.name
    quality_signature = _quality_signature(pages, str(signature))
    base_artifact = (
        hashlib.sha256(markdown.encode("utf-8")).hexdigest()
        if markdown
        else hashlib.sha256(json.dumps(blocks or [], ensure_ascii=False).encode()).hexdigest()
    )
    artifact_sha = (
        hashlib.sha256((base_artifact + override_digest).encode("utf-8")).hexdigest()
        if override_digest
        else base_artifact
    )
    actual_engine = str(manifest.get("engine") or "")
    actual_signature = str(signature)
    settings_match = bool(
        desired.get("signature")
        and actual_engine == str(desired.get("engine") or "")
        and actual_signature == str(desired.get("signature") or "")
    )
    coverage_complete = bool(pages) and not legacy_pdf_quality and not page_ocr_pages
    coverage = _coverage_from_pages(pages, complete=coverage_complete)
    if source_facts:
        coverage["total"] = len(source_facts)
        coverage["complete"] = bool(
            len(coverage["units"]) == len(source_facts)
            and {row[unit] for row in source_facts} == {row.get(unit) for row in pages}
            and all(fact.get("facts_known") for fact in source_facts)
            and all(row["state"] in {"recognized", "needs_review", "empty_confirmed"} for row in coverage["units"])
        )
        if not coverage["complete"] and quality == "complete":
            quality = "unknown"
    elif legacy_pdf_quality or page_ocr_pages:
        # Recomputing rows from blocks (or merging selected page overrides)
        # cannot prove the physical denominator.  Leaving total as the number
        # of seen pages would turn an unknown source into a fake 100%.
        coverage["total"] = None
    issues: list[dict] = []
    if not settings_match:
        issues.append(_settings_issue())
    return {
        "status": "available",
        "parser_signature": actual_signature[:200],
        "artifact_sha256": artifact_sha,
        "base_artifact_sha256": base_artifact,
        "source_file_sha256": source_hash,
        "quality": quality,
        "quality_reason": quality_reason,
        "quality_pages": pages,
        "quality_summary": quality_summary,
        "quality_signature": quality_signature,
        "quality_version": str(
            (page_payload or {}).get("quality_version")
            or manifest.get("quality_version")
            or "unknown"
        ),
        "quality_rule_version": quality_policy.RULE_VERSION,
        "quality_version_current": str(
            (page_payload or {}).get("quality_version")
            or manifest.get("quality_version")
            or ""
        ) == QUALITY_VERSION,
        "quality_basis": "legacy-source-unit" if source_unit_added else ("legacy-block-recompute" if legacy_pdf_quality else ("page-artifact" if pages else "")),
        "page_ocr_pages": page_ocr_pages,
        "legacy_parser": legacy_parser,
        "derived": any(isinstance(row.get("derived_from"), dict) for row in projected),
        "blocks": projected,
        "parse_selection": "legacy_exact" if settings_match else "legacy_unpinned",
        "parse_revision": None,
        "legacy_state": "legacy_exact" if settings_match else "legacy_unpinned",
        "actual_engine": actual_engine,
        "actual_backend_mode": manifest.get("backend_mode"),
        "actual_model_version": manifest.get("model_version"),
        "actual_parser_signature": actual_signature,
        "desired_engine": desired.get("engine"),
        "desired_backend_mode": desired.get("backend_mode"),
        "desired_model_version": desired.get("model_version"),
        "desired_parser_signature": desired.get("signature"),
        "settings_match": settings_match,
        "needs_reparse": not settings_match,
        "parse_required": True,
        "selection_error": None,
        "coverage": coverage,
        "document_issues": issues,
        "recognition_block_count": 0,
        "documents_asset_count": 0,
    }


def _source_projection(subject_id: str, record: Mapping[str, Any]) -> dict:
    """Existing parse/text source as text blocks, without parsing on read.

    This is the single read-only seam shared by the material preview and the
    SUB-R3 learning index. It never creates a parse cache, invokes a parser or
    writes a directory; a missing artifact is ``unavailable``. A selected
    revision is read strictly; legacy candidates are selected by parser
    signature and a deterministic directory name, never by mtime.
    """

    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        return lesson_signal_publication.index_projection(subject_id, record)
    desired = _desired_parse()
    try:
        path = resolve_material_file(subject_id, record)
        source_hash = _sha(path)
    except (WorkbenchError, OSError):
        return _error_projection(
            source_hash=str(record.get("sha256") or ""), desired=desired,
            status="error", code=document_state.SOURCE_CHANGED,
            legacy_state="source_unavailable",
        )
    try:
        pinned = document_state.pinned_revision(subject_id, record)
    except document_state.DocumentStateError as exc:
        return _error_projection(
            source_hash=source_hash,
            desired=desired,
            status="error",
            code=exc.code,
            legacy_state="pinned_error",
        )
    except Exception:
        return _error_projection(
            source_hash=source_hash,
            desired=desired,
            status="error",
            code=document_state.ARTIFACT_INVALID,
            legacy_state="pinned_error",
        )
    if pinned is not None:
        return _pinned_projection(pinned, desired=desired)

    from deeptutor.subjects import store as _store

    cache_root = _store.current_subject_paths().get_parse_cache_root()
    # ParseService uses a 16-hex content-addressed key; keep old full-hash
    # fixture/cache directories readable as well.
    candidates = _parse_candidates(cache_root, source_hash[:16]) + _parse_candidates(
        cache_root, source_hash
    )
    seen_candidates: set[Path] = set()
    raw_valid: list[dict] = []
    for candidate in candidates:
        if candidate in seen_candidates:
            continue
        seen_candidates.add(candidate)
        projection = _legacy_candidate_projection(
            subject_id, record, path, source_hash, candidate, desired=desired
        )
        if projection is not None:
            raw_valid.append(projection)

    from deeptutor.subjects import material_text
    manual_pointer = material_text.read_state(subject_id)["materials"].get(str(record["material_id"]))
    if manual_pointer is not None and material_text._pointer_matches(manual_pointer, record):
        manual = material_text.read_revision(subject_id, str(record["material_id"]), str(manual_pointer["text_revision"]))
        if manual.get("origin") == "user_edit":
            baseline_signature = manual.get("parser_signature")
            baseline = [row for row in raw_valid if row.get("parser_signature") == baseline_signature]
            if baseline:
                return {**baseline[0], "manual_text_protected": True}
            # No replacement cache is evidence for the old manual baseline.
            if baseline_signature != "builtin-plain-text-v1":
                return _error_projection(
                    source_hash=source_hash, desired=desired, status="unavailable",
                    code="manual_baseline_unavailable", legacy_state="manual_baseline_unavailable",
                )
    exact = [row for row in raw_valid if row.get("settings_match")]
    if exact:
        return exact[0]
    unique: dict[str, dict] = {}
    for row in raw_valid:
        key = str(row.get("artifact_sha256") or "")
        unique.setdefault(key, row)
    valid = list(unique.values())
    if len(valid) == 1:
        return valid[0]
    if len(valid) > 1:
        summaries = [
            {
                "actual_engine": row.get("actual_engine"),
                "actual_parser_signature": row.get("actual_parser_signature"),
                "artifact_sha256": row.get("artifact_sha256"),
            }
            for row in sorted(valid, key=lambda item: str(item.get("artifact_sha256") or ""))
        ]
        return _error_projection(
            source_hash=source_hash,
            desired=desired,
            status="ambiguous",
            code="legacy_ambiguous",
            legacy_state="legacy_ambiguous",
            candidates=summaries,
        )

    # The LlamaIndex loader reads .txt/.md directly and intentionally doesn't
    # create a ParseService cache. Their already-textual source is a readonly
    # preview, not a reason to claim no content exists or run a parser on GET.
    if path.suffix.lower() in (".txt", ".md", ".markdown"):
        try:
            from deeptutor.subjects.learning.parse_plan import _decode_text

            markdown = _decode_text(path.read_bytes())
        except (UnicodeError, OSError, ValueError):
            markdown = ""
        projected = _blocks_from_ir(markdown, None)
        if projected:
            return {
                "status": "available",
                "parser_signature": "builtin-plain-text-v1",
                "artifact_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
                "source_file_sha256": source_hash,
                "quality": "complete",
                "quality_reason": "",
                "quality_pages": [],
                "quality_summary": _quality_summary([]),
                "quality_signature": _quality_signature([], "builtin-plain-text-v1"),
                "quality_basis": "",
                "page_ocr_pages": [],
                "legacy_parser": False,
                "derived": False,
                "blocks": projected,
                "parse_selection": "plain_text",
                "parse_revision": None,
                "legacy_state": "plain_text",
                "actual_engine": "builtin-plain-text",
                "actual_backend_mode": "builtin",
                "actual_model_version": None,
                "actual_parser_signature": "builtin-plain-text-v1",
                "desired_engine": desired.get("engine"),
                "desired_backend_mode": desired.get("backend_mode"),
                "desired_model_version": desired.get("model_version"),
                "desired_parser_signature": desired.get("signature"),
                "settings_match": True,
                "needs_reparse": False,
                "parse_required": False,
                "selection_error": None,
                "coverage": {"total": None, "units": [], "complete": False},
                "document_issues": [],
                "recognition_block_count": 0,
                "documents_asset_count": 0,
            }
    return {
        "status": "unavailable",
        "parser_signature": None,
        "artifact_sha256": source_hash,
        "source_file_sha256": source_hash,
        "blocks": [],
        "parse_selection": "unavailable",
        "parse_revision": None,
        "legacy_state": "unavailable",
        "actual_engine": None,
        "actual_backend_mode": None,
        "actual_model_version": None,
        "actual_parser_signature": None,
        "desired_engine": desired.get("engine"),
        "desired_backend_mode": desired.get("backend_mode"),
        "desired_model_version": desired.get("model_version"),
        "desired_parser_signature": desired.get("signature"),
        "settings_match": False,
        "needs_reparse": True,
        "parse_required": True,
        "selection_error": None,
        "coverage": {"total": None, "units": [], "complete": False},
        "document_issues": [],
        "recognition_block_count": 0,
        "documents_asset_count": 0,
    }

REUSE_ACTIONS = ("reuse", "viewable", "re_evaluate", "pages_repair", "reparse", "ambiguous", "source_changed", "unavailable")


def _source_key(row: Mapping[str, Any]) -> tuple[str, int] | None:
    page = row.get("page")
    slide = row.get("slide")
    if type(page) is int and page >= 1:
        return ("page", page)
    if type(slide) is int and slide >= 1:
        return ("slide", slide)
    return None


def _projection_key(row: Mapping[str, Any]) -> tuple[str, int] | None:
    page = row.get("page")
    slide = row.get("slide")
    if type(page) is int and page >= 1:
        return ("page", page)
    if type(slide) is int and slide >= 1:
        return ("slide", slide)
    return None


def recognition_reuse_decision(
    subject_id: str,
    record: Mapping[str, Any],
    projection: Mapping[str, Any] | None = None,
    *,
    operation: str = "preview",
    source_facts: Sequence[Mapping[str, Any]] | None = None,
    manual_text: bool = False,
) -> dict[str, Any]:
    """Read-only decision: view / reuse / locally re-evaluate / reparse / page repair.

    This function never parses, renders, writes cache state or calls a model.
    ``projection`` is the existing read-only material projection; source facts
    are extracted from the original file only when not supplied.
    """

    if projection is None:
        try:
            projection = source_blocks(subject_id, str(record.get("material_id") or ""))
        except Exception:
            projection = {"status": "error", "selection_error": "source_read_failed"}
    projection = dict(projection or {})
    status = str(projection.get("status") or "unavailable")
    actual_engine = projection.get("actual_engine")
    desired_engine = projection.get("desired_engine")
    actual_signature = projection.get("actual_parser_signature") or projection.get("parser_signature")
    desired_signature = projection.get("desired_parser_signature")
    quality_version = projection.get("quality_version") or "unknown"
    evaluated_version = projection.get("evaluated_quality_version") or QUALITY_VERSION
    quality_current = bool(projection.get("quality_version_current"))
    coverage = dict(projection.get("coverage") or {})
    pages = [dict(row) for row in projection.get("quality_pages") or [] if isinstance(row, Mapping)]
    blocks = [dict(row) for row in projection.get("blocks") or [] if isinstance(row, Mapping)]
    projected_keys = {
        key for row in blocks if (key := _projection_key(row)) is not None
    }

    if source_facts is None:
        try:
            path = resolve_material_file(subject_id, record)
            source_facts = _source_unit_facts(path, _sha(path))
        except Exception:
            source_facts = []
    source_facts = [dict(row) for row in source_facts or [] if isinstance(row, Mapping)]
    # Non-empty/visible source units without either a text block or a quality
    # row are a coverage gap; a page table saying complete cannot fill it.
    missing_pages = sorted(
        int(key[1])
        for row in source_facts
        if (key := _source_key(row)) is not None
        and key not in projected_keys
        and bool(row.get("has_visible_content"))
        and row.get("content_kind") != "decorative"
    )
    problem_pages = sorted(
        int(row.get("page") or row.get("slide") or 0)
        for row in pages
        if str(row.get("status") or "") in {"needs_review", "unreadable", "unknown", "warning"}
    )
    problem_pages = [page for page in problem_pages if page > 0]

    common = {
        "operation": operation,
        "source_sha256": projection.get("source_file_sha256") or record.get("sha256"),
        "material_id": record.get("material_id"),
        "material_revision": record.get("revision"),
        "actual_engine": actual_engine,
        "desired_engine": desired_engine,
        "actual_parser_signature": actual_signature,
        "desired_parser_signature": desired_signature,
        "actual_quality_version": quality_version,
        "evaluated_quality_version": evaluated_version,
        "quality_version_current": quality_current,
        "can_view": status == "available",
        "can_reuse": False,
        "requires_actions": False,
        "requires_reparse": False,
        "requires_local_reevaluation": False,
        "requires_page_repair": False,
        "problem_pages": problem_pages,
        "missing_pages": missing_pages,
        "coverage_total": coverage.get("total") if coverage.get("total") is not None else len(source_facts) or None,
        "coverage_complete": bool(coverage.get("complete")),
        "source_unit_count": len(source_facts) or None,
    }

    def result(action: str, reason: str, **extra: Any) -> dict[str, Any]:
        data = {
            **common,
            "action": action,
            "reason_code": reason,
            **extra,
        }
        data["can_reuse"] = action in {"reuse", "re_evaluate", "pages_repair"} and bool(data.get("can_reuse", action in {"reuse", "re_evaluate", "pages_repair"}))
        data["requires_actions"] = action in {"reparse", "pages_repair"}
        data["requires_reparse"] = action == "reparse"
        data["requires_local_reevaluation"] = action == "re_evaluate"
        data["requires_page_repair"] = action == "pages_repair"
        return data

    if status in {"error", "ambiguous"} or projection.get("selection_error"):
        code = str(projection.get("selection_error") or ("ambiguous_cache" if status == "ambiguous" else "source_error"))
        return result("ambiguous" if status == "ambiguous" else "reparse", code)
    if status != "available" or not projection.get("blocks"):
        return result("reparse", "no_readable_artifact")
    if manual_text or projection.get("manual_text_protected") or projection.get("parse_selection") == "manual":
        return result("reuse", "manual_text_protected", can_reuse=True)
    if projection.get("parse_selection") == "pinned" or projection.get("legacy_state") == "pinned":
        return result("reuse", "adopted_pinned", can_reuse=True)
    if not projection.get("settings_match"):
        return result(
            "reparse", "parser_or_mode_mismatch",
            actual_engine=actual_engine, desired_engine=desired_engine,
        )
    if missing_pages:
        known_visual_gaps = {
            row.get("page") or row.get("slide")
            for row in source_facts
            if row.get("facts_known") and not row.get("has_text") and row.get("has_visual")
        }
        if not set(missing_pages).issubset(known_visual_gaps.intersection(problem_pages)):
            return result("reparse", "physical_page_content_missing", can_reuse=False)
    if coverage.get("total") is None or any(row.get("facts_known") is False for row in source_facts):
        return result("reparse", "coverage_unknown", can_reuse=False)
    if source_facts and coverage.get("total") != len(source_facts):
        return result("reparse", "physical_total_mismatch")
    if not coverage.get("complete") and not problem_pages:
        return result("reparse", "coverage_incomplete", can_reuse=False)
    if not quality_current:
        # A local, read-only re-evaluation is possible; a malformed/legacy
        # artifact with no quality rows still needs a full parse.
        if pages or projection.get("quality_basis"):
            if problem_pages:
                return result("pages_repair", "quality_version_changed_with_problems", can_reuse=True)
            return result("re_evaluate", "quality_version_changed", can_reuse=True)
        return result("reparse", "quality_evidence_missing")
    if problem_pages:
        return result("pages_repair", "problem_pages", can_reuse=True)
    if not coverage.get("complete"):
        return result("reparse", "coverage_incomplete", can_reuse=False)
    if not projection.get("blocks"):
        return result("re_evaluate", "no_text_blocks", can_reuse=False)
    return result("reuse", "healthy_current_artifact", can_reuse=True)


def document_status(subject_id: str, material_id: str) -> dict:
    """Read-only parse-selection status for the future document-status API.

    Actual and desired parser identities are separate: a setting change only
    flips ``settings_match``/``needs_reparse`` and never switches the selected
    text, clears a manual revision or starts a parse.
    """

    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    projection = _source_projection(subject_id, record)
    from deeptutor.subjects import material_text

    has_manual = False
    manual_revision = None
    try:
        state = material_text.read_state(subject_id)
        pointer = state["materials"].get(material_id)
        if pointer is not None and document_state.pointer_matches(pointer, record):
            revision = material_text.read_revision(
                subject_id, material_id, str(pointer["text_revision"])
            )
            if revision.get("origin") == "user_edit":
                has_manual = True
                manual_revision = str(revision.get("text_revision") or "")
    except Exception:
        has_manual = False
        manual_revision = None
    reuse = recognition_reuse_decision(
        subject_id, record, projection, operation="preview", manual_text=has_manual
    )
    suffix = Path(str(record.get("filename") or "")).suffix.lower()
    if suffix == ".pptx":
        format_support = {
            "kind": "pptx", "direct_page_ocr": False,
            "next_action": "upload_corresponding_pdf",
            "reason": "pptx_original_page_renderer_unavailable",
        }
    elif suffix == ".ppt":
        format_support = {
            "kind": "legacy_ppt", "direct_page_ocr": False,
            "next_action": "convert_to_pdf",
            "reason": "legacy_ppt_direct_ocr_unavailable",
        }
    elif suffix == ".pdf":
        format_support = {"kind": "pdf", "direct_page_ocr": True, "next_action": "", "reason": ""}
    elif suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}:
        format_support = {"kind": "image", "direct_page_ocr": True, "next_action": "", "reason": ""}
    else:
        format_support = {"kind": suffix.lstrip(".") or "unknown", "direct_page_ocr": False, "next_action": "", "reason": ""}
    return {
        "material_id": material_id,
        "material_revision": str(record.get("revision") or ""),
        "status": projection.get("status"),
        "current_parse_revision": projection.get("parse_revision"),
        "actual_engine": projection.get("actual_engine"),
        "actual_backend_mode": projection.get("actual_backend_mode"),
        "actual_model_version": projection.get("actual_model_version"),
        "desired_engine": projection.get("desired_engine"),
        "desired_backend_mode": projection.get("desired_backend_mode"),
        "desired_model_version": projection.get("desired_model_version"),
        "settings_match": bool(projection.get("settings_match")),
        "needs_reparse": bool(projection.get("needs_reparse")),
        "legacy_state": projection.get("legacy_state"),
        "selection_error": projection.get("selection_error"),
        "has_manual_text": has_manual,
        "manual_text_revision": manual_revision,
        "quality": {
            "state": projection.get("quality"),
            "reason": projection.get("quality_reason"),
        },
        "coverage": dict(projection.get("coverage") or {}),
        "issues": [dict(row) for row in projection.get("document_issues") or []],
        # No document candidate/adopt route is added until DOC-R2.
        "allowed_actions": [],
        "document_recognition": _document_recognition(projection),
        "reuse": reuse,
        "format_support": format_support,
    }


def recognition_document(subject_id: str, material_id: str) -> dict:
    """Return the complete adopted rich-block artifact, read-only.

    This is separate from :func:`source_blocks`; the latter remains the legacy
    text projection so source anchors and effective-text edits never receive
    image/chart placeholders.
    """

    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    try:
        document = document_state.pinned_revision(subject_id, record)
    except document_state.DocumentStateError as exc:
        return {
            "status": "error",
            "selection_error": exc.code,
            "document": None,
        }
    if document is None:
        return {
            "status": "unavailable",
            "selection_error": None,
            "document": None,
        }
    return {
        "status": "available",
        "selection_error": None,
        "document": document,
    }


def source_blocks(subject_id: str, material_id: str) -> dict:
    """All existing source blocks for a material (read-only, bounded by source).

    This deliberately resolves the catalog record directly instead of calling
    :func:`get_material`: the latter projects the current index state, which in
    turn needs the effective text digest, and routing that back through this
    function would recurse.  Parsed text is independent of presentation/index
    state anyway.
    """
    record, _revision, _legacy = material_catalog.find_material(subject_id, material_id)
    out = _source_projection(subject_id, record)
    return {
        **out,
        "material_id": material_id,
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "source_file_sha256": str(out.get("source_file_sha256") or record.get("sha256") or ""),
        "document_recognition": _document_recognition(out),
    }


def parsed_material(subject_id: str, material_id: str, *, limit: int, cursor: str | None) -> dict:
    _detail, record, _revision = get_material(subject_id, material_id)
    projection = _source_projection(subject_id, record)
    projected = list(projection["blocks"])
    from deeptutor.subjects.workbench_contracts import decode_cursor, encode_cursor

    scope = f"parsed:{material_id}"
    offset = decode_cursor(cursor, scope)
    page = projected[offset : offset + limit]
    next_cursor = (
        encode_cursor(scope, offset + len(page)) if offset + len(page) < len(projected) else None
    )
    return {
        "status": projection["status"],
        "parser_signature": projection["parser_signature"],
        "artifact_sha256": projection["artifact_sha256"],
        "quality": projection.get("quality", "complete"),
        "quality_reason": projection.get("quality_reason", ""),
        "quality_pages": projection.get("quality_pages") or [],
        "quality_summary": projection.get("quality_summary") or _quality_summary([]),
        "quality_signature": projection.get("quality_signature", ""),
        "quality_basis": projection.get("quality_basis", ""),
        "legacy_parser": bool(projection.get("legacy_parser")),
        "derived": bool(projection.get("derived")),
        "parse_selection": projection.get("parse_selection"),
        "parse_revision": projection.get("parse_revision"),
        "coverage": dict(projection.get("coverage") or {}),
        "document_recognition": _document_recognition(projection),
        "blocks": page,
        "next_cursor": next_cursor,
        "total_blocks": len(projected),
    }


def _load_docstore_nodes(storage: Path) -> list[dict]:
    path = storage / "docstore.json"
    if not _regular(path):
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    data = payload.get("docstore/data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return []
    out: list[dict] = []
    for node_id, entry in data.items():
        value = entry.get("__data__") if isinstance(entry, dict) else None
        if not isinstance(value, dict):
            continue
        text = value.get("text")
        metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
        if not isinstance(text, str) or not text.strip():
            continue
        out.append(
            {
                "chunk_id": str(node_id)[:200],
                "text": text[:4000],
                "file_name": str(metadata.get("file_name") or metadata.get("filename") or "")[:255] or None,
                "page": metadata.get("page_label", metadata.get("page")),
                "index": metadata.get("chunk_id", metadata.get("chunk_index")),
                "metadata": dict(metadata),
            }
        )
    out.sort(key=lambda item: item["chunk_id"])
    return out


def _current_storage(kb_dir: Path) -> Path | None:
    if not kb_dir.is_dir():
        return None
    from deeptutor.services.rag.embedding_signature import signature_from_embedding_config
    from deeptutor.services.rag.index_versioning import find_matching_version
    signature = signature_from_embedding_config()
    if signature is not None:
        version = find_matching_version(kb_dir, signature)
        if not version:
            return None
        value = version.get("storage_path")
        return json_store.confined(kb_dir, Path(value)) if value else None
    versions = []
    for child in kb_dir.iterdir():
        if child.is_dir() and not child.is_symlink() and child.name.startswith("version-"):
            if (child / "docstore.json").is_file():
                try:
                    number = int(child.name.split("-", 1)[1])
                except ValueError:
                    number = 0
                versions.append((number, child))
        if child.is_dir() and not child.is_symlink() and child.name == "llamaindex_storage":
            versions.append((0, child))
    # Without an active embedding identity a single published legacy version
    # is unambiguous. Several versions must never be guessed by directory age.
    return versions[0][1] if len(versions) == 1 else None


def retrieval_chunks(subject_id: str, material_id: str, *, limit: int, cursor: str | None) -> dict:
    _detail, record, _revision = get_material(subject_id, material_id)
    if record.get("deleted"):
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    kb_name = record.get("kb_name")
    if not isinstance(kb_name, str) or not kb_name:
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    paths = _kb_paths(subject_id, kb_name)
    if paths is None:
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    kb_dir, raw_dir = paths
    try:
        status = (uploads.read_kb_status(paths[0].parent, kb_name) or {}).get("status")
        state = material_manifest.load_index_state(kb_dir, subject_id=subject_id, kb_name=kb_name)
        current = material_manifest.fingerprint(material_manifest.source_files(raw_dir))
    except Exception:
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    from deeptutor.subjects import index_publications
    published = index_publications.current_entry(subject_id, record, 'retrieval')
    if (status != "ready" or state is None or state.get("status") != "ready" or state.get("fingerprint") != current) and not published:
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    from deeptutor.subjects import material_text

    if state.get("text_set_digest") and not published:
        if state.get("text_set_digest") != material_text.text_set_digest_for_kb(
            subject_id, kb_name
        ):
            return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    elif not published and material_text.kb_has_user_edits(subject_id, kb_name):
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    storage = _current_storage(kb_dir)
    if storage is None:
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    if state.get("storage_version") and state["storage_version"] != storage.relative_to(kb_dir).as_posix():
        return {"status": "unavailable", "items": [], "next_cursor": None, "total": 0}
    nodes = _load_docstore_nodes(storage)
    filename = str(record.get("filename") or "")
    rows = material_catalog.effective_materials(subject_id, include_deleted=False)[0]
    single_material = len([row for row in rows if row.get("kb_name") == kb_name]) == 1
    own = [
        node
        for node in nodes
        if node.get("file_name") == filename
        or (not node.get("file_name") and single_material)
    ]
    from deeptutor.subjects.workbench_contracts import decode_cursor, encode_cursor

    offset = decode_cursor(cursor, f"chunks:{material_id}")
    page = own[offset : offset + limit]
    next_cursor = encode_cursor(f"chunks:{material_id}", offset + len(page)) if offset + len(page) < len(own) else None
    try:
        projection = material_text.resolve_material_text(subject_id, material_id, record=record)
        source_blocks_effective = list(projection.get("blocks") or [])
        current_text_revision = str(projection.get("text_revision") or "")
        current_signature = str(projection.get("effective_text_signature") or "")
    except Exception:
        source_blocks_effective = []
        current_text_revision = "unavailable"
        current_signature = "unavailable"
    items = []
    for node in page:
        snippet = str(node.get("text") or "")[:120]
        block = next(
            (row for row in source_blocks_effective if snippet and snippet in str(row.get("text") or "")),
            None,
        )
        metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        items.append(
            {
                "chunk_id": node["chunk_id"],
                "text": node["text"],
                "file_name": node["file_name"],
                "page": node["page"] if isinstance(node["page"], int) else None,
                "position": node["index"] if isinstance(node["index"], int) else None,
                "material_id": str(record.get("material_id") or ""),
                "material_revision": str(record.get("revision") or ""),
                "artifact_sha256": str(record.get("sha256") or ""),
                "text_revision": str(
                    metadata.get("text_revision") or current_text_revision
                ),
                "effective_text_signature": str(
                    metadata.get("effective_text_signature") or current_signature
                ),
                "block_id": str(block.get("id") or "") if block is not None else None,
                "parser_position": block.get("parser_position") if block is not None else None,
                "mapping": str(block.get("mapping") or "exact") if block is not None else None,
            }
        )
    return {
        "status": "available",
        "items": items,
        "next_cursor": next_cursor,
        "total": len(own),
        "text_revision": current_text_revision,
        "effective_text_signature": current_signature,
        "text_set_digest": state.get("text_set_digest"),
    }


def jobs_summary(subject_id: str) -> dict:
    from deeptutor.subjects import workbench_jobs

    records = workbench_jobs.list_job_records(subject_id)
    return {
        "active": sum(1 for row in records if row.get("status") in ("queued", "running")),
        "failed": sum(1 for row in records if row.get("status") == "failed"),
        "interrupted": sum(1 for row in records if row.get("status") == "interrupted"),
    }


__all__ = [
    "available_views",
    "get_material",
    "jobs_summary",
    "list_materials",
    "parsed_material",
    "project_material",
    "document_status",
    "recognition_reuse_decision",
    "recognition_document",
    "resolve_material_file",
    "retrieval_chunks",
    "source_blocks",
]
