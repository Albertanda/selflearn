"""Read-only source eligibility and durable evidence of explicit index publication."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from deeptutor.subjects import (
    json_store,
    material_catalog,
    material_pages,
    material_reader,
    material_text,
    store,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

NAME = "index_publications.json"
IDENTITY = (
    "material_revision",
    "source_sha256",
    "parse_identity",
    "text_revision",
    "effective_text_signature",
    "review_revision",
    "blocks_digest",
    "document_pair_id",
    "document_pair_source_digest",
    "document_pair_primary",
    "document_pair_content_digest",
)


def read_state(subject_id):
    path = json_store.confined(store.subject_dir(subject_id), store.subject_dir(subject_id) / NAME)
    text = json_store._read_text(path)
    if text is None:
        return {"schema_version": 1, "revision": "none", "retrieval": {}, "study": {}}
    state = json_store._strict_loads(text, source=path)
    if (
        not isinstance(state, dict)
        or state.get("schema_version") != 1
        or not all(isinstance(state.get(k), dict) for k in ("retrieval", "study"))
    ):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR)
    return state


def manifest_row(subject_id, record):
    mid = str(record["material_id"])
    projection = material_reader.source_blocks(subject_id, mid)
    effective = material_text.resolve_material_text(subject_id, mid, record=record)
    review = material_pages.material_reviews(subject_id, mid, record=record, projection=projection)
    pointer = material_text.read_state(subject_id)["materials"].get(mid)
    blocks = material_pages.index_page_blocks(
        subject_id,
        record,
        projection=projection,
        effective=effective,
        has_pointer=bool(pointer and material_text._pointer_matches(pointer, record)),
    )
    if blocks is None:
        if pointer and material_text._pointer_matches(pointer, record):
            blocks = effective.get("blocks") or []
        else:
            from deeptutor.subjects.learning.initial_publication import _eligible

            blocks = _eligible(mid, projection, subject_id=subject_id, record=record)[0]
    blocks = [dict(row) for row in blocks if str(row.get("text") or "").strip()]
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if not lesson_signal_publication.is_current(subject_id, record):
            blocks = []
    fusion_source = {}
    if record.get("derivation_kind") == "paired_fusion":
        from deeptutor.subjects import document_fusion_publication
        pub = document_fusion_publication.active_publication(subject_id, record["document_id"])
        if pub and pub["publication_id"] == record.get("fusion_publication_id"):
            fusion_source = {"source_partial": pub.get("status") == "partial",
                             "quality_summary": pub.get("quality_summary"),
                             "quality_pending": pub.get("quality_pending", []),
                             "fusion_publication_id": pub["publication_id"]}
    units = material_pages._units(subject_id, record, projection=projection, effective=effective)
    row = {
        "material_id": mid,
        "kb_name": str(record.get("kb_name") or ""),
        "filename": record.get("filename"),
        "material_revision": record["revision"],
        "source_sha256": record["sha256"],
        "parse_identity": material_pages._parse_identity(projection),
        "parse_revision": projection.get("parse_revision"),
        "text_revision": effective["text_revision"],
        "effective_text_signature": effective["effective_text_signature"],
        "review_revision": review.get("revision") or "",
        **({"source_coverage": record.get("coverage"),
            "source_partial": record.get("publication_status") == "partial"}
           if record.get("representation") == "lecture_signals" else {}),
        **fusion_source,
        "quality": effective.get("quality"),
        "eligible_blocks": len(blocks),
        "blocks": blocks,
        "blocks_digest": hashlib.sha256(
            json.dumps(blocks, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest(),
        "physical_total": len(units),
        "eligible_pages": len(
            {(b.get("page"), b.get("slide")) for b in blocks if b.get("page") or b.get("slide")}
        ),
        "omitted_pages": sum(not u.get("fact_eligible") for u in units),
        "awaiting_review": sum(
            u.get("status") not in ("empty", "excluded") and not u.get("fact_eligible")
            for u in units
        ),
    }
    from deeptutor.subjects import courseware_drafts
    if courseware_drafts.eligible(record):
        state=courseware_drafts._state(subject_id,mid)
        if state and courseware_drafts._match(record,state):
            revision=effective.get("text_revision") or ""
            formal={}
            if material_text.TEXT_REVISION_RE.fullmatch(revision):
                formal=json_store.read_object(courseware_drafts._root(subject_id,mid)/(revision+".json"),default={})
            if formal:
                row.update(physical_total=len(formal["pages"]),awaiting_review=len(formal["pending"]),
                    source_partial=bool(formal["pending"]),quality_pending=formal["pending"],
                    omitted_pages=sum(not p["text"] and not p["figures"] for p in formal["pages"]))
            elif not blocks and not state["legacy"]:
                row.update(physical_total=state["total_pages"],awaiting_review=state["total_pages"],
                    omitted_pages=state["total_pages"])
    from deeptutor.subjects import document_pairs

    row.update(document_pairs.pair_fields_for_record(subject_id, record))
    return row


def verify_rows(subject_id, rows):
    for row in rows:
        record = material_catalog.find_material(subject_id, row["material_id"])[0]
        if record.get("deleted"):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
        current = manifest_row(subject_id, record)
        if any(current.get(key) != row.get(key) for key in IDENTITY):
            raise WorkbenchError(
                WorkbenchCode.SOURCE_CHANGED, detail="正文、复核或原件已变化，请重新建立索引"
            )


def _legacy(subject_id, record, kind):
    if kind == "study":
        from deeptutor.subjects import study_index

        index = study_index.read_index(subject_id)
        source = next(
            (
                s
                for s in (index or {}).get("source_set", [])
                if s.get("material_id") == record["material_id"]
            ),
            None,
        )
        coverage = next(
            (
                c
                for c in (index or {}).get("coverage", {}).get("materials", [])
                if c.get("material_id") == record["material_id"]
                and c.get("state") in ("complete", "partial")
            ),
            None,
        )
        if source and coverage:
            current = manifest_row(subject_id, record)
            if all(
                str(source.get(k) or "") == str(current.get(k) or "")
                for k in ("material_revision", "text_revision", "effective_text_signature")
            ):
                return {
                    **current,
                    "study_coverage": coverage,
                    "indexed_block_ids": sorted(
                        {
                            a["block_id"]
                            for a in index.get("anchors") or []
                            if a.get("material_id") == record["material_id"]
                        }
                    ),
                }
        return None
    from deeptutor.subjects import material_manifest, uploads

    kb = str(record.get("kb_name") or "")
    if not kb:
        return None
    directory = uploads.kb_paths(subject_id, kb, create=False)[0]
    state = material_manifest.load_index_state(directory, subject_id=subject_id, kb_name=kb)
    if not state or not (state.get("status") == "ready" or state.get("last_ready")):
        return None
    source = material_text.read_index_source(directory, subject_id=subject_id, kb_name=kb)
    published = state if state.get("status") == "ready" else state.get("last_ready")
    if (
        not source
        or not published
        or source.get("text_set_digest") != published.get("text_set_digest")
    ):
        return None
    row = (source or {}).get("files", {}).get(record.get("filename"))
    if not row or row.get("excluded") or row.get("material_id") != record["material_id"]:
        return None
    current = manifest_row(subject_id, record)
    if row.get("text") != "\n\n".join(str(block["text"]) for block in current["blocks"]):
        return None
    if all(
        str(row.get(k) or "") == str(current.get(k) or "")
        for k in ("material_revision", "source_sha256", "text_revision", "effective_text_signature")
    ):
        return current
    return None


def current_entry(subject_id, record, kind="retrieval", *, state=None):
    if record.get("deleted"):
        return None
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        if not lesson_signal_publication.is_current(subject_id, record):
            return None
    from deeptutor.subjects import document_pairs

    pair_context = document_pairs.active_variant_context(subject_id, str(record.get("material_id") or ""))
    if pair_context is not None and (not pair_context["is_primary"] or pair_context.get("fused")):
        # A secondary format, or either original variant after a fusion
        # publication, is not current indexed content. Historical anchors still
        # resolve from the original material; only the current query/index
        # projection is filtered.
        return None
    if not store.get_knowledge_record(subject_id, str(record.get("kb_name") or "")):
        return None
    state = state if state is not None else read_state(subject_id)
    row = state[kind].get(record["material_id"])
    if row is None:
        # Once a source has a versioned publication receipt, stale evidence may
        # never fall back to a weaker legacy proof.
        legacy = _legacy(subject_id, record, kind)
        if legacy is None or not document_pairs.publication_current(subject_id, record, legacy):
            return None
        return legacy
    if kind == "retrieval":
        from deeptutor.subjects import material_manifest, uploads

        kb = str(record.get("kb_name") or "")
        directory = uploads.kb_paths(subject_id, kb, create=False)[0]
        published = material_manifest.load_index_state(directory, subject_id=subject_id, kb_name=kb)
        if published and published.get("status") == "ready":
            source = material_text.read_index_source(directory, subject_id=subject_id, kb_name=kb)
            if not source or source.get("text_set_digest") != published.get("text_set_digest"):
                return None
    current = manifest_row(subject_id, record)
    if (
        record.get("lecture_projection")
        and current["blocks"]
        and all(current.get(k) == row.get(k) for k in IDENTITY if k != "blocks_digest")
    ):
        if current["blocks_digest"] != row["blocks_digest"]:
            prior_blocks = {b["id"]: b for b in row["blocks"]}
            if all(prior_blocks.get(b["id"]) == b for b in current["blocks"]):
                if not document_pairs.publication_current(subject_id, record, row):
                    return None
                return {
                    **row,
                    "blocks": current["blocks"],
                    "eligible_blocks": len(current["blocks"]),
                    "publication_partial": True,
                }
    if not all(current.get(k) == row.get(k) for k in IDENTITY):
        return None
    return row if document_pairs.publication_current(subject_id, record, row) else None


def entries(subject_id, kind="retrieval", kb_name=None):
    state = read_state(subject_id)
    result = {}
    for record in material_catalog.effective_materials(subject_id, include_deleted=False)[0]:
        if kb_name is not None and record.get("kb_name") != kb_name:
            continue
        row = current_entry(subject_id, record, kind, state=state)
        if row:
            result[record["material_id"]] = row
    return result


def publish(subject_id, kind, rows, *, generation):
    with json_store.json_transaction(store.subject_dir(subject_id)):
        verify_rows(subject_id, rows)
        state = read_state(subject_id)
        for row in rows:
            if row["eligible_blocks"]:
                state[kind][row["material_id"]] = {**row, "generation": generation}
            else:
                state[kind].pop(row["material_id"], None)
        state["revision"] = (
            "ipub_"
            + hashlib.sha256(
                json.dumps(state, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()[:24]
        )
        json_store.atomic_write_object(store.subject_dir(subject_id) / NAME, state)


def subject_for_kb(kb_dir):
    path = Path(kb_dir).resolve()
    try:
        sid = path.parent.parent.name
        root = store.subject_dir(sid)
        return sid if path.parent == root / "knowledge_bases" else None
    except Exception:
        return None


def filter_nodes(kb_dir, nodes):
    sid = subject_for_kb(kb_dir)
    if sid is None:
        return list(nodes)
    available = entries(sid, kb_name=Path(kb_dir).name)
    result = []
    for node in nodes:
        meta = getattr(getattr(node, "node", node), "metadata", {}) or {}
        row = available.get(meta.get("material_id"))
        if row and row.get("publication_partial"):
            content = getattr(getattr(node, "node", node), "text", "")
            allowed = [b["text"] for b in row["blocks"]]
            if not content.strip() or not all(
                any(piece in text for text in allowed)
                for piece in content.split("\n\n")
                if piece.strip()
            ):
                continue
        if row and all(
            str(meta.get(key) or "") == str(row.get(key) or "")
            for key in ("material_revision", "text_revision", "effective_text_signature")
        ):
            result.append(node)
    return result
