"""Source-bound page drafts. The material_text revision pointer is the only publication pointer."""

from __future__ import annotations

import hashlib
from pathlib import Path


from deeptutor.subjects import json_store, material_reader, material_text, store
from deeptutor.subjects.workbench_contracts import MATERIAL_ID_RE, require_uuid4
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def eligible(record):
    suffix = Path(record.get("filename", "")).suffix.lower()
    return not record.get("deleted") and (
        suffix in {".ppt", ".pptx"} or (suffix == ".pdf" and record.get("kind") == "ppt")
    )


def _digest(value):
    return hashlib.sha256(material_text._canonical(value).encode()).hexdigest()


def _root(sid, mid):
    if not MATERIAL_ID_RE.fullmatch(mid):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    root = store.subject_dir(sid)
    return json_store.confined(root, root / "courseware_drafts" / mid)


def _record(sid, mid):
    return material_reader.get_material(sid, mid)[1]


def _state(sid, mid):
    return json_store.read_object(_root(sid, mid) / "draft.json", default={})


def _save(sid, mid, state):
    root = _root(sid, mid)
    json_store.make_directory(root)
    json_store.atomic_write_object(root / "draft.json", state)


def _match(record, state):
    return (
        state.get("source_revision") == record["revision"]
        and state.get("source_sha256") == record["sha256"]
    )


def begin(subject_id, record, *, total_pages=0, strategy="all_pages", legacy=False):
    if not eligible(record):
        raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED)
    mid = record["material_id"]
    if strategy not in {"all_pages", "problem_pages"} or total_pages < 0:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    with json_store.json_transaction(store.subject_dir(subject_id)):
        old = _state(subject_id, mid)
        if not _match(
            _record(subject_id, mid),
            {"source_sha256": record["sha256"], "source_revision": record["revision"]},
        ):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        if _match(record, old):
            if total_pages and old.pop("preparation_error", None):
                _save(subject_id, mid, old)
            if total_pages and total_pages != old["total_pages"]:
                if old["total_pages"]:
                    raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
                old["total_pages"] = total_pages
                _save(subject_id, mid, old)
            return
        if old:
            json_store.atomic_write_object(
                _root(subject_id, mid) / ("prior-" + _digest(old) + ".json"), old
            )
        _save(
            subject_id,
            mid,
            {
                "version": 1,
                "source_sha256": record["sha256"],
                "source_revision": record["revision"],
                "strategy": strategy,
                "legacy": bool(legacy),
                "total_pages": total_pages,
                "pages": {},
                "edits": {},
            },
        )


def record_problem(sid, record, exc, *, legacy=False):
    begin(sid, record, legacy=legacy)
    with json_store.json_transaction(store.subject_dir(sid)):
        state = _state(sid, record["material_id"])
        state["preparation_error"] = str(
            getattr(exc, "reason", None) or getattr(exc, "code", None) or exc
        )[:240]
        _save(sid, record["material_id"], state)


def _add_reading(row, *, text, method, evidence, source_sha256, page):
    cid = _digest([method, text, evidence.get("image_sha256"), evidence.get("model_fingerprint"), source_sha256, page])
    row.setdefault("versions", {}).setdefault(cid, {"text": text, "method": method, "evidence": evidence})
    return cid


def _transport_candidates(src):
    from deeptutor.subjects.courseware_receipts import decode_page

    hidden = set(src.get("receipt_archive", {}))
    for cid, item in src.get("versions", {}).items():
        ev = item.get("evidence") or {}
        if item.get("method") != "page_ocr" or ev.get("receipt_kind"):
            continue
        if decode_page(item.get("text", ""), structured=bool(ev.get("active_figure_ids"))).kind != "plain":
            hidden.add(cid)
    return hidden


def record_page(
    subject_id,
    material_id,
    *,
    source_revision,
    source_sha256,
    physical_page,
    slide_id=None,
    text="",
    status,
    reason=None,
    evidence=None,
):
    if type(physical_page) is not int or physical_page < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
    with json_store.json_transaction(store.subject_dir(subject_id)):
        state = _state(subject_id, material_id)
        if (
            state.get("source_revision") != source_revision
            or state.get("source_sha256") != source_sha256
        ):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        if state["total_pages"] and physical_page > state["total_pages"]:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        row = state["pages"].setdefault(str(physical_page), {"versions": {}})
        evidence = dict(evidence or {})
        layout = state.get("layout_reference")
        if layout and evidence.get("pdf_sha256") != layout["pdf_sha256"]:
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        if text:
            row["latest"] = _add_reading(
                row, text=text, method="native" if status == "native" else "page_ocr",
                evidence=evidence, source_sha256=source_sha256, page=physical_page,
            )
        elif reason in {"missing_page_transcript", "invalid_page_receipt"} and row.get("latest") in _transport_candidates(row):
            row.pop("latest", None)
        row.update(status=status, reason=reason, slide_id=slide_id, evidence=evidence)
        _save(subject_id, material_id, state)


def index_override(sid, record, effective):
    """None delegates to legacy indexing; [] forbids parser fallback."""
    state = _state(sid, record["material_id"])
    if not state:
        return None
    root = _root(sid, record["material_id"])
    rev = effective.get("text_revision") or ""
    if (
        material_text.TEXT_REVISION_RE.fullmatch(rev)
        and (root / (rev + ".json")).is_file()
        and _match(record, state)
    ):
        return list(effective.get("blocks") or [])
    # Earlier formal versions, including later explicit material-text edits, retain their authority.
    if _match(record, state) and (state["legacy"] or _prior_confirmation(sid, record, rev)):
        return None
    return []


def _prior_confirmation(sid, record, rev):
    if not material_text.TEXT_REVISION_RE.fullmatch(rev):
        return False
    seen = set()
    while rev and rev not in seen:
        seen.add(rev)
        if (_root(sid, record["material_id"]) / (rev + ".json")).is_file():
            return True
        try:
            row = material_text.read_revision(sid, record["material_id"], rev)
        except WorkbenchError:
            return False
        rev = row.get("base_text_revision")
    return False


def _manual_pages(sid, record, pointer):
    result = {}
    if pointer and material_text._pointer_matches(pointer, record):
        rev = material_text.read_revision(sid, record["material_id"], pointer["text_revision"])
        if rev["origin"] == "user_edit":
            for b in rev["blocks"]:
                n = b.get("slide") or b.get("page") or 0
                result.setdefault(n, []).append(b["text"])
    return {n: "\n\n".join(v) for n, v in result.items()}


def _put(options, method, text, evidence=None):
    if not text or not text.strip():
        return None
    item = {"text": text, "method": method, "evidence": evidence or {}}
    cid = _digest(item)
    options[cid] = item
    return cid


def _pair_sources(document):
    return sorted(
        [v["variant_id"], v["material_id"], v["material_revision"], v["source_sha256"]]
        for v in document.get("variants", [])
    )


def _pair_basis(sid, mid):
    from deeptutor.subjects import document_pairs, document_fusion, document_fusion_publication

    for doc in document_pairs.read_state(sid)["documents"]:
        if doc.get("dissolved_at"):
            continue
        variant = next((v for v in doc["variants"] if v["material_id"] == mid), None)
        if not variant:
            continue
        fusion = document_fusion.read_state(sid).get("documents", {}).get(doc["document_id"], {})
        stamp = {
            "document_id": doc["document_id"],
            "revision": doc["revision"],
            "primary": variant["variant_id"] == doc["primary_variant_id"],
            "previous_publication": fusion.get("active_publication_id"),
            "source_versions": _pair_sources(doc),
        }
        pub = document_fusion_publication.active_publication(sid, doc["document_id"])
        previous = {}
        if pub:
            body = (
                store.subject_dir(sid)
                / "document_fusion_versions"
                / pub["publication_id"]
                / "body.md"
            ).read_text(encoding="utf-8")
            # A PDF page may legitimately have adopted the PPTX reading. Use
            # the confirmed one-to-one mapping to locate it on the other source.
            units = {u["logical_unit_id"]: u for u in (doc.get("alignment") or {}).get("units", [])}
            for block in pub["sidecar"].get("segments", []):
                span = block["output_span"]
                numbers = {
                    r["physical_number"]
                    for r in block.get("source_regions", [])
                    if r.get("material_id") == mid
                }
                unit = units.get(block.get("logical_unit_id"), {})
                if (
                    not numbers
                    and unit.get("relation") == "one_to_one"
                    and unit.get("status") == "confirmed"
                ):
                    numbers = {
                        r["physical_number"]
                        for r in unit.get("sources", [])
                        if r.get("material_id") == mid
                    }
                n = next(iter(numbers)) if len(numbers) == 1 else 0
                value = body[span["start"] : span["end"]]
                if value:
                    previous.setdefault(n, []).append(value)
        return stamp, {n: "\n\n".join(values) for n, values in previous.items()}
    return None, {}


def supersedes_fusion(sid, document, publication_id):
    """An explicit whole-document confirmation can replace a previous logical publication."""
    primary = next(
        (v for v in document["variants"] if v["variant_id"] == document["primary_variant_id"]), None
    )
    if not primary:
        return False
    mid = primary["material_id"]
    ptr = material_text.read_state(sid)["materials"].get(mid)
    if not ptr:
        return False
    rev = ptr["text_revision"]
    seen = set()
    while material_text.TEXT_REVISION_RE.fullmatch(rev or "") and rev not in seen:
        seen.add(rev)
        saved = json_store.read_object(_root(sid, mid) / (rev + ".json"), default={})
        if saved:
            stamp = saved.get("pair_stamp") or {}
            same_sources = (
                stamp["source_versions"] == _pair_sources(document)
                if "source_versions" in stamp
                else stamp.get("revision") == document["revision"]
            )
            return bool(
                stamp.get("document_id") == document["document_id"]
                and same_sources
                and stamp.get("primary")
                and stamp.get("previous_publication") == publication_id
                and saved.get("source_sha256") == primary["source_sha256"]
            )
        try:
            edited = material_text.read_revision(sid, mid, rev)
        except WorkbenchError:
            return False
        rev = edited.get("base_text_revision")
    return False


def current_figures(sid, mid, state):
    from deeptutor.subjects import courseware_figures

    result = []
    for fig in courseware_figures.read_results(sid, mid, state["source_sha256"]):
        row = state["pages"].get(str(fig["page"]), {})
        ids = row.get("evidence", {}).get("active_figure_ids")
        if ids is None or fig["figure_id"] in ids:
            result.append(fig)
    return result


def _native_formula_checks(rows, text, reading_regions=()):
    from deeptutor.subjects.courseware_comparison import formula_checks
    return formula_checks(rows, text, reading_regions)


def _layout_candidate(options, record, number, src, pieces):
    from deeptutor.subjects import courseware_layout

    return _put(options, "layout_recovery", courseware_layout.body(pieces), {
        "source_sha256": record["sha256"], "physical_page": number, "slide_id": src.get("slide_id"),
        "regions_sha256": _digest(pieces),
    })


def _snapshot(sid, record, state):
    from deeptutor.subjects import courseware_comparison, courseware_figures, courseware_semantics as semantics

    mid = record["material_id"]
    if not _match(record, state):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    from deeptutor.subjects import document_fusion_readings

    historical = document_fusion_readings._readings(
        sid,
        {
            "variants": [
                {
                    "material_id": mid,
                    "source_sha256": record["sha256"],
                    "format": Path(record["filename"]).suffix.lower().lstrip("."),
                }
            ]
        },
    )
    native = material_reader.original_parser_pages(sid, record)
    reference_pages = semantics.reference_glyphs(sid, record, state)
    previews = None
    if record["filename"].lower().endswith(".pptx"):
        try:
            previews = semantics.OriginalPreviews(material_reader.resolve_material_file(sid, record), record["sha256"])
        except (WorkbenchError, OSError):
            pass
    formula_rows = {}
    catalog = None
    complete_formula_pages = set()
    if Path(record["filename"]).suffix.lower() == ".pptx":
        from deeptutor.services.parsing import pptx_formula_objects as native_formulas

        catalog = native_formulas.objects_for_material(sid, record)
        if catalog:
            formula_rows = native_formulas.objects_by_slide(catalog)
            complete_formula_pages = {
                item["slide"] for item in catalog.get("slides", []) if item.get("inventory_complete") is True
            }
    from deeptutor.subjects import courseware_layout

    layouts = courseware_layout.source_layouts(
        sid, record, state["pages"], formula_rows, complete_formula_pages
    )
    # Earlier releases stored a selected layout candidate only by its content ID.
    # Rebuild that exact option from its archived catalog for explicitly selected pages.
    legacy_layouts = {}
    if catalog and catalog.get("previous_catalog_sha256"):
        selected_pages = {
            number: state["pages"][number]
            for number, edit in state["edits"].items()
            if number in state["pages"] and edit.get("candidate_id") and not edit.get("text")
        }
        if selected_pages:
            old_catalog = native_formulas.objects_for_material(
                sid, record, catalog_sha256=catalog["previous_catalog_sha256"]
            )
            if old_catalog:
                legacy_layouts = courseware_layout.source_layouts(
                    sid, record, selected_pages, native_formulas.objects_by_slide(old_catalog),
                    {item["slide"] for item in old_catalog["slides"] if item.get("inventory_complete")},
                )
    figures = current_figures(sid, mid, state)
    from deeptutor.subjects import courseware_figure_semantics
    native_graphics = {}
    if record["filename"].lower().endswith(".pptx") and any(f.get("relations") for f in figures):
        native_graphics = courseware_figure_semantics.for_material(sid, record, figures)
    text_only_pages = courseware_figures.text_only_evidence(sid, record, figures, state["pages"])
    by_page = {}
    for figure in figures:
        by_page.setdefault(figure["page"], []).append(dict(figure, relation_evidence=
            courseware_figure_semantics.assess_relations(figure, native_graphics)))
    pointer = material_text.read_state(sid)["materials"].get(mid)
    prior_rev = (pointer or {}).get("text_revision")
    published = (
        json_store.read_object(_root(sid, mid) / (prior_rev + ".json"), default={})
        if prior_rev
        else {}
    )
    manual = _manual_pages(sid, record, pointer) if not published else {}
    prior_pages = {p["page"]: p for p in published.get("pages", [])}
    from deeptutor.subjects import document_candidate_quality, document_content_inventory

    unit_inventory = document_content_inventory.material_inventory(sid, mid, record, {"blocks": []})
    units = {
        unit["source_ref"]["physical_number"]: unit for unit in unit_inventory.get("units", [])
    }
    pair_stamp, previous_fused = _pair_basis(sid, mid)
    unlocated = manual.get(0) or published.get("unlocated_manual") or previous_fused.get(0)
    pages = []
    for n in range(1, state["total_pages"] + 1):
        src = state["pages"].get(str(n), {})
        ev = src.get("evidence", {})
        hidden = _transport_candidates(src)
        opts = {cid: item for cid, item in src.get("versions", {}).items() if cid not in hidden}
        full_saved = None
        for value, signature, matches, bbox in historical.get((mid, n), []):
            saved = _put(
                opts,
                "saved_image",
                value,
                {"artifact_sha256": signature, "configuration_matches": matches, "bbox": bbox},
            )
            if matches and bbox is None and saved and not full_saved:
                full_saved = saved
        nat = native.get(n, {})
        native_text = nat.get("text") or ev.get("native_text") or ""
        ni = _put(opts, "native", native_text, {"signature": nat.get("artifact_sha256")})
        old = prior_pages.get(n, {})
        fi = _put(
            opts,
            "published",
            previous_fused.get(n)
            or (
                old.get("text")
                if (old.get("candidate") or {}).get("method") == "published"
                else None
            ),
        )
        pi = _put(
            opts,
            "manual",
            manual.get(n)
            or (
                prior_pages.get(n, {}).get("text") if prior_pages.get(n, {}).get("manual") else None
            ),
        )
        edit = state["edits"].get(str(n), {})
        mi = _put(opts, "manual", edit.get("text"))
        # Previously published/cached copies of the identical transport bytes cannot
        # re-enter the page through another automatic option. Explicit manual text is retained.
        if hidden:
            wire_texts = {item["text"] for cid, item in src.get("versions", {}).items() if cid in hidden}
            duplicate_ids = [cid for cid, item in opts.items()
                             if item["method"] != "manual" and item["text"] in wire_texts]
            for cid in duplicate_ids:
                opts.pop(cid)
                hidden.add(cid)
            if fi in hidden:
                fi = None
            if full_saved in hidden:
                full_saved = None
        protected_selection = not mi and edit.get("candidate_id") in hidden
        latest = src.get("latest") if src.get("latest") in opts else None
        needs_transcript = bool(hidden) or src.get("reason") in {"missing_page_transcript", "invalid_page_receipt"}
        saved_choice = edit.get("chosen_reading")
        if saved_choice and not protected_selection and edit.get("candidate_id") not in opts:
            if _digest(saved_choice) == edit.get("candidate_id"):
                opts[edit["candidate_id"]] = saved_choice
        choice = mi or edit.get("candidate_id") or pi or fi or latest or (full_saved if needs_transcript else None) or ni
        if protected_selection:
            choice = None
        text = opts.get(choice, {}).get("text", "")
        issues = [
            str(i.get("code") if isinstance(i, dict) else i) for i in (ev.get("issues") or [])
        ]
        if protected_selection:
            issues.append("receipt_selection_needs_review")
        if hidden and not latest and not src.get("receipt_recovery") and not mi:
            issues.append("missing_page_transcript")
        notices = [i for i in issues if i == "layout_needs_review"]
        issues = [i for i in issues if i not in notices]
        status = src.get("status", "pending")
        if status not in {"success", "cached", "blank", "native", "unchanged", "cache_reused"}:
            issues.append(str(src.get("reason") or status))
        elif status != "blank" and not text:
            issues.append("missing_text")
        ocr = opts.get(src.get("latest"), {}).get("text")
        unit = units.get(n)
        reading_regions = []
        layout_id = None
        if n in layouts:
            pieces = layouts[n]
            layout_id = _layout_candidate(opts, record, n, src, pieces)
            layout_text = opts.get(layout_id, {}).get("text", "")
            if n in legacy_layouts and edit.get("candidate_id") and not mi:
                archived = {}
                previous_id = _layout_candidate(archived, record, n, src, legacy_layouts[n])
                if previous_id == choice and previous_id != layout_id:
                    opts.update(archived)
                    text = archived[previous_id]["text"]
                    reading_regions = legacy_layouts[n]
            explicit = bool(mi or pi or fi or edit.get("candidate_id"))
            method = opts.get(choice, {}).get("method")
            can_supplement = method in {None, "native"} or (
                method == "page_ocr" and courseware_layout.matches_labels(text, pieces)
            )
            if layout_id and ((not explicit and can_supplement) or choice == layout_id):
                choice, text = layout_id, layout_text
                reading_regions = pieces
            elif not explicit and method in {None, "native"}:
                reading_regions = ([courseware_layout.region("text", text)] if text else []) + [
                    row for row in pieces if row["kind"] == "image"
                ]
            if any(row["kind"] == "image" for row in reading_regions):
                issues.append("formula_region_gap")
            elif reading_regions and choice == layout_id:
                issues = [code for code in issues if code not in {"missing_page_transcript", "missing_text"}]

        broken_fallback = False
        if not (mi or pi or fi or edit.get("candidate_id")) and opts.get(choice, {}).get("method") == "native" and semantics.damaged_text(text):
            # Keep the original candidate in the inspector. An unreadable extraction is never
            # a default textbook passage. Reuse an already verified full-page image reading.
            if full_saved and not semantics.damaged_text(opts[full_saved]["text"]):
                choice, text, reading_regions = full_saved, opts[full_saved]["text"], []
            else:
                paragraphs = [s for s in text.split("\n\n") if s.strip() and not semantics.damaged_text(s)]
                text = "\n\n".join(paragraphs)
                choice = _put(opts, "readable_extract", text, {"original_candidate_id": ni, "page": n})
                reading_regions = [courseware_layout.region("text", text)] if text else []
                reading_regions.append(courseware_layout.region("image", reason="damaged_text_layer"))
                broken_fallback = True
                issues.append("damaged_text_layer")

        def coverage(value):
            if not unit or not value:
                return None
            return document_candidate_quality.assess(
                candidate_id="draft:" + str(n),
                text=value,
                inventory=unit,
                source_refs=[unit["source_ref"]],
                prose_style=True,
            )

        coverage_regions = []
        assessment = coverage(text)
        if assessment and status != "blank":
            missed = assessment["coverage_state"] in {"definite_gap", "suspected_gap"}
            # Prefer a separately supported native candidate when the default reading omits a region.
            if missed and not (mi or pi or fi or edit.get("candidate_id")) and ni and choice != ni and not reading_regions and not semantics.damaged_text(native_text):
                other = coverage(native_text)
                if other and other["coverage_state"] == "covered":
                    choice, text, assessment = ni, native_text, other
                    missed = False
            if missed:
                for issue in assessment.get("issues", []):
                    rid = issue.get("region_id")
                    if not rid or issue["code"] != "missing_required_region":
                        continue
                    region = next((r for r in unit["regions"] if r["region_id"] == rid), {})
                    proof = _digest(
                        [record["sha256"], n, ev.get("image_sha256"), rid, region, choice, text]
                    )
                    old = edit.get("region_quotes", {}).get(rid, {})
                    if old.get("proof") == proof and old.get("quote") and old["quote"] in text:
                        continue
                    coverage_regions.append(
                        {
                            "region_id": rid,
                            "bbox": region.get("bbox"),
                            "expected": unit.get("region_texts", {}).get(rid, ""),
                            "proof": proof,
                        }
                    )
                if coverage_regions or not any(
                    i["code"] == "missing_required_region" for i in assessment.get("issues", [])
                ):
                    issues.append("coverage_gap")
            if (
                assessment["coverage_state"] == "unknown"
                and not unit.get("region_texts")
                and not by_page.get(n)
                and status != "blank"
            ):
                issues.append("source_coverage_unknown")
        if not unit and status not in {"blank", "pending"} and not (native_text and text):
            issues.append("source_coverage_unknown")
        if edit.get("uncertain"):
            issues.append("human_uncertain")
        if choice and choice not in opts:
            issues.append("candidate_changed")
        if any(mark in text for mark in ("\ufffd", "[UNREADABLE]", "【无法辨认】")):
            issues.append("unreadable_text")
        figures_here = [dict(f, relevance=courseware_figures.relevance(f, text, verified_textbox=n in text_only_pages)) for f in by_page.get(n, [])]
        if figures_here:
            issues = [i for i in issues if i != "figure_needs_review"]
        fig_edits = edit.get("figures", {})
        for fig in figures_here:
            fig["exercise_gaps"] = courseware_figure_semantics.exercise_gaps(fig, text)
            intent = fig_edits.get(fig["figure_id"], {})
            if fig["relevance"] == "non_instructional":
                continue
            if intent.get("revision") != fig.get("revision") or intent.get("action") not in {
                "accept",
                "edit",
                "exclude",
            }:
                issues.append("figure_review")
            elif intent.get("action") == "accept" and (fig["status"] != "reviewable" or fig["exercise_gaps"] or any(
                row["basis"] == "visual_inference" and str(i) not in intent.get("relation_reviews", {})
                for i, row in enumerate(fig.get("relation_evidence", []))
            )):
                issues.append("figure_partial")
        # Compare the actual selected reading, after the coverage fallback or
        # layout reconstruction has chosen the candidate.
        native_issues = _native_formula_checks(formula_rows.get(n, []), text, reading_regions)
        # An automatic fallback can choose native text on a real a/α conflict.
        # Keep that independently observed disagreement for explicit review.
        reference = reference_pages.get(n)
        semantic_parser = reference or nat or {}
        comparison_text = semantic_parser.get("text") or native_text
        if not reference and choice == ni and ocr and ocr != text:
            comparison_text = ocr
            semantic_parser = {"source_label": "整页图像识别", "artifact_sha256": _digest(ocr)}
        differences = list(native_issues)
        if opts.get(choice, {}).get("method") != "layout_recovery":
            if reference:
                differences.extend(semantics.reference_differences(reference, nat, text, unit))
            else:
                differences.extend(courseware_comparison.local_differences(comparison_text, text, unit))
        if any(d["code"] == "native_formula_unlocated" for d in differences):
            issues.append("native_formula_unlocated")
        if any(d["code"] != "native_formula_unlocated" for d in differences):
            issues.append("symbol_conflict")
        semantic_text, semantic_issues = semantics.assess(
            source=record["sha256"], page=n, slide=src.get("slide_id"), text=text, parser=semantic_parser,
            differences=differences, objects=formula_rows.get(n, []), previews=previews,
            peer_parser=nat if reference else None,
            evidence=ev, decisions=edit.get("semantic_decisions", {}),
            automatic=not (mi or pi or fi or edit.get("candidate_id") or reading_regions or choice == ni),
        )
        if broken_fallback:
            semantic_issues.append({
                "issue_id": _digest([record["sha256"], n, ni, "damaged_text_layer"]),
                "page": n, "slide_id": src.get("slide_id"), "source_sha256": record["sha256"],
                "kind": "damaged_text_layer", "status": "pending", "reading": "", "alternative": "",
                "reading_source": "原生文字层", "alternative_source": "", "bbox": None,
                "evidence": [{"source": "原生文字层", "sha256": _digest(native_text)}],
                "reason": "文字层字形映射损坏，此范围尚无可靠正文，请查看原页或补录。",
            })
        source_candidate = opts.get(choice, {})
        if semantic_issues and source_candidate:
            origin = source_candidate.get("evidence") or {}
            reading_evidence = {
                "candidate_id": choice,
                "method": source_candidate["method"],
                "text_sha256": hashlib.sha256(source_candidate["text"].encode()).hexdigest(),
                "image_sha256": origin.get("image_sha256"),
                "artifact_sha256": origin.get("artifact_sha256") or origin.get("signature"),
            }
            for issue in semantic_issues:
                issue["reading_evidence"] = reading_evidence
                if issue["reading_source"] == "当前草稿":
                    issue["reading_source"] = {
                        "page_ocr": "整页图像识别", "saved_image": "已保存的图像识别结果",
                        "native": "原生文字层", "layout_recovery": "原件版式恢复",
                        "manual": "人工正文", "published": "已发布正文",
                    }.get(source_candidate["method"], "当前草稿")
        if semantic_text != text:
            choice = _put(opts, "semantic_correction", semantic_text, {
                "source_sha256": record["sha256"], "page": n, "original_candidate_id": choice,
                "corrections": [i for i in semantic_issues if i.get("applied")],
            })
            text = semantic_text
            reading_regions = []
        if any(i["status"] == "pending" and i["kind"] != "damaged_text_layer" for i in semantic_issues):
            issues.append("symbol_conflict")
        elif semantic_issues:
            issues = [i for i in issues if i != "symbol_conflict"]
        if any(i.get("applied") for i in semantic_issues):
            notices.append("semantic_correction")
        basis = _digest(
            [
                record["sha256"],
                n,
                native_text,
                ocr,
                ev.get("image_sha256"),
                choice,
                text,
                [{k: v for k, v in f.items() if k not in {"relation_evidence", "exercise_gaps"}}
                 for f in figures_here],
                differences,
                (assessment or {}).get("assessment_id"),
            ]
        )
        # A decision names the actual evidence and the ambiguity it resolved.
        if edit.get("resolved_against") == basis and not any(
            i["status"] == "pending" for i in semantic_issues
        ):
            issues = [i for i in issues if i != "symbol_conflict"]
            # The user supplied a transcription for this exact image. Machine detection of
            # a remaining omission or unreadable glyph still wins over confirmation.
            if (
                mi
                and text.strip()
                and ev.get("image_sha256")
                and not ({"coverage_gap", "unreadable_text"} & set(issues))
            ):
                issues = [
                    i
                    for i in issues
                    if i != "source_coverage_unknown" and i != str(src.get("reason") or status)
                ]
        pages.append(
            {
                "page": n,
                "slide_id": src.get("slide_id"),
                "status": status,
                "issues": sorted(set(issues)),
                "notices": sorted(set(notices)),
                "candidates": opts,
                "receipt_recovery": src.get("receipt_recovery") or (
                    {"classification": ev["receipt_kind"], "cache_key": ev.get("page_receipt_key")}
                    if ev.get("receipt_kind") and ev["receipt_kind"] != "plain" else None
                ),
                "selected": choice,
                "text": text,
                "figures": figures_here,
                "figure_edits": fig_edits,
                "reading_regions": reading_regions,
                "coverage_regions": coverage_regions,
                "region_quotes": edit.get("region_quotes", {}),
                "basis": basis,
                "differences": differences,
                "semantic_issues": semantic_issues,
            }
        )
    revision = _digest([state, prior_rev, pages, unlocated, pair_stamp])
    return {
        "available": True,
        "presentation": Path(record["filename"]).suffix.lower() in {".ppt", ".pptx"},
        "layout_reference": (state.get("layout_reference") or {}).get("pdf_sha256"),
        "material_id": mid,
        "source_revision": record["revision"],
        "source_sha256": record["sha256"],
        "revision": revision,
        "strategy": state["strategy"],
        "total_pages": state["total_pages"],
        "pages": pages,
        "preparation_error": state.get("preparation_error"),
        "published_revision": prior_rev,
        "published_draft_revision": published.get("draft_revision"),
        "unlocated_manual": unlocated,
        "pair_stamp": pair_stamp,
        "legacy": state["legacy"],
    }


def view(sid, mid):
    rec = _record(sid, mid)
    state = _state(sid, mid)
    return _snapshot(sid, rec, state) if state else {"available": False}


def _check(snap, expected):
    if snap["revision"] != expected:
        raise WorkbenchError(
            WorkbenchCode.REVISION_CONFLICT, detail="课件或草稿已更新，请重新载入后核对。"
        )


def edit_page(
    sid,
    mid,
    n,
    *,
    expected_revision,
    candidate_id=None,
    text=None,
    resolve_symbol=False,
    semantic_decision=None,
    region_quote=None,
    uncertain=None,
    figures=None,
):
    with json_store.json_transaction(store.subject_dir(sid)):
        rec = _record(sid, mid)
        state = _state(sid, mid)
        snap = _snapshot(sid, rec, state)
        _check(snap, expected_revision)
        if not 1 <= n <= len(snap["pages"]):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
        page = snap["pages"][n - 1]
        edit = state["edits"].setdefault(str(n), {})
        if semantic_decision is not None:
            if candidate_id is not None or text is not None or resolve_symbol:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
            item = next((s for s in page["semantic_issues"] if s["issue_id"] == semantic_decision["issue_id"]), None)
            action = semantic_decision["action"]
            if not item or action not in {"keep", "adopt", "reopen"} or item.get("start") is None:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT, detail="这个疑点的位置或证据已变化，请重新核对。")
            edit.setdefault("semantic_decisions", {})[item["issue_id"]] = action
            edit.pop("resolved_against", None)
        if candidate_id is not None:
            if candidate_id not in page["candidates"] or page["candidates"][candidate_id].get(
                "evidence", {}
            ).get("bbox"):
                raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
            edit.pop("text", None)
            edit["candidate_id"] = candidate_id
            edit["chosen_reading"] = page["candidates"][candidate_id]
            edit.pop("semantic_decisions", None)
        if text is not None:
            if not text.strip():
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
            edit["text"] = text
            edit.pop("semantic_decisions", None)
        if uncertain is not None:
            edit["uncertain"] = uncertain
        if region_quote is not None:
            region = next(
                (
                    r
                    for r in page["coverage_regions"]
                    if r["region_id"] == region_quote["region_id"]
                ),
                None,
            )
            quote = region_quote["quote"].strip()
            if (
                not region
                or not region.get("bbox")
                or len(quote) < 2
                or quote not in page["text"]
                or text is not None
                or candidate_id
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="请从已核对的本页正文中摘录该区域的文字，或先修改正文。",
                )
            edit.setdefault("region_quotes", {})[region["region_id"]] = {
                "proof": region["proof"],
                "quote": quote,
                "bbox": region["bbox"],
            }
        for decision in figures or []:
            match = next(
                (
                    f
                    for f in page["figures"]
                    if f["figure_id"] == decision["figure_id"]
                    and f["revision"] == decision["revision"]
                ),
                None,
            )
            if not match:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            chosen = edit.setdefault("figures", {})
            old = chosen.get(match["figure_id"], {})
            if old.get("revision") != match["revision"]:
                old = {}
            reviews = dict(old.get("relation_reviews", {}))
            if decision["action"] in {"correct_relation", "confirm_relation"}:
                index = decision.get("relation_index")
                if type(index) is not int or not 0 <= index < len(match["relations"]):
                    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="该图解关系不存在。")
                correct = decision["action"] == "correct_relation"
                text_value = (decision.get("text") or "").strip()
                if correct and not text_value:
                    raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请填写核对后的关系。")
                reviews[str(index)] = {"action": "correct" if correct else "confirm",
                    "text": text_value if correct else match["relations"][index]["description"]}
                chosen[match["figure_id"]] = dict(old, figure_id=match["figure_id"],
                    revision=match["revision"], action=old.get("action", "review"), relation_reviews=reviews)
            else:
                chosen[match["figure_id"]] = dict(decision, relation_reviews=reviews)
        updated = _snapshot(sid, rec, state)
        if resolve_symbol and text is None and not candidate_id:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="请选择核对过的读法或填写正文。"
            )
        if resolve_symbol:
            current = updated["pages"][n - 1]
            # Legacy requests may still select a page reading. Multiple distinct
            # conflicts must each receive their own decision.
            if not any(s["status"] == "pending" for s in current["semantic_issues"]):
                edit["resolved_against"] = current["basis"]
        _save(sid, mid, state)
        return _snapshot(sid, rec, state) if resolve_symbol else updated


def publish(sid, mid, *, expected_revision, request_id, accept_partial=False):
    from deeptutor.subjects import courseware_figures, courseware_publication
    from deeptutor.subjects.learning import publication_transactions

    rid = require_uuid4(request_id)
    digest = _digest(["courseware-confirm", mid, expected_revision, accept_partial])
    with (
        material_text._transaction(sid),
        publication_transactions.transaction(sid, material_quality=True),
    ):
        prior = material_text._lookup(sid, rid, digest)
        if prior:
            return prior
        rec = _record(sid, mid)
        state = _state(sid, mid)
        snap = _snapshot(sid, rec, state)
        _check(snap, expected_revision)
        material_text._assert_no_active_jobs(sid, material_ids=[mid], kb_names=[rec.get("kb_name")])
        src = material_reader.resolve_material_file(sid, rec)
        with src.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != rec["sha256"]:
                raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
        if snap["pair_stamp"] and not snap["pair_stamp"]["primary"]:
            raise WorkbenchError(
                WorkbenchCode.REVISION_CONFLICT, detail="请从配对课件的主来源确认整份正文。"
            )
        pending = [{"page": p["page"], "issues": p["issues"]} for p in snap["pages"] if p["issues"]]
        if any("receipt_selection_needs_review" in p["issues"] for p in snap["pages"]):
            raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_GAP, detail="之前选择的识别回执没有可发布正文。请重新选择候选或录入人工正文。")
        if not snap["total_pages"] or (pending and not accept_partial):
            raise WorkbenchError(
                WorkbenchCode.DOCUMENT_QUALITY_GAP,
                detail="请核对草稿待处理页，或明确选择部分确认。",
            )
        blocks = []
        prior_text = snap["unlocated_manual"]
        if prior_text:
            blocks.append(
                material_text._auto_block(
                    {
                        "id": "courseware_prior_manual",
                        "text": prior_text,
                        "section": "保留的人工正文",
                    }
                )
            )
        details = []
        for p in snap["pages"]:
            n = p["page"]
            loc = "page" if Path(rec["filename"]).suffix.lower() == ".pdf" else "slide"
            selected_figures = []
            issue_blocks = {}
            parts = courseware_publication.page_parts(p, rec["filename"], block_ids=issue_blocks)
            for fig in p["figures"]:
                dec = p["figure_edits"].get(fig["figure_id"], {})
                if dec.get("action") == "exclude":
                    continue
                current = dec if dec.get("revision") == fig.get("revision") else {}
                action = current.get("action")
                if action == "edit":
                    figure_parts = [(current["text"], False)] if current.get("text") else []
                elif action == "accept":
                    figure_parts = courseware_figures.learning_parts(fig, current)
                elif accept_partial and fig.get("relevance") != "non_instructional":
                    readings = courseware_figures.learning_parts(fig, current)
                    content = "\n".join(value for value, _ in readings if value)
                    if not content:
                        content = "此图区尚无可靠读法，请查看原图。"
                    figure_parts = [(content, True)]
                    action = "pending"
                else:
                    continue
                first_block = len(parts)
                for value, uncertain in figure_parts:
                    if value:
                        if uncertain:
                            locator = courseware_publication.location(rec["filename"], n, fig)
                            value = f"【图解待核对】{locator}。请展开原页核对。\n" + value
                        parts.append((value, uncertain))
                if figure_parts:
                    selected_figures.append({
                        "text": "\n".join(value for value, _ in figure_parts),
                        "source": fig, "action": action, "decision": current,
                        "block_ids": [f"courseware_{n}_{i}" for i in range(first_block, len(parts))],
                    })
            for i, (value, uncertain) in enumerate(parts):
                if value:
                    blocks.append(material_text._auto_block({
                        "id": f"courseware_{n}_{i}", loc: n, "text": value,
                        "quality_status": "needs_review" if p["issues"] or uncertain else "confirmed",
                        "quality_reason": courseware_publication.PENDING if uncertain else "",
                    }))
            details.append(
                {k: p[k] for k in ("page", "slide_id", "text", "selected", "issues", "basis")}
                | {
                    "manual": p["candidates"].get(p["selected"], {}).get("method") == "manual",
                    "region_quotes": p.get("region_quotes", {}),
                    "reading_regions": p.get("reading_regions", []),
                    "candidate": p["candidates"].get(p["selected"]),
                    "figures": selected_figures,
                    "semantic_issues": [
                        dict(item, block_ids=issue_blocks.get(item["issue_id"], []))
                        for item in p.get("semantic_issues", [])
                    ],
                }
            )
        if not blocks:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="尚无可确认的正文")
        size = sum(len(b["text"]) for b in blocks)
        if size > material_text.MAX_COURSEWARE_CODEPOINTS or len(blocks) > material_text.MAX_BLOCKS:
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail=(
                f"本份课件正文及核对证据共 {size} 字、{len(blocks)} 段。单份确认最多 "
                f"{material_text.MAX_COURSEWARE_CODEPOINTS} 字、{material_text.MAX_BLOCKS} 段。"
                "请分成多份课件后确认。"))
        rev = material_text._new_user_revision(
            subject_id=sid,
            record=rec,
            auto={"parser_signature": material_text.COURSEWARE_PUBLICATION_SIGNATURE},
            base={"text_revision": snap["published_revision"]},
            blocks=blocks,
        )
        # No mutable pointer references these two immutable files until both are durable.
        stored = rev["text_revision"]
        material_text._write_revision(sid, rev)
        json_store.atomic_write_object(
            _root(sid, mid) / (stored + ".json"),
            {
                "draft_revision": expected_revision,
                "source_sha256": rec["sha256"],
                "pair_stamp": snap["pair_stamp"],
                "pages": details,
                "pending": pending,
                "unlocated_manual": prior_text,
            },
        )
        pointers = material_text.read_state(sid)["materials"]
        auto = material_text._auto_text(sid, rec, via=False)
        signature = material_text._signature(
            identity_id=mid,
            material_revision=rec["revision"],
            source_sha256=rec["sha256"],
            source_material_id=mid,
            source_material_revision=rec["revision"],
            text_revision=stored,
            origin=rev["origin"],
            parser_signature=rev["parser_signature"],
            quality_signature=str(auto.get("quality_signature") or ""),
            blocks=blocks,
            via_material_id=None,
        )
        pointers[mid] = material_text._pointer(
            text_revision=stored,
            signature=signature,
            material_revision=rec["revision"],
            source_sha256=rec["sha256"],
        )
        material_text._write_state(sid, pointers)
        result = {
            "text_revision": stored,
            "status": "partial" if pending else "complete",
            "pending": pending,
            "indexed": False,
        }
        material_text._remember(sid, rid, digest, result)
    material_text._invalidate_indexes(sid, [rec])
    return result
