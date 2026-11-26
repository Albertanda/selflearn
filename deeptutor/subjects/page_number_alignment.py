"""A positional pairing command for original PDF pages and PPTX presentation order."""

from __future__ import annotations

import hashlib
import pymupdf

from deeptutor.subjects import document_alignment as alignment, document_pair_contracts as contracts
from deeptutor.subjects import (
    document_pair_sources,
    document_pairs,
    material_catalog,
    material_reader,
)
from deeptutor.subjects.workbench_contracts import new_id, new_revision, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

VERSION = "explicit-page-order-v1"


def inventory(sid, doc):
    units = {}
    for variant in doc["variants"]:
        rec = material_catalog.find_material(sid, variant["material_id"])[0]
        source = material_reader.resolve_material_file(sid, rec)
        if (
            rec.get("deleted")
            or rec["revision"] != variant["material_revision"]
            or rec["sha256"] != variant["source_sha256"]
        ):
            raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != rec["sha256"]:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        if variant["format"] == "pdf":
            with pymupdf.open(source) as pdf:
                records = [(f"page:{n}", None) for n in range(1, pdf.page_count + 1)]
            kind = "page"
        else:
            slides = document_pair_sources.pptx_slide_structure(source)
            if any(not s["relationship_id"] or s["hidden"] is None for s in slides) or len(
                {s["slide_id"] for s in slides}
            ) != len(slides):
                raise WorkbenchError(
                    WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID,
                    detail="无法核实幻灯片的放映顺序，请检查原件。",
                )
            records = [(f"slide:{s['slide_id']}", s["hidden"]) for s in slides]
            kind = "slide"
        if not records or len(records) > contracts.MAX_UNITS:
            raise WorkbenchError(
                WorkbenchCode.DOCUMENT_ALIGNMENT_INVALID, detail="无法验证来源的物理页数。"
            )
        units[kind] = [
            alignment._public_source(
                {
                    **variant,
                    "unit_kind": kind,
                    "unit_id": variant["variant_id"] + "|" + suffix,
                    "physical_number": i,
                    "parser_position": i,
                    "hidden": hidden,
                }
            )
            for i, (suffix, hidden) in enumerate(records, 1)
        ]
    return units, contracts.digest(VERSION, units)


def _propose(sid, doc, replace):
    axes, digest = inventory(sid, doc)
    old = (doc.get("alignment") or {}).get("units", [])
    available = {s["unit_id"] for axis in axes.values() for s in axis}
    locked = [r for r in old if not replace and r.get("status") == "confirmed"]
    if any(s["unit_id"] not in available for row in locked for s in row["sources"]):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    used = {s["unit_id"] for row in locked for s in row["sources"]}
    rows = list(locked)
    for i in range(max(map(len, axes.values()))):
        src = [
            axis[i] for axis in axes.values() if i < len(axis) and axis[i]["unit_id"] not in used
        ]
        if src:
            rows.append(
                alignment._logical(
                    src,
                    relation="one_to_one" if len(src) == 2 else "unmatched",
                    status="confirmed" if len(src) == 2 else "proposed",
                    evidence=[],
                    reasons=["explicit_page_order" if len(src) == 2 else "unmatched_page_order"],
                )
            )
    rows.sort(
        key=lambda r: min((s["physical_number"], s["unit_kind"] == "slide") for s in r["sources"])
    )
    rows = [{**r, "unit_order": i} for i, r in enumerate(rows)]

    def mapping(row):
        return (
            row["relation"],
            tuple(sorted((s["unit_id"], str(s.get("bbox"))) for s in row["sources"])),
        )

    new = {mapping(r) for r in rows}
    impacted = {r["logical_unit_id"] for r in old if mapping(r) not in new}
    from deeptutor.subjects import document_fusion

    fused = (
        document_fusion.read_state(sid)["documents"].get(doc["document_id"], {}) if impacted else {}
    )
    selections = sum(
        bool(seg.get("selection"))
        for u in fused.get("units", [])
        if u["logical_unit_id"] in impacted
        for seg in u["segments"]
    )
    info = {
        "pdf_pages": len(axes["page"]),
        "slides": len(axes["slide"]),
        "locked": len(locked),
        "hidden": [s["physical_number"] for s in axes["slide"] if s["hidden"]],
        "one_to_one": sum(r["relation"] == "one_to_one" for r in rows),
        "unmatched": sum(r["relation"] == "unmatched" for r in rows),
        "affected_selections": selections,
        "changed_old_groups": len(impacted),
        "different_revision": any(
            v.get("relationship") == "different_revision" for v in doc["variants"]
        ),
    }
    info["preview_id"] = contracts.digest(
        "page-order-preview", [doc["revision"], digest, replace, rows, info]
    )
    return rows, digest, info


def command(sid, doc_id, body):
    allowed = {
        "request_id",
        "expected_revision",
        "expected_document_revision",
        "replace_confirmed",
        "preview_id",
    }
    if (
        not body.get("expected_document_revision")
        or set(body) - allowed
        or not isinstance(body.get("replace_confirmed", False), bool)
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    req = require_uuid4(body.get("request_id")) if "preview_id" in body else None
    request_digest = contracts.digest("save-page-order", [doc_id, body])

    def run():
        collection = document_pairs.read_state(sid)
        if req:
            prior = document_pairs._lookup(collection, req, request_digest)
            if prior:
                return prior
        if collection["revision"] != body.get("expected_revision"):
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        doc = document_pairs._require_document(
            collection, doc_id, body.get("expected_document_revision")
        )
        rows, stamp, info = _propose(sid, doc, body.get("replace_confirmed", False))
        if not req:
            return info
        if not body.get("preview_id") or body["preview_id"] != info["preview_id"]:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        now = utc_now()
        current = doc.get("alignment") or {}
        saved = {
            "algorithm_version": VERSION,
            "alignment_id": current.get("alignment_id") or new_id("aln_"),
            "document_id": doc_id,
            "revision": new_revision("alnrev_", [stamp, rows]),
            "source_set_digest": stamp,
            "units": contracts.normalize_units(rows),
            "summary": document_pairs._unit_summary(rows),
            "generated_at": now,
            "confirmed_at": now,
        }
        doc.update(alignment=saved, alignment_revision=saved["revision"])
        document_pairs._touch(doc, payload=info)
        document_pairs._replace_document(collection, doc)
        result = {
            **info,
            "saved": True,
            "document_revision": doc["revision"],
            "alignment_revision": saved["revision"],
        }
        document_pairs._write(sid, collection, request_id=req, digest=request_digest, result=result)
        return result

    if req:
        with document_pairs._transaction(sid):
            return run()
    return run()
