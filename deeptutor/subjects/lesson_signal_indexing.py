"""Adapters from managed lesson evidence to existing material/anchor contracts.

No extraction happens here. The strict legacy SourceAnchor stays a material
anchor; multi-recording provenance is an independent read-only projection.
"""
from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import quote, urlencode

from deeptutor.subjects import lesson_signal_publication as publication
from deeptutor.subjects import lesson_signals, lectures, lessons, source_anchors
from deeptutor.subjects.workbench_errors import WorkbenchError


def grounded_concept_names(concepts, anchor):
    """Only attach a claim to concepts supported by its current source block."""
    return [name for name, concept in concepts.items()
        if any(isinstance(ref, Mapping)
            and ref.get("validity") == "current"
            and all(ref.get(key) == anchor.get(key) for key in (
                "subject_id", "material_id", "material_revision",
                "artifact_sha256", "text_revision", "block_id"))
            for ref in concept.get("source_refs", []))]


def study_signals(sid, source, concepts):
    record = source["record"]
    if not publication.is_current(sid, record):
        return []
    _text, provenance = publication.material_text(sid, record)
    claims = {"explicit_exam": "required", "emphasis": "emphasized", "excluded_exam": "excluded",
              "possible_exam": "uncertain", "past_exam_recollection": "uncertain"}
    sidecar_blocks = {b["signal_id"]: b for b in provenance["blocks"] if b.get("signal_id")}
    blocks = {b["id"]: b for b in source.get("blocks") or []}
    result = []
    for signal in provenance["signals"]:
        if signal["review_state"] == "rejected":
            continue
        stored = sidecar_blocks.get(signal["signal_id"])
        block = blocks.get(stored["id"]) if stored else None
        if block is None:
            continue
        for evidence in signal["evidence"]:
            # Long source blocks are represented by an exact bounded excerpt,
            # while the full quote remains available in the provenance view.
            excerpt = evidence["quote"][:source_anchors.MAX_QUOTE]
            if not excerpt or excerpt not in block["text"]:
                continue
            anchor = source_anchors.build_anchor(sid, record, block, excerpt)
            # A lesson can cover unrelated topics and conflicting exam scopes.
            # Only concepts actually grounded in this signal's block inherit it.
            grounded_concepts = grounded_concept_names(concepts, anchor)
            result.append({"claim": claims[signal["signal_kind"]], "signal_kind": signal["signal_kind"],
                "quote": excerpt, "term": signal.get("term"), "exam_year": signal.get("exam_year"),
                "speaker_verified": False, "source_refs": [anchor], "review_state": signal["review_state"],
                "validity": "current", "source_status": "located", "concept_names": grounded_concepts})
    return result


def evidence_links(sid, record, block_id, *, source_sha256=None):
    """Preserve extraction identities; audio availability is a separate fact."""
    if source_sha256 and source_sha256 != record.get("sha256"):
        history = publication.get_publication(sid, record["lesson_id"])["history"]
        for previous in history:
            candidate = {**record, **previous, "sha256": source_sha256}
            try:
                _text, provenance = publication.material_text(sid, candidate)
            except WorkbenchError:
                continue
            if any(b["id"] == block_id for b in provenance["blocks"]):
                record = candidate
                break
        else:
            return []
    else:
        _text, provenance = publication.material_text(sid, record)
    block = next((b for b in provenance["blocks"] if b["id"] == block_id), None)
    if not block:
        return []
    generation = lesson_signals.get_generation(sid, record["lesson_id"], provenance["generation_id"])
    members = {m["lecture_id"]: m for m in generation["snapshot"]["members"]}
    current = publication.is_current(sid, record)
    rows = {r["lecture_id"]: r for r in (lectures._read_state(sid) or {}).get("lectures", [])}
    result = []
    for ref in block.get("evidence") or []:
        member = members.get(ref["lecture_id"], {})
        row = rows.get(ref["lecture_id"])
        audio = lessons._audio_status(sid, row)[0] if row else False
        title = member.get("display_context", {}).get("lesson_title") or record.get("display_name") or ""
        link = "/subjects/" + quote(sid, safe="") + "?" + urlencode({
            "tab": "exam", "lesson": ref["lesson_id"], "lecture": ref["lecture_id"],
        })
        result.append({**ref, "lesson_title_at_extraction": title,
                       "snapshot_available": True, "audio_available": audio,
                       "current": current, "url": link})
    return result
