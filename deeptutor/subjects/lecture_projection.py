"""Explicit, literal classroom index projections and source currency checks."""

from __future__ import annotations

import hashlib
import json

from deeptutor.subjects import exam_points, lectures, material_catalog
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

MODES = ("highlights", "selected_blocks", "full_clean")


def _hash(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def signal_kind(point):
    if point.get("signal_kind"):
        return point["signal_kind"]
    import re

    quote = str(point.get("evidence") or "")
    if re.search(r"不考|不会考|不用重点看", quote):
        return "excluded_exam"
    if re.search(r"去年|往年", quote):
        return "past_exam_recollection"
    if re.search(r"可能|也许|不一定", quote):
        return "possible_exam"
    if re.search(r"必考|肯定.{0,3}考|一定.{0,3}考", quote):
        return "explicit_exam"
    return "emphasis"


def current_points(sid, lid, raw_revision, clean_revision):
    out = []
    cache = {}
    for point in exam_points.load(sid):
        refs = point.get("source_refs") or []
        if point.get("lecture_id") != lid or not refs:
            continue
        mapped = []
        for ref in refs:
            if ref.get("lecture_id") != lid:
                continue
            try:
                block = _unchanged_block(
                    sid,
                    lid,
                    ref["raw_revision"],
                    ref.get("clean_revision") or "",
                    ref["block_id"],
                    cache=cache,
                )
            except (WorkbenchError, KeyError, TypeError):
                block = None
            if block is None or ref["quote"] not in block["text"]:
                continue
            mapped.append(
                {
                    **ref,
                    "block_id": block["id"],
                    "raw_revision": raw_revision,
                    "clean_revision": clean_revision,
                    "char_range": ref.get("char_range")
                    if ref.get("raw_revision") == raw_revision
                    else None,
                    "time_range": ref.get("time_range")
                    if ref.get("raw_revision") == raw_revision
                    else None,
                }
            )
        if mapped:
            out.append({**point, "source_refs": mapped})
    return out


def build(sid, lid, clean_revision, *, mode="highlights", selected_block_ids=None):
    if mode not in MODES:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="请选择课堂重点、所选文本块或完整清洗稿。"
        )
    text, clean, lecture = lectures.clean_text_for_import(sid, lid, clean_revision)
    blocks = lectures.detection_blocks(clean)
    if not clean.get("user_edited"):
        allowed = set(clean.get("selected_block_ids") or [])
        blocks = [b for b in blocks if b["id"] in allowed]
    ids = [b["id"] for b in blocks]
    by_id = {b["id"]: b for b in blocks}
    points = current_points(sid, lid, lecture["raw_revision"], clean_revision)
    if mode == "highlights":
        refs = [
            r
            for p in points
            for r in p["source_refs"]
            if r["block_id"] in by_id and r["quote"] in by_id[r["block_id"]]["text"]
        ]
        if not refs:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="暂无可定位的课堂重点。请先检测重点，或明确选择文本块/完整清洗稿。",
            )
        ranges = {}
        for r in refs:
            b = by_id[r["block_id"]]
            qstart = b["text"].index(r["quote"])
            start, end = max(0, qstart - 400), min(len(b["text"]), qstart + len(r["quote"]) + 400)
            ranges.setdefault(r["block_id"], []).append((start, end))
        # Immediate bounded context supports pronouns without importing the whole lesson.
        for block_id in list(ranges):
            index = ids.index(block_id)
            if index > 0 and ids[index - 1] not in ranges:
                b = by_id[ids[index - 1]]
                ranges[b["id"]] = [(max(0, len(b["text"]) - 400), len(b["text"]))]
            if index + 1 < len(ids) and ids[index + 1] not in ranges:
                b = by_id[ids[index + 1]]
                ranges[b["id"]] = [(0, min(400, len(b["text"])))]
        signal_ids = sorted(
            p["id"] for p in points if any(r["block_id"] in ranges for r in p["source_refs"])
        )
    else:
        chosen = ids if mode == "full_clean" else selected_block_ids
        if (
            not isinstance(chosen, list)
            or not chosen
            or len(set(chosen)) != len(chosen)
            or any(i not in by_id for i in chosen)
        ):
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT, detail="请选择当前清洗稿中的有效文本块。"
            )
        ranges = {i: [(0, len(by_id[i]["text"]))] for i in chosen}
        signal_ids = []
    fragments = []
    for block_id in ids:
        merged = []
        for lo, hi in sorted(ranges.get(block_id, [])):
            if merged and lo <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
            else:
                merged.append((lo, hi))
        for lo, hi in merged:
            fragments.append(
                {
                    "block_id": block_id,
                    "start": lo,
                    "end": hi,
                    "text": by_id[block_id]["text"][lo:hi],
                }
            )
    projected = text if mode == "full_clean" else "\n\n".join(f["text"] for f in fragments)
    meta = {
        "schema_version": 1,
        "mode": mode,
        "lecture_id": lid,
        "raw_revision": lecture["raw_revision"],
        "clean_revision": clean_revision,
        "signal_ids": signal_ids,
        "signal_evidence": [
            {"signal_id": p["id"], "source_refs": p["source_refs"]}
            for p in points
            if p["id"] in signal_ids
        ],
        "signal_kinds": sorted({signal_kind(p) for p in points if p["id"] in signal_ids}),
        "source_blocks": fragments,
        "text_sha256": hashlib.sha256(projected.encode()).hexdigest(),
    }
    meta["signature"] = _hash(meta)
    return projected, meta


def is_current(sid, record):
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_publication
        return lesson_signal_publication.is_current(sid, record)
    if record.get("representation") != "cleaned_transcript" or not record.get("lecture_id"):
        return True
    try:
        state = lectures._read_state(sid)
        row = lectures._lecture_by_id((state or {}).get("lectures", []), record["lecture_id"])
        if row.get("raw_revision") != record.get("import_raw_revision") or row.get(
            "clean_revision"
        ) != record.get("import_clean_revision"):
            return False
        projection = record.get("lecture_projection")
        if projection:
            points = {
                p["id"]
                for p in current_points(
                    sid, record["lecture_id"], row["raw_revision"], row["clean_revision"]
                )
            }
            if any(pid not in points for pid in projection["signal_ids"]):
                return False
            # Compare source fragments; never map a stale block ID onto new text.
            clean = lectures.get_clean_record(sid, row["lecture_id"], row["clean_revision"])
            blocks = {b["id"]: b["text"] for b in lectures.detection_blocks(clean)}
            return all(
                blocks.get(f["block_id"], "")[f["start"] : f["end"]] == f["text"]
                for f in projection["source_blocks"]
            )
        return True
    except (WorkbenchError, KeyError, TypeError):
        return False


def choices(sid, records=None):
    """Read-only lesson choices based on a registered, hash-verified transcript pair."""
    records = material_catalog.effective_materials(sid)[0] if records is None else records
    by_id = {r["material_id"]: r for r in records if not r.get("deleted")}
    attached = set()
    result = []
    for record in by_id.values():
        if record.get("representation") != "lecture_signals":
            continue
        from deeptutor.subjects import lesson_signal_publication
        publication = lesson_signal_publication.get_publication(sid, record["lesson_id"])
        active = publication.get("active_publication") or {}
        ready = lesson_signal_publication.is_current(sid, record)
        status = active.get("status") or "stale"
        mid = record["material_id"]
        attached.add(mid)
        result.append({
            "id": "lesson_signals:" + record["lesson_id"],
            "logical_id": "lesson_signals:" + record["lesson_id"], "kind": "lesson_signals",
            "lesson_id": record["lesson_id"],
            "title": record.get("display_name") or record["filename"],
            "material_ids": [mid], "member_material_ids": [mid],
            "build_material_id": mid if ready else None, "ready": ready,
            "reason": None if ready else ("lesson_signals_empty" if status == "empty" else "lesson_signals_stale"),
            "publication_status": status, "coverage": active.get("coverage"),
            "source_digest": active.get("snapshot_hash"),
            "requires_partial_ack": bool(ready and status == "partial"),
        })
    for source in lectures.list_sources(sid):
        filename = source["file_name"]
        transcript = next(
            (
                r
                for r in by_id.values()
                if r.get("representation") == "raw_transcript"
                and r["filename"] == filename + ".transcript.txt"
                and r["sha256"] == source.get("raw_sha256")
            ),
            None,
        )
        if not transcript:
            # Legacy text sources may already name their own transcript file.
            transcript = next(
                (
                    r
                    for r in by_id.values()
                    if r.get("representation") == "raw_transcript"
                    and r["filename"] == filename
                    and r["sha256"] == source.get("raw_sha256")
                ),
                None,
            )
        if not transcript or not source.get("available") or transcript["material_id"] in attached:
            continue
        pair = [transcript["material_id"]]
        audio_name = filename.removesuffix(".transcript.txt")
        audio = next(
            (
                r
                for r in by_id.values()
                if r.get("representation") == "recording" and r["filename"] == audio_name
            ),
            None,
        )
        if audio and source.get("origin") == "asr":
            from deeptutor.services.asr import job_store

            manifest = job_store.read_manifest(sid, source["asr_job_id"])
            audio_proof = manifest["files"][source["file_index"]]
            if audio["sha256"] != audio_proof.get("sha256"):
                audio = None
        if audio:
            pair.append(audio["material_id"])
        lid = source.get("registered_lecture_id")
        imported = lectures.find_import_material(sid, lid) if lid else None
        ready = bool(imported and is_current(sid, imported))
        if imported:
            pair.append(imported["material_id"])
        attached.update(pair)
        result.append(
            {
                "id": "lecture:" + source["source_id"],
                "title": source["title"],
                "lecture_id": lid,
                "material_ids": pair,
                "build_material_id": imported["material_id"] if ready else None,
                "ready": ready,
                "reason": None if ready else "lecture_projection_required",
                "warning": "full_lecture_may_overlap_lesson_signals" if imported else None,
            }
        )
    for r in by_id.values():
        if r["material_id"] not in attached:
            result.append(
                {
                    "id": r["material_id"],
                    "title": r["filename"],
                    "material_ids": [r["material_id"]],
                    "build_material_id": r["material_id"]
                    if r.get("representation") not in ("recording", "raw_transcript")
                    else None,
                    "ready": r.get("representation") not in ("recording", "raw_transcript"),
                    "reason": "lecture_projection_required"
                    if r.get("representation") in ("recording", "raw_transcript")
                    else None,
                }
            )
    # DL-03: a paired source is represented by one logical option, never as
    # one selectable physical file per format.  Lesson-signal and lecture
    # choices above keep their DL-02 semantics unchanged.
    from deeptutor.subjects import document_pairs

    paired = document_pairs.paired_material_ids(sid)
    hidden = paired | {r["material_id"] for r in records if r.get("derivation_kind") == "paired_fusion"}
    if hidden:
        result = [
            row
            for row in result
            if row.get("lecture_id")
            or row.get("kind") == "lesson_signals"
            or not any(mid in hidden for mid in row.get("material_ids") or [])
        ]
        result.extend(document_pairs.index_choices(sid, records))
    return result


def resolve_selection(sid, ids, records, *, allow_partial_material_ids=()):
    mapping = {}
    for choice in choices(sid, records):
        for mid in choice["material_ids"]:
            mapping[mid] = choice
        for logical_id in (choice.get("id"), choice.get("logical_id")):
            if isinstance(logical_id, str) and logical_id:
                mapping[logical_id] = choice
    out = []
    for mid in ids:
        choice = mapping.get(mid)
        if not choice or not choice["ready"]:
            raise WorkbenchError(
                WorkbenchCode.INVALID_INPUT,
                detail="录音及原转写需先在课堂录音中保存可索引的讲义；不会按两个失败文件处理。",
            )
        target = choice["build_material_id"]
        if choice.get("requires_partial_ack") and target not in allow_partial_material_ids:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT,
                                 detail=("融合正文仍有待核对的内容，请确认仅索引已采用部分。" if choice.get("kind") == "document_pair"
                                         else "此课堂资料只覆盖部分录音，请先确认允许使用部分内容建立索引。"))
        if target not in out:
            out.append(target)
    return sorted(out)


def require_signal_indexable(sid, records, *, material_ids=None, allow_partial_material_ids=()):
    """Guard legacy/direct build paths as well as the new selection dialog."""
    from deeptutor.subjects import lesson_signal_publication
    allowed = set(allow_partial_material_ids or ())
    selected = set(material_ids) if material_ids is not None else None
    for record in records:
        if record.get("derivation_kind") == "paired_fusion" and not record.get("deleted"):
            if selected is not None and record["material_id"] not in selected:
                continue
            from deeptutor.subjects import document_fusion_publication
            publication = document_fusion_publication.active_publication(sid, str(record.get("document_id") or ""))
            if publication and publication.get("status") == "partial" and record["material_id"] not in allowed:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT,
                    detail="统一正文只包含部分已核对内容，请先确认允许使用部分内容建立索引。")
            continue
        if record.get("representation") != "lecture_signals" or record.get("deleted"):
            continue
        if selected is not None and record["material_id"] not in selected:
            continue
        view = lesson_signal_publication.material_view(sid, record)
        if not lesson_signal_publication.is_current(sid, record):
            raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED,
                                 detail="课堂重点已过期或没有可索引内容，请重新提取或调整资料选择。")
        if view["partial"] and record["material_id"] not in allowed:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT,
                                 detail="请在建立索引窗口确认允许使用这份课堂资料的部分内容。")


def study_signals(sid, source, concepts):
    """Reuse detected literal evidence; never ask a second model to strengthen it."""
    from deeptutor.subjects import source_anchors
    from deeptutor.subjects.lesson_signal_indexing import grounded_concept_names

    record = source["record"]
    if record.get("representation") == "lecture_signals":
        from deeptutor.subjects import lesson_signal_indexing
        return lesson_signal_indexing.study_signals(sid, source, concepts)
    projection = record.get("lecture_projection")
    if not projection:
        return None
    selected = set(projection["signal_ids"])
    points = [
        p
        for p in current_points(
            sid,
            record["lecture_id"],
            record["import_raw_revision"],
            record["import_clean_revision"],
        )
        if not selected or p["id"] in selected
    ]
    out = []
    claims = {
        "explicit_exam": "required",
        "emphasis": "emphasized",
        "excluded_exam": "excluded",
        "possible_exam": "uncertain",
        "past_exam_recollection": "uncertain",
    }
    for point in points:
        kind = signal_kind(point)
        for ref in point["source_refs"]:
            block = next((b for b in source.get("blocks") or [] if ref["quote"] in b["text"]), None)
            if block is None:
                continue
            anchor = source_anchors.build_anchor(sid, record, block, ref["quote"])
            out.append(
                {
                    "claim": claims[kind],
                    "signal_kind": kind,
                    "quote": ref["quote"],
                    "term": None,
                    "exam_year": None,
                    "speaker_verified": False,
                    "source_refs": [anchor],
                    "review_state": "proposed",
                    "validity": "current",
                    "source_status": "located",
                    "concept_names": grounded_concept_names(concepts, anchor),
                }
            )
    return out


def _unchanged_block(sid, lid, old_raw, old_clean, block_id, *, cache=None):
    """Map unique whole blocks once per read, retaining pronoun context."""
    from collections import Counter
    import re

    from deeptutor.subjects import lecture_cleaning

    cache = {} if cache is None else cache
    key = (sid, lid, old_raw, old_clean)
    if key in cache:
        return cache[key].get(block_id)
    row = lectures._lecture_by_id((lectures._read_state(sid) or {}).get("lectures", []), lid)
    if old_clean:
        old = lectures.get_clean_record(sid, lid, old_clean)
        old_blocks = lectures.detection_blocks(old)
        if not old.get("user_edited"):
            selected = set(old.get("selected_block_ids") or [])
            old_blocks = [b for b in old_blocks if b["id"] in selected]
    else:
        if old_raw != row["raw_revision"]:
            return None
        old = {}
        old_blocks = lecture_cleaning.build_blocks(lectures.read_raw(sid, row), old_raw)
    if row.get("clean_revision"):
        new = lectures.get_clean_record(sid, lid, row["clean_revision"])
        new_blocks = lectures.detection_blocks(new)
        if not new.get("user_edited"):
            selected = set(new.get("selected_block_ids") or [])
            new_blocks = [b for b in new_blocks if b["id"] in selected]
    else:
        if old.get("user_edited"):
            return None
        new_blocks = lecture_cleaning.build_blocks(lectures.read_raw(sid, row), row["raw_revision"])
    if old_raw == row["raw_revision"] and (old_clean or "") == (row.get("clean_revision") or ""):
        cache[key] = {b["id"]: b for b in old_blocks}
        return cache[key].get(block_id)
    old_counts = Counter(b["text"] for b in old_blocks)
    new_index = {}
    for index, block in enumerate(new_blocks):
        new_index.setdefault(block["text"], []).append((index, block))
    mapped = {}
    for old_index, previous in enumerate(old_blocks):
        matches = new_index.get(previous["text"], [])
        if len(matches) != 1 or old_counts[previous["text"]] != 1:
            continue
        index, found = matches[0]
        if re.search(r"这个|这里|这道|此处|\bthis\b|\bthat\b", previous["text"], re.I):
            if (
                old_index == 0
                or index == 0
                or old_blocks[old_index - 1]["text"] != new_blocks[index - 1]["text"]
            ):
                continue
        mapped[previous["id"]] = found
    cache[key] = mapped
    return mapped.get(block_id)


def ref_is_current(sid, ref, *, cache=None):
    try:
        block = _unchanged_block(
            sid,
            ref["lecture_id"],
            ref["raw_revision"],
            ref.get("clean_revision") or "",
            ref["block_id"],
            cache=cache,
        )
        return bool(block and ref["quote"] in block["text"])
    except (WorkbenchError, KeyError, TypeError):
        return False


def surviving_fragments(sid, record):
    projection = record.get("lecture_projection")
    if not projection:
        return []
    out = []
    cache = {}
    point_ids = {p["id"] for p in exam_points.load(sid)}
    revoked = set(projection["signal_ids"]) - point_ids
    revoked_blocks = set()
    if revoked:
        evidence = projection.get("signal_evidence")
        if not evidence:
            return []
        live_blocks = {
            ref["block_id"]
            for signal in evidence
            if signal["signal_id"] not in revoked
            for ref in signal["source_refs"]
        }
        revoked_blocks = {
            ref["block_id"]
            for signal in evidence
            if signal["signal_id"] in revoked
            for ref in signal["source_refs"]
        } - live_blocks
    for fragment in projection["source_blocks"]:
        if fragment["block_id"] in revoked_blocks:
            continue
        try:
            block = _unchanged_block(
                sid,
                record["lecture_id"],
                record["import_raw_revision"],
                record["import_clean_revision"],
                fragment["block_id"],
                cache=cache,
            )
            if block and block["text"][fragment["start"] : fragment["end"]] == fragment["text"]:
                out.append(fragment["text"])
        except (WorkbenchError, KeyError, TypeError):
            continue
    return out if not revoked or len(revoked) < len(projection["signal_ids"]) else []


def text_is_current(sid, record, text):
    if is_current(sid, record):
        return True
    fragments = surviving_fragments(sid, record)
    # Index chunks may join approved paragraphs, but never mix a changed paragraph in.
    return bool(text.strip()) and all(
        any(piece in fragment for fragment in fragments)
        for piece in text.split("\n\n")
        if piece.strip()
    )
