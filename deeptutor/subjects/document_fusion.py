"""Conservative DL-04 fusion candidates and per-segment adoption.

Candidates are derived only from the current, confirmed alignment and the
read-only source views.  No parser, renderer, model or index is invoked.
"""

from __future__ import annotations

import copy
import base64
import hashlib
import json
import re
import zlib
from contextlib import contextmanager
from typing import Any, Mapping, Sequence

from deeptutor.subjects import (
    document_candidate_quality,
    document_content_inventory,
    document_pair_sources,
    document_pairs,
    document_quality_contracts as quality_contracts,
    json_store,
    store,
    subject_operations,
)
from deeptutor.subjects import document_fusion_contracts as contracts
from deeptutor.subjects.workbench_contracts import new_revision, require_revision, require_uuid4, utc_now
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

STATE_NAME = contracts.STATE_NAME


def state_path(subject_id: str):
    return store.subject_data_path(subject_id, STATE_NAME)


def _error(code: WorkbenchCode, detail: str = "") -> WorkbenchError:
    return WorkbenchError(code, detail=detail)


def _empty() -> dict:
    return {"schema_version": contracts.SCHEMA_VERSION, "revision": "dfus_empty", "documents": {}}


def _document_empty(document_id: str) -> dict:
    return {
        "document_id": document_id,
        "revision": "dfrev_empty",
        "document_revision": None,
        "alignment_revision": None,
        "source_set_digest": None,
        "content_digest": None,
        "candidate_digest": None,
        "generated_at": None,
        "algorithm_version": contracts.FUSION_ALGORITHM_VERSION,
        "units": [],
        "summary": {},
        "active_publication_id": None,
        "publications": {},
        "publication_requests": {},
        "requests": {},
        "quality_imports": {},
        "quality_confirmations": {},
        "selection_events": [],
    }


def _validate_document(raw: Any) -> dict:
    if not isinstance(raw, Mapping):
        raise _error(WorkbenchCode.STORAGE_ERROR, detail="fusion document is invalid")
    return {
        "document_id": str(raw.get("document_id") or ""),
        "revision": str(raw.get("revision") or "dfrev_empty"),
        "document_revision": str(raw.get("document_revision") or "") or None,
        "alignment_revision": str(raw.get("alignment_revision") or "") or None,
        "source_set_digest": str(raw.get("source_set_digest") or "") or None,
        "content_digest": str(raw.get("content_digest") or "") or None,
        "candidate_digest": str(raw.get("candidate_digest") or "") or None,
        "generated_at": raw.get("generated_at"),
        "algorithm_version": str(raw.get("algorithm_version") or contracts.FUSION_ALGORITHM_VERSION),
        "units": [contracts.unit(row, order=index) for index, row in enumerate(raw.get("units") or [])],
        "summary": dict(raw.get("summary") or {}),
        "active_publication_id": str(raw.get("active_publication_id") or "") or None,
        "publications": {str(k): dict(v) for k, v in (raw.get("publications") or {}).items() if isinstance(v, Mapping)},
        "publication_requests": {str(k): dict(v) for k, v in (raw.get("publication_requests") or {}).items() if isinstance(v, Mapping)},
        "requests": {str(k): dict(v) for k, v in (raw.get("requests") or {}).items() if isinstance(v, Mapping)},
        "quality_imports": {str(k): dict(v) for k, v in (raw.get("quality_imports") or {}).items() if isinstance(v, Mapping)},
        "quality_confirmations": {str(k): dict(v) for k, v in (raw.get("quality_confirmations") or {}).items() if isinstance(v, Mapping)},
        "previous_choices": list(raw.get("previous_choices") or []),
        "selection_events": [dict(v) for v in raw.get("selection_events") or [] if isinstance(v, Mapping)],
    }


def read_state(subject_id: str) -> dict:
    path = state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return _empty()
    payload = json_store._strict_loads(text, source=path)
    if not isinstance(payload, Mapping) or payload.get("schema_version") != contracts.SCHEMA_VERSION:
        raise _error(WorkbenchCode.STORAGE_ERROR, detail="fusion state version is invalid")
    docs = payload.get("documents")
    if not isinstance(docs, Mapping):
        raise _error(WorkbenchCode.STORAGE_ERROR, detail="fusion documents are invalid")
    return {
        "schema_version": contracts.SCHEMA_VERSION,
        "revision": str(payload.get("revision") or "dfus_empty"),
        "documents": {str(k): _validate_document(v) for k, v in docs.items()},
    }


@contextmanager
def _transaction(subject_id: str):
    with subject_operations.acquire_activity(subject_id, kind="document-fusion"):
        if store.get_subject(subject_id) is None:
            raise store.SubjectNotFoundError(subject_id)
        with json_store.json_transaction(store.subject_dir(subject_id)):
            yield


def _document(state: Mapping[str, Any], document_id: str) -> dict:
    row = (state.get("documents") or {}).get(document_id)
    return copy.deepcopy(row) if isinstance(row, Mapping) else _document_empty(document_id)


def _prior(state: Mapping[str, Any], document_id: str, request_id: str, digest: str) -> dict | None:
    row = ((state.get("documents") or {}).get(document_id) or {}).get("requests", {}).get(request_id)
    if not isinstance(row, Mapping):
        return None
    if row.get("digest") != digest:
        raise _error(WorkbenchCode.IDEMPOTENCY_CONFLICT)
    if "result_zlib" in row:
        try:
            decoder = zlib.decompressobj()
            raw = decoder.decompress(base64.b64decode(row["result_zlib"], validate=True), 16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024 or not decoder.eof or decoder.unused_data:
                raise ValueError("invalid receipt length")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("invalid receipt")
            return result
        except Exception as exc:
            raise _error(WorkbenchCode.STORAGE_ERROR, "融合操作回执损坏，未重做已有操作。") from exc
    return copy.deepcopy(row.get("result")) if isinstance(row.get("result"), Mapping) else None


def _remember(doc: dict, request_id: str, digest: str, result: Mapping[str, Any]) -> None:
    requests = doc.setdefault("requests", {})
    requests[request_id] = {"digest": digest, "result": copy.deepcopy(dict(result)), "at": utc_now()}
    # Full candidate lists are repeated in every idempotency receipt. Real
    # 100-page documents otherwise grow by tens of MB during individual edits.
    # Compact only on a write; keep exact replay and legacy receipt support.
    for row in requests.values():
        if isinstance(row.get("result"), Mapping):
            raw = json.dumps(row["result"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(raw) <= 16 * 1024 * 1024:
                row["result_zlib"] = base64.b64encode(zlib.compress(raw)).decode("ascii")
                del row["result"]
    if len(requests) > 300:
        for key, _value in sorted(requests.items(), key=lambda item: str(item[1].get("at") or ""))[: len(requests) - 300]:
            requests.pop(key, None)


def _write(subject_id: str, state: dict, document: dict, *, request_id: str, digest: str, result: dict) -> dict:
    document["revision"] = new_revision("dfrev_", {"previous": document.get("revision"), "digest": digest, "result": result})
    state.setdefault("documents", {})[document["document_id"]] = document
    state["revision"] = new_revision("dfus_", state.get("documents"))
    result = {**result, "fusion_revision": document["revision"],
              "document_revision": document.get("document_revision") or result.get("document_revision"),
              "collection_revision": state["revision"]}
    _remember(document, request_id, digest, result)
    state["documents"][document["document_id"]] = document
    json_store.atomic_write_object(state_path(subject_id), state)
    return result


def _source_units(source_views: Mapping[str, Any]) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for view in (source_views.get("sources") or {}).values():
        for unit in view.get("units") or []:
            out[(str(unit["variant_id"]), str(unit["unit_id"]))] = dict(unit)
    return out


def _unit_text(unit: Mapping[str, Any]) -> str:
    return str(
        unit.get("adopted_text")
        or unit.get("text")
        or unit.get("structural_text")
        or unit.get("candidate_text")
        or ""
    ).strip()


def _ref(unit: Mapping[str, Any], *, bbox=None, region_order: int = 0) -> dict:
    return contracts.source_ref({
        "variant_id": unit.get("variant_id"),
        "material_id": unit.get("material_id"),
        "material_revision": unit.get("material_revision"),
        "source_sha256": unit.get("source_sha256"),
        "unit_id": unit.get("unit_id"),
        "physical_number": unit.get("physical_number"),
        "unit_kind": unit.get("unit_kind"),
        "bbox": bbox,
        "region_order": region_order,
    })


def _category(left: str, right: str) -> tuple[str, bool, str]:
    a, b = contracts.normalized(left), contracts.normalized(right)
    if not a or not b:
        return "missing", True, "一侧没有可用的识别文字。"
    if "[UNREADABLE]" in (a + b) or re.search(r"[�\ufffd]|[\ue000-\uf8ff]", a + b):
        return "garbled", True, "文字含无法识别的字符，请核对原图。"
    condition_a = re.findall(r"≤|≥|<|>|≠|不|没有|\bnot\b|\bexcept\b|且|或|并且|或者", a)
    condition_b = re.findall(r"≤|≥|<|>|≠|不|没有|\bnot\b|\bexcept\b|且|或|并且|或者", b)
    if condition_a != condition_b:
        return "condition", True, "条件、比较符号或否定表述不同。"
    math_a = re.findall(r"[_^]|\\frac|√|π|±|[²³⁴]|[A-Z][a-z]?\d", a)
    math_b = re.findall(r"[_^]|\\frac|√|π|±|[²³⁴]|[A-Z][a-z]?\d", b)
    sign_a = re.findall(r"[-+](?=[A-Za-z])", a)
    sign_b = re.findall(r"[-+](?=[A-Za-z])", b)
    if math_a != math_b or sign_a != sign_b or (
        a != b and re.search(r"[_^²³⁴]|\\frac|√|π|±|[A-Z][a-z]?\d", a + b)
    ):
        return "math", True, "公式结构或符号不同。"
    unit_a = set(re.findall(r"(?:kg|g|mol|m/s|km|cm|mm|°C|K|Pa|J|W|V|A|Hz|元|年|月|日|小时|分钟)", a))
    unit_b = set(re.findall(r"(?:kg|g|mol|m/s|km|cm|mm|°C|K|Pa|J|W|V|A|Hz|元|年|月|日|小时|分钟)", b))
    if unit_a != unit_b:
        return "unit", True, "单位或日期表述不同。"
    numbers_a = re.findall(r"[-+]?\d+(?:\.\d+)?", a)
    numbers_b = re.findall(r"[-+]?\d+(?:\.\d+)?", b)
    if numbers_a != numbers_b:
        return "number", True, "数值不同。"
    return "formatting", False, "两侧文字不同，无法确认只是排版差异。"


def _candidates(
    segment_sources: list[Mapping[str, Any]],
    *,
    document_id: str,
    logical_unit_id: str,
    segment_id: str,
    source_by_key: Mapping[tuple[str, str], dict],
    inventories: Mapping[tuple[str, str], dict] | None = None,
) -> list[dict]:
    by_variant: dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]] = {}
    for ref in segment_sources:
        unit = source_by_key.get((str(ref["variant_id"]), str(ref["unit_id"])))
        if unit is None:
            continue
        by_variant.setdefault(str(ref["variant_id"]), []).append((ref, unit))
    out = []
    for variant_id, rows in by_variant.items():
        # Full-page OCR must never be labelled as the text of a smaller crop.
        texts = [_region_text(ref, unit) for ref, unit in rows]
        text = "\n\n".join(value for value in texts if value)
        if not text:
            # No recognized text is source absence, not a fabricated candidate.
            continue
        refs = [row[0] for row in rows]
        method = "source_structure"
        if rows:
            method = "structural_text" if all(not row[1].get("text") for row in rows) else "adopted_text"
        unit_inventories = [inventories.get((str(ref["variant_id"]), str(ref["unit_id"])))
                            for ref, _unit in rows] if inventories else []
        unit_inventories = [row for row in unit_inventories if isinstance(row, Mapping)]
        if unit_inventories:
            aggregate = {
                "scope_state": "complete" if all(row.get("scope_state") == "complete" for row in unit_inventories)
                else "unknown" if all(row.get("scope_state") == "unknown" for row in unit_inventories)
                else "partial",
                "units": unit_inventories,
                "regions": [region for row in unit_inventories for region in row.get("regions") or []],
                "region_texts": {key: value for row in unit_inventories
                                 for key, value in (row.get("region_texts") or {}).items()},
                "inventory_digest": quality_contracts.digest("candidate-source-inventory", unit_inventories),
            }
            assessment = document_candidate_quality.assess(
                candidate_id="", text=text, inventory=aggregate, source_refs=refs,
            )
        else:
            assessment = quality_contracts.legacy_assessment()
        out.append(contracts.candidate({
            "document_id": document_id,
            "variant_id": variant_id,
            "method": method,
            "source_unit_refs": refs,
            "source_signature": contracts.digest("fusion-source", [
                {"ref": ref, "parse_signature": unit.get("parse_signature"),
                 "text_signature": unit.get("text_signature"), "text_revision": unit.get("text_revision")}
                for ref, unit in rows]),
            "text": text,
            "quality_flags": sorted({str((row[1].get("quality_status") or "")) for row in rows if row[1].get("quality_status")}),
            "quality_assessment": assessment,
            "baseline_revision": str(rows[0][1].get("text_revision") or ""),
        }, segment_id=segment_id, logical_unit_id=logical_unit_id))
    return document_candidate_quality.apply_shortfall(out)


def _region_text(ref: Mapping[str, Any], unit: Mapping[str, Any]) -> str:
    bbox = ref.get("bbox")
    if not bbox:
        return _unit_text(unit)
    # Only explicitly located blocks qualify. Missing geometry requires visual
    # reading/user review, never repeating the whole page for each subregion.
    selected = []
    for block in unit.get("regional_blocks") or []:
        box = block.get("bbox")
        if (isinstance(box, (list, tuple)) and len(box) == 4
                and bbox[0] <= box[0] and bbox[1] <= box[1]
                and box[2] <= bbox[2] and box[3] <= bbox[3]):
            selected.append(str(block.get("text") or ""))
    return "\n".join(selected).strip()


def _segments_for_unit(
    unit: Mapping[str, Any],
    *,
    document_id: str,
    source_by_key: Mapping[tuple[str, str], dict],
    source_views: Mapping[str, Any],
    inventories: Mapping[tuple[str, str], dict] | None = None,
) -> list[dict]:
    relation = str(unit.get("relation") or "unmatched")
    alignment_status = str(unit.get("status") or "proposed")
    source_rows = [dict(row) for row in unit.get("sources") or []]
    sources = []
    for row in source_rows:
        source = source_by_key.get((str(row.get("variant_id")), str(row.get("unit_id"))))
        if source is None:
            continue
        sources.append(_ref(source, bbox=row.get("bbox")))
    links = [dict(row) for row in unit.get("region_links") or []]
    eligible = alignment_status == "confirmed" and relation != "unmatched"
    segment_specs: list[tuple[list[dict], str, dict | None]] = []
    if relation in {"one_to_one", "unmatched"} and len(sources) >= 1:
        segment_specs.append((sources, "unmatched" if relation == "unmatched" else "cross_format", None))
    elif links:
        for order, link in enumerate(links):
            pdf = source_by_key.get((str(link.get("pdf_unit_id") and sources[0]["variant_id"]), str(link.get("pdf_unit_id"))))
            pptx = source_by_key.get((str(link.get("pptx_unit_id") and sources[-1]["variant_id"]), str(link.get("pptx_unit_id"))))
            # Variant ids are normally one PDF and one PPTX; fall back to a
            # kind lookup when the order is reversed.
            if pdf is None:
                pdf = next((row for row in source_by_key.values() if row.get("unit_id") == link.get("pdf_unit_id")), None)
            if pptx is None:
                pptx = next((row for row in source_by_key.values() if row.get("unit_id") == link.get("pptx_unit_id")), None)
            if pdf is None or pptx is None:
                continue
            segment_specs.append(([
                _ref(pdf, bbox=link.get("pdf_bbox"), region_order=order),
                _ref(pptx, bbox=None, region_order=order),
            ], "region", link))
    else:
        segment_specs.append((sources, "unmatched" if relation == "unmatched" else "cross_format", None))
    out = []
    for order, (segment_sources, kind, link) in enumerate(segment_specs):
        segment_id = "fs_" + contracts.digest("fusion-segment", {
            "document_id": document_id,
            "logical_unit_id": unit.get("logical_unit_id"),
            "order": order,
            "sources": segment_sources,
        })[:24]
        candidates = _candidates(segment_sources, document_id=document_id,
                                 logical_unit_id=str(unit.get("logical_unit_id")), segment_id=segment_id,
                                 source_by_key=source_by_key, inventories=inventories)
        conflicts = []
        selection = None
        if not eligible:
            conflicts.append(contracts.conflict({
                "logical_unit_id": unit.get("logical_unit_id"),
                "segment_id": segment_id,
                "candidate_ids": [row["candidate_id"] for row in candidates],
                "category": "alignment",
                "critical": True,
                "reason": "对齐尚未确认或这是未匹配页，不能作为跨格式融合依据。",
                "state": "unresolved",
            }))
        elif len(candidates) < 2:
            conflicts.append(contracts.conflict({
                "logical_unit_id": unit.get("logical_unit_id"),
                "segment_id": segment_id,
                "candidate_ids": [row["candidate_id"] for row in candidates],
                "category": "missing",
                "critical": True,
                "reason": "只有一侧存在可用正文，不能自动补写另一侧。",
                "state": "unresolved",
            }))
        else:
            left, right = candidates[0], candidates[1]
            layout_sensitive = any(
                region.get("kind") in {"code", "table"}
                for ref in segment_sources
                for region in ((inventories or {}).get(
                    (str(ref["variant_id"]), str(ref["unit_id"])), {}).get("regions") or [])
            )
            quality_gaps = [row for row in candidates
                            if not quality_contracts.is_clear(row.get("quality_assessment"))]
            suspect = any(re.search(r"[�\ufffd]|[\ue000-\uf8ff]|\[UNREADABLE\]", row["text"])
                          or any(flag in {"needs_review", "failed", "garbled", "suspicious"}
                                 for flag in row.get("quality_flags") or []) for row in (left, right))
            if quality_gaps:
                conflicts.append(contracts.conflict({"logical_unit_id": unit.get("logical_unit_id"),
                    "segment_id": segment_id,
                    "candidate_ids": [row["candidate_id"] for row in candidates],
                    "category": "coverage_gap", "critical": True,
                    "reason": "候选没有通过内容清单覆盖检查；两源一致或模型判断不能替代缺漏证据。",
                    "state": "unresolved"}))
            elif suspect:
                conflicts.append(contracts.conflict({"logical_unit_id": unit.get("logical_unit_id"),
                    "segment_id": segment_id, "candidate_ids": [left["candidate_id"], right["candidate_id"]],
                    "category": "garbled", "critical": True,
                    "reason": "来源中仍有无法识别的文字或质量警告，请对照原图核对。", "state": "unresolved"}))
            elif (left["text"] == right["text"] if layout_sensitive
                  else contracts.normalized(left["text"]) == contracts.normalized(right["text"])):
                # Two sources agreeing is not human verification; it is only
                # an exact textual agreement that permits a conservative pick.
                preferred = candidates[0]
                selection = contracts.selection({
                    "text": preferred["text"],
                    "decision": "equivalent",
                    "decision_basis": "identical_normalized_text",
                    "source_candidate_ids": [left["candidate_id"], right["candidate_id"]],
                    "source_regions": segment_sources,
                    "user_confirmed": False,
                }, segment_id=segment_id)
            elif not layout_sensitive and contracts.formatting_equivalent(left["text"], right["text"]):
                preferred = max(candidates, key=lambda row: len(row["text"]))
                conflicts.append(contracts.conflict({
                    "logical_unit_id": unit.get("logical_unit_id"),
                    "segment_id": segment_id,
                    "candidate_ids": [left["candidate_id"], right["candidate_id"]],
                    "category": "formatting",
                    "critical": False,
                    "reason": "仅空白或透明 LaTeX 分隔符不同。",
                    "state": "resolved",
                    "selected_candidate_ids": [preferred["candidate_id"]],
                }))
                selection = contracts.selection({
                    "text": preferred["text"],
                    "decision": "equivalent",
                    "decision_basis": "lossless_formatting_whitelist",
                    "source_candidate_ids": [left["candidate_id"], right["candidate_id"]],
                    "source_regions": segment_sources,
                    "user_confirmed": False,
                }, segment_id=segment_id)
            else:
                category, critical, reason = _category(left["text"], right["text"])
                conflicts.append(contracts.conflict({
                    "logical_unit_id": unit.get("logical_unit_id"),
                    "segment_id": segment_id,
                    "candidate_ids": [left["candidate_id"], right["candidate_id"]],
                    "category": category,
                    "critical": bool(critical),
                    "reason": reason,
                    "state": "unresolved",
                }))
        if selection is not None:
            # A selected candidate is a segment decision, but the conflict is
            # still retained for audit unless explicitly resolved.
            pass
        out.append(contracts.segment({
            "segment_id": segment_id,
            "relation": relation,
            "status": alignment_status,
            "sources": segment_sources,
            "region_links": [link] if link else [],
            "candidates": candidates,
            "conflicts": conflicts,
            "selection": selection,
            "pending_reason": "" if selection else ("alignment_not_confirmed" if not eligible else "needs_review"),
        }, logical_unit_id=str(unit.get("logical_unit_id")), order=order))
    return out


def build_candidates(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    expected_fusion_revision: str | None = None,
) -> dict:
    request_id = require_uuid4(request_id)
    expected_revision = require_revision(expected_revision)
    digest_payload = {
        "document_id": document_id,
        "document_revision": expected_document_revision,
        "alignment_revision": expected_alignment_revision,
    }
    digest = contracts.digest("fusion-build-command", digest_payload)
    pair_state = document_pairs.read_state(subject_id)
    if pair_state["revision"] != expected_revision:
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    document = document_pairs._find_any(pair_state, document_id)
    if document is None or document.get("dissolved_at"):
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    alignment = document.get("alignment") or {}
    if not alignment:
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY, detail="请先生成并确认页面/区域对齐。")
    if str(alignment.get("revision") or "") != str(expected_alignment_revision):
        raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    view = document_pairs.document_view(subject_id, document, state=pair_state)
    if view["alignment"].get("stale"):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE, detail="来源或对齐已变化，请重新确认对齐。")
    if view["relationship"] != "same_content":
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY, detail="不同修订版只能对照，不能进入统一正文融合。")
    source_views = document_pair_sources.pair_source_views(subject_id, document, for_alignment=True)
    if not source_views.get("source_set_digest") or not all(
        (source_views.get("sources") or {}).get(fmt, {}).get("available") for fmt in ("pdf", "pptx")
    ):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY, detail="两来源尚未完整可读，不能生成融合候选。")
    source_by_key = _source_units(source_views)
    inventories = {}
    for key, source_unit in source_by_key.items():
        regions = source_unit.get("source_regions") or []
        region_texts = source_unit.get("region_texts") or {}
        pairs = []
        for region_row in regions:
            if isinstance(region_row, Mapping):
                pairs.append((region_row, str(region_texts.get(region_row.get("region_id")) or "")))
        inventories[key] = document_content_inventory.unit_inventory(
            source_unit, source_regions=pairs,
            structural_text=str(source_unit.get("structural_text") or source_unit.get("text") or ""),
            facts=source_unit.get("source_facts") or {},
        )
    units = []
    for index, raw_unit in enumerate(alignment.get("units") or []):
        segments = _segments_for_unit(
            raw_unit,
            document_id=document_id,
            source_by_key=source_by_key,
            source_views=source_views,
            inventories=inventories,
        )
        units.append(contracts.unit({
            "logical_unit_id": raw_unit["logical_unit_id"],
            "unit_order": raw_unit.get("unit_order", index),
            "relation": raw_unit.get("relation"),
            "alignment_status": raw_unit.get("status"),
            "eligible": raw_unit.get("status") == "confirmed" and raw_unit.get("relation") != "unmatched",
            "coverage": "selected" if any(seg.get("selection") for seg in segments) else "pending",
            "segments": segments,
            "region_links": raw_unit.get("region_links") or [],
        }, order=index))
    from deeptutor.subjects import document_fusion_readings
    document_fusion_readings.append_readings(subject_id, document, units, inventories=inventories)
    units.sort(key=lambda row: (int(row["unit_order"]), row["logical_unit_id"]))
    summary = contracts.public_projection(units)
    candidate_digest = contracts.digest("fusion-candidates", units)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _prior(state, document_id, request_id, digest)
        if prior is not None:
            return prior
        # Re-read inside the write lock; no stale write can pass.
        current_pair = document_pairs.read_state(subject_id)
        if current_pair["revision"] != expected_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        current_doc = document_pairs._find_any(current_pair, document_id)
        if current_doc is None or str(current_doc.get("revision") or "") != str(expected_document_revision):
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        current_alignment = current_doc.get("alignment") or {}
        if str(current_alignment.get("revision") or "") != str(expected_alignment_revision):
            raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        if str(document_pairs._stored_source_digest(subject_id, current_doc) or "") != str(
            source_views.get("source_set_digest") or ""
        ):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
        old = _document(state, document_id)
        if old.get("candidate_digest") and old.get("revision") != expected_fusion_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT, detail="核对草稿已变化，请刷新后再生成建议。")
        old_segments = {seg["segment_id"]: seg for unit in old.get("units", []) for seg in unit["segments"]
                        if seg.get("selection") and seg["selection"].get("user_confirmed")}
        last_event = {event.get("segment_id"): event.get("event") for event in old.get("selection_events") or []
                      if event.get("event") in {"selection_selected", "selection_revoked"}}
        carried_ids = set()
        archived = list(old.get("previous_choices", []))
        restored = set()
        for unit in units:
            for segment in unit["segments"]:
                prev = old_segments.get(segment["segment_id"])
                if not prev:
                    if last_event.get(segment["segment_id"]) == "selection_revoked":
                        segment["selection"] = None
                    continue
                supplements = [c for c in prev["candidates"] if c["method"] in {"quality_candidate", "vision_candidate"}]
                baseline = [c for c in prev["candidates"] if c not in supplements and c["method"] != "cached_ocr" and "original_parser" not in c.get("quality_flags", [])]
                def candidate_identity(c):
                    return c["candidate_id"], c["text"], c["source_signature"]
                same = (unit["eligible"] and prev["sources"] == segment["sources"]
                        and prev["region_links"] == segment["region_links"]
                        and list(map(candidate_identity, baseline)) == [candidate_identity(c) for c in segment["candidates"] if c["method"] != "cached_ocr" and "original_parser" not in c.get("quality_flags", [])])
                if same:
                    # Preserve earlier observations only within the identical segment.
                    # A vanished quality crop cannot back a carried selection.
                    for extra in supplements:
                        if extra.get("quality_job_id"):
                            from deeptutor.subjects import document_quality_adoption
                            try:
                                document_quality_adoption._verify_image(subject_id, extra["quality_job_id"], extra)
                            except (WorkbenchError, OSError):
                                continue
                        segment["candidates"].append(copy.deepcopy(extra))
                        carried_ids.add(extra["candidate_id"])
                    present = {c["candidate_id"] for c in segment["candidates"]}
                    same = set(prev["selection"]["source_candidate_ids"]) <= present
                if same:
                    restored.add(segment["segment_id"])
                    segment["selection"] = copy.deepcopy(prev["selection"])
                    for conflict in segment["conflicts"]:
                        conflict["state"] = "resolved"
                        conflict["selected_candidate_ids"] = prev["selection"]["source_candidate_ids"]
                else:
                    segment["selection"] = None
        lost = [seg for key, seg in old_segments.items() if key not in restored]
        lost_sources = {r["unit_id"] for seg in lost for r in seg["sources"]}
        for unit in units:
            for seg in unit["segments"]:
                if seg["segment_id"] not in restored and any(r["unit_id"] in lost_sources for r in seg["sources"]):
                    seg["selection"] = None
            unit["coverage"] = "selected" if any(seg.get("selection") for seg in unit["segments"]) else "pending"
        archived.extend({"segment_id": seg["segment_id"], "revision": old["revision"],
                         "sources": seg["sources"], "selection": seg["selection"]} for seg in lost)
        summary = contracts.public_projection(units)
        doc = {
            **_document_empty(document_id),
            "document_id": document_id,
            "document_revision": str(current_doc.get("revision") or ""),
            "alignment_revision": str(current_alignment.get("revision") or ""),
            "source_set_digest": str(source_views.get("source_set_digest") or ""),
            "content_digest": str(view.get("current_source_set_digest") or ""),
            "candidate_digest": candidate_digest,
            "generated_at": utc_now(),
            "units": units,
            "summary": summary,
            "previous_choices": archived,
            "quality_imports": {key: {**record, "candidates": kept} for key, record in old["quality_imports"].items()
                                if (kept := [c for c in record["candidates"] if c["candidate_id"] in carried_ids])},
            "quality_confirmations": {key: record for key, record in old["quality_confirmations"].items()
                                      if record["candidate_id"] in carried_ids},
            "selection_events": old.get("selection_events", []),
            "active_publication_id": old.get("active_publication_id"),
            "publications": old.get("publications") or {},
            "requests": old.get("requests") or {},
            "publication_requests": old.get("publication_requests") or {},
        }
        result = {
            "document_id": document_id,
            "fusion_revision": "",
            "document_revision": doc["document_revision"],
            "alignment_revision": doc["alignment_revision"],
            "collection_revision": "",
            "available": True,
            "summary": summary,
            "units": copy.deepcopy(units),
            "stale": False,
            "duplicate": False,
        }
        doc["collection_revision"] = state["revision"]
        return _write(subject_id, state, doc, request_id=request_id, digest=digest, result=result)


def _current_fusion(subject_id: str, document_id: str) -> tuple[dict, dict, dict]:
    pair_state = document_pairs.read_state(subject_id)
    document = document_pairs._find_any(pair_state, document_id)
    if document is None or document.get("dissolved_at"):
        raise _error(WorkbenchCode.DOCUMENT_PAIR_NOT_FOUND)
    state = read_state(subject_id)
    doc = _document(state, document_id)
    return state, document, doc


def _stale(doc: Mapping[str, Any], document: Mapping[str, Any], view: Mapping[str, Any]) -> bool:
    alignment = document.get("alignment") or {}
    if doc.get("algorithm_version") != contracts.FUSION_ALGORITHM_VERSION:
        return True
    return bool(
        doc.get("alignment_revision")
        and (
            str(doc.get("alignment_revision")) != str(alignment.get("revision") or "")
            or str(doc.get("source_set_digest") or "") != str(view.get("current_source_set_digest") or "")
            or str(doc.get("content_digest") or "") != str(view.get("current_source_set_digest") or "")
        )
    )


def read_fusion(subject_id: str, document_id: str) -> dict:
    pair_state, document, doc = _current_fusion(subject_id, document_id)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    stale = _stale(doc, document, view)
    pub = (doc.get("publications") or {}).get(doc.get("active_publication_id") or "") or {}
    from deeptutor.subjects import document_fusion_publication
    publication_current = document_fusion_publication.active_publication(subject_id, document_id) is not None
    from deeptutor.subjects import document_fusion_jobs, material_text
    jobs = [job for job in document_fusion_jobs.read_state(subject_id)["jobs"].values() if job.get("document_id") == document_id]
    latest = max(jobs, key=lambda job: str(job.get("created_at") or "")) if jobs else None
    manual_revision = None
    if pub:
        try:
            identity = material_text.current_text_identity(subject_id, pub["effective_material_id"])
            if identity.get("user_edited"): manual_revision = identity["text_revision"]
        except WorkbenchError:
            pass
    from deeptutor.subjects import document_fusion_readings
    units = copy.deepcopy(doc.get("units") or [])
    document_fusion_readings.annotate_sources(subject_id, document, units)
    return {
        "document_id": document_id,
        "document_revision": document.get("revision"),
        "collection_revision": pair_state["revision"],
        "fusion_revision": doc.get("revision"),
        "available": bool(doc.get("candidate_digest")),
        "stale": stale,
        "alignment_revision": doc.get("alignment_revision"),
        "source_set_digest": doc.get("source_set_digest"),
        "content_digest": doc.get("content_digest"),
        "candidate_digest": doc.get("candidate_digest"),
        "summary": contracts.public_projection(units) if units else dict(doc.get("summary") or {}),
        "units": units,
        "publication": contracts.publication_public(pub) if pub else None,
        "publication_current": publication_current,
        "latest_visual_job": document_fusion_jobs._job_view(latest) if latest else None,
        "manual_text_revision": manual_revision,
        "publication_history": [contracts.publication_public(row) for row in (doc.get("publications") or {}).values()],
        "previous_choices": copy.deepcopy(doc.get("previous_choices", [])),
        "selection_events": copy.deepcopy(doc.get("selection_events") or []),
        "quality_imports": copy.deepcopy(doc.get("quality_imports") or {}),
        "quality_confirmations": copy.deepcopy(doc.get("quality_confirmations") or {}),
        "document_state": view["state"],
        "index_notice": "当前使用已发布的统一正文" if publication_current else (
            "统一正文已过期，请重新核对并发布" if pub else "当前使用主来源，尚未融合"),
    }


def _publication_is_current(subject_id: str, document: Mapping[str, Any], doc: Mapping[str, Any], pub: Mapping[str, Any]) -> bool:
    if not pub or pub.get("status") not in {"complete", "partial"} or pub.get("algorithm_version") != contracts.FUSION_ALGORITHM_VERSION:
        return False
    if str(pub.get("alignment_revision") or "") != str((document.get("alignment") or {}).get("revision") or ""):
        return False
    if str(pub.get("source_set_digest") or "") != str(doc.get("source_set_digest") or ""):
        return False
    if str(pub.get("content_digest") or "") != str(doc.get("content_digest") or ""):
        return False
    # New candidates/selections are a draft, not a change to the active body.
    return True


def _segment(doc: Mapping[str, Any], unit_id: str, segment_id: str) -> tuple[dict, dict, dict]:
    for unit in doc.get("units") or []:
        if unit.get("logical_unit_id") != unit_id:
            continue
        for segment in unit.get("segments") or []:
            if segment.get("segment_id") == segment_id:
                return dict(unit), dict(segment), segment
    raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="找不到所选融合片段，请刷新。")


def _apply_selection(subject_id, current_doc, logical_unit_id, segment_id, candidate_id, text, action, request_id):
    unit, segment, raw_segment = _segment(current_doc, logical_unit_id, segment_id)
    if not unit.get("eligible") or unit.get("alignment_status") != "confirmed":
        raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY,
                     detail="请先确认页面对应关系；未匹配或未确认的页不能直接采用为融合正文。")
    candidates = {row["candidate_id"]: row for row in raw_segment.get("candidates") or []}
    selection = None
    if action == "revoke":
        selection = None
    elif action == "select" and candidate_id:
        chosen = candidates.get(candidate_id)
        if chosen is None:
            raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="候选已变化，请刷新。")
        if chosen.get("quality_job_id"):
            from deeptutor.subjects import document_quality_adoption, document_quality_jobs
            document_quality_jobs._record_source(subject_id, chosen["source_unit_refs"][0])
            document_quality_adoption._verify_image(subject_id, chosen["quality_job_id"], chosen)
        if chosen.get("quality_scope") == "full_page" and raw_segment.get("region_links"):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID,
                         detail="扩大整页候选不能替换原局部区域。")
        selection = contracts.selection({
            "text": chosen["text"],
            "decision": "user_selected",
            "decision_basis": "user_selected_candidate",
            "source_candidate_ids": [candidate_id],
            "source_regions": chosen["source_unit_refs"],
            "user_confirmed": True,
        }, segment_id=segment_id)
    else:
        if text is None:
            raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="请选择候选或输入人工正文。")
        cleaned = contracts.clean_text(text, "人工融合正文")
        selection = contracts.selection({
            "text": cleaned,
            "decision": "user_edited",
            "decision_basis": "user_manual_edit",
            "source_candidate_ids": [],
            "source_regions": segment.get("sources") or [],
            "user_confirmed": True,
        }, segment_id=segment_id)
    seg_row = raw_segment
    before = seg_row.get("selection")
    seg_row["selection"] = selection
    if action == "revoke":
        for conflict in seg_row.get("conflicts") or []:
            conflict["state"] = "unresolved"
            conflict["selected_candidate_ids"] = []
    else:
        if action == "edit":
            for candidate in seg_row.get("candidates") or []:
                if candidate.get("machine_reviewed"):
                    candidate["machine_reviewed"] = False
                    candidate["review_id"] = None
                    candidate["review_stale_for_edit"] = True
        for conf in seg_row.get("conflicts") or []:
            conf["state"] = "resolved"
            conf["selected_candidate_ids"] = [candidate_id] if candidate_id else []
    current_doc.setdefault("selection_events", []).append({
        "event": "selection_revoked" if action == "revoke" else "selection_selected",
        "logical_unit_id": logical_unit_id, "segment_id": segment_id,
        "candidate_id": candidate_id, "request_id": request_id,
        "before_decision": (before or {}).get("decision") if isinstance(before, Mapping) else None,
        "after_decision": (selection or {}).get("decision") if selection else None,
        "actor": "user", "at": utc_now(),
    })
    return raw_segment


def update_selection(
    subject_id: str,
    document_id: str,
    *,
    request_id: str,
    expected_fusion_revision: str,
    expected_document_revision: str,
    expected_alignment_revision: str,
    logical_unit_id: str,
    segment_id: str,
    candidate_id: str | None = None,
    text: str | None = None,
    action: str = "select",
) -> dict:
    request_id = require_uuid4(request_id)
    expected_fusion_revision = require_revision(expected_fusion_revision)
    if action == "select" and candidate_id is None and text is not None:
        action = "edit"
    if action not in {"select", "edit", "revoke"}:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="融合选择动作无效。")
    if action == "revoke" and (candidate_id or text is not None):
        raise _error(WorkbenchCode.INVALID_INPUT, detail="撤销选择不接受候选或正文。")
    if action == "select" and candidate_id is None:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="select 动作需要候选。")
    if action == "edit" and text is None:
        raise _error(WorkbenchCode.INVALID_INPUT, detail="edit 动作需要正文。")
    early_payload = {"document_id": document_id, "logical_unit_id": logical_unit_id,
                     "segment_id": segment_id, "candidate_id": candidate_id or "",
                     "text": text if text is not None else "", "action": action}
    early_digest = contracts.digest("fusion-selection-command", early_payload)
    early_prior = _prior(read_state(subject_id), document_id, request_id, early_digest)
    if early_prior is not None:
        return early_prior
    pair_state, document, doc = _current_fusion(subject_id, document_id)
    if str(document.get("revision") or "") != str(expected_document_revision):
        raise _error(WorkbenchCode.REVISION_CONFLICT)
    if str((document.get("alignment") or {}).get("revision") or "") != str(expected_alignment_revision):
        raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    if _stale(doc, document, view):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
    payload = {"document_id": document_id, "logical_unit_id": logical_unit_id,
               "segment_id": segment_id, "candidate_id": candidate_id or "",
               "text": text if text is not None else "", "action": action}
    digest = contracts.digest("fusion-selection-command", payload)
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _prior(state, document_id, request_id, digest)
        if prior is not None:
            return prior
        current_pair = document_pairs.read_state(subject_id)
        current_document = document_pairs._find_any(current_pair, document_id)
        if current_document is None or str(current_document.get("revision") or "") != str(expected_document_revision):
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        if str((current_document.get("alignment") or {}).get("revision") or "") != str(expected_alignment_revision):
            raise _error(WorkbenchCode.DOCUMENT_ALIGNMENT_STALE)
        current_view = document_pairs.document_view(subject_id, current_document, state=current_pair, include_alignment=False)
        current_doc = _document(state, document_id)
        if str(current_doc.get("revision") or "") != expected_fusion_revision:
            raise _error(WorkbenchCode.REVISION_CONFLICT)
        if _stale(current_doc, current_document, current_view):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
        _apply_selection(subject_id, current_doc, logical_unit_id, segment_id, candidate_id, text, action, request_id)
        # Recompute unit coverage and summary.
        for unit_row in current_doc["units"]:
            selected = [seg for seg in unit_row["segments"] if seg.get("selection")]
            unit_row["coverage"] = "selected" if selected else "pending"
        current_doc["summary"] = contracts.public_projection(current_doc["units"])
        result = {
            "document_id": document_id,
            "fusion_revision": "",
            "document_revision": current_document.get("revision"),
            "alignment_revision": current_doc.get("alignment_revision"),
            "collection_revision": current_pair["revision"],
            "summary": current_doc["summary"],
            "units": copy.deepcopy(current_doc["units"]),
            "stale": False,
            "duplicate": False,
        }
        return _write(subject_id, state, current_doc, request_id=request_id, digest=digest, result=result)


class _BatchConflict(WorkbenchError):
    def __init__(self, error, segment_ids):
        super().__init__(error.code, detail=error.detail)
        self.segment_ids = list(segment_ids)

    def public(self):
        result = super().public()
        result["error"]["segment_ids"] = self.segment_ids
        return result


def save_selections(subject_id: str, document_id: str, *, request_id: str,
                    expected_document_revision: str, expected_alignment_revision: str,
                    expected_fusion_revision: str, changes: list) -> dict:
    """Stage every change in memory and commit once under the existing lock."""
    request_id = require_uuid4(request_id)
    require_revision(expected_fusion_revision)
    if not isinstance(changes, list) or not 1 <= len(changes) <= 4096:
        raise _error(WorkbenchCode.INVALID_INPUT, "批量选择的片段数无效。")
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or set(change) - {"logical_unit_id", "segment_id", "action", "candidate_id", "text"}:
            raise _error(WorkbenchCode.INVALID_INPUT, "片段包含无效字段。")
        unit, segment, action = (change.get(k) for k in ("logical_unit_id", "segment_id", "action"))
        if not all(isinstance(v, str) and v for v in (unit, segment, action)) or segment in seen:
            raise _error(WorkbenchCode.INVALID_INPUT, "片段标识为空或重复。")
        seen.add(segment)
        fields = set(change) - {"logical_unit_id", "segment_id", "action"}
        if (action not in {"select", "edit", "revoke"} or
            fields != {"select": {"candidate_id"}, "edit": {"text"}, "revoke": set()}[action] or
            any(not isinstance(change[key], str) for key in fields)):
            raise _error(WorkbenchCode.INVALID_INPUT, "采用、编辑或撤销参数无效。")
    digest = contracts.digest("batch-selections", [document_id, expected_document_revision,
                              expected_alignment_revision, expected_fusion_revision, changes])
    with _transaction(subject_id):
        state = read_state(subject_id)
        prior = _prior(state, document_id, request_id, digest)
        if prior is not None:
            return prior
        pairs = document_pairs.read_state(subject_id)
        document = document_pairs._find_any(pairs, document_id)
        doc = _document(state, document_id)
        if (not document or document.get("dissolved_at") or document["revision"] != expected_document_revision
                or document.get("alignment_revision") != expected_alignment_revision
                or doc["revision"] != expected_fusion_revision):
            raise _BatchConflict(_error(WorkbenchCode.REVISION_CONFLICT), sorted(seen))
        view = document_pairs.document_view(subject_id, document, state=pairs, include_alignment=False)
        if _stale(doc, document, view):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
        patches = []
        for change in changes:
            try:
                segment = _apply_selection(subject_id, doc, change["logical_unit_id"], change["segment_id"],
                                           change.get("candidate_id"), change.get("text"), change["action"], request_id)
            except WorkbenchError as exc:
                raise _BatchConflict(exc, [change["segment_id"]]) from exc
            patches.append({"logical_unit_id": change["logical_unit_id"], "segment_id": segment["segment_id"],
                            "selection": segment["selection"], "conflicts": segment["conflicts"],
                            "stale_reviews": [c["candidate_id"] for c in segment["candidates"] if c.get("review_stale_for_edit")]})
        for unit in doc["units"]:
            unit["coverage"] = "selected" if any(s.get("selection") for s in unit["segments"]) else "pending"
        doc["summary"] = contracts.public_projection(doc["units"])
        # Adoption changes counts and conflict states. The full per-region quality
        # evidence is already in the read view and can exceed a megabyte per chapter.
        counters = {key: value for key, value in doc["summary"].items() if key != "quality_summary"}
        return _write(subject_id, state, doc, request_id=request_id, digest=digest,
                      result={"document_id": document_id, "summary": counters, "patches": patches})


def compose(subject_id: str, document_id: str) -> dict:
    pair_state, document, doc = _current_fusion(subject_id, document_id)
    view = document_pairs.document_view(subject_id, document, state=pair_state, include_alignment=False)
    if _stale(doc, document, view):
        raise _error(WorkbenchCode.DOCUMENT_FUSION_STALE)
    title = str(document.get("title") or "统一正文")
    blocks = []
    parts = [f"# {title}\n\n"]
    cursor = len(parts[0])
    pending = []
    for unit_row in doc.get("units") or []:
        for segment in unit_row.get("segments") or []:
            selection = segment.get("selection")
            if not selection:
                pending.append({
                    "logical_unit_id": unit_row["logical_unit_id"],
                    "segment_id": segment["segment_id"],
                    "reason": segment.get("pending_reason") or "needs_review",
                    "sources": segment.get("sources") or [],
                })
                continue
            text = str(selection["text"])
            prefix = f"## 第 {len(blocks) + 1} 段\n\n"
            if blocks:
                prefix = "\n\n" + prefix
            parts.append(prefix)
            cursor += len(prefix)
            start = cursor
            parts.append(text)
            cursor += len(text)
            selected_quality = contracts.selected_quality(segment)
            blocks.append({
                "block_id": "fblk_" + contracts.digest("fusion-block", [document_id, segment["segment_id"], start, text])[:24],
                "logical_unit_id": unit_row["logical_unit_id"],
                "segment_id": segment["segment_id"],
                "unit_order": unit_row["unit_order"],
                "text": text,
                "output_span": {"start": start, "end": cursor, "unit": "codepoint"},
                "decision": selection["decision"],
                "decision_basis": selection["decision_basis"],
                "user_confirmed": selection["user_confirmed"],
                "source_regions": selection["source_regions"],
                "region_links": segment.get("region_links") or [],
                "source_candidate_ids": selection["source_candidate_ids"],
                "conflicts": [c for c in segment.get("conflicts") or [] if c.get("state") == "unresolved"],
                "quality_assessment": selected_quality,
            })
    body = "".join(parts)
    return {
        "document_id": document_id,
        "fusion_revision": doc["revision"],
        "document_revision": document.get("revision"),
        "alignment_revision": doc.get("alignment_revision"),
        "source_set_digest": doc.get("source_set_digest"),
        "content_digest": doc.get("content_digest"),
        "candidate_digest": doc.get("candidate_digest"),
        "title": title,
        "body": body,
        "blocks": blocks,
        "pending": pending,
        "summary": contracts.public_projection(doc.get("units") or []),
        "stale": False,
    }


def add_visual_candidate(
    subject_id: str,
    document_id: str,
    *,
    segment_id: str,
    logical_unit_id: str,
    source_ref: Mapping[str, Any],
    text: str,
    job_id: str,
    input_sha: str,
) -> dict:
    """Add one vision result as a candidate; never auto-adopt it."""

    with _transaction(subject_id):
        state = read_state(subject_id)
        doc = _document(state, document_id)
        if not doc.get("candidate_digest"):
            raise _error(WorkbenchCode.DOCUMENT_FUSION_NOT_READY)
        for unit_row in doc.get("units") or []:
            if unit_row.get("logical_unit_id") != logical_unit_id:
                continue
            for segment in unit_row.get("segments") or []:
                if segment.get("segment_id") != segment_id:
                    continue
                ref = contracts.source_ref(source_ref)
                candidate = contracts.candidate({
                    "document_id": document_id,
                    "variant_id": ref["variant_id"],
                    "method": "vision_candidate",
                    "source_unit_refs": [ref],
                    "source_signature": contracts.digest("fusion-vision-source", [ref, input_sha]),
                    "text": text,
                    "quality_flags": ["vision_candidate", "not_semantically_verified"],
                    "baseline_revision": str(segment.get("candidates", [{}])[0].get("baseline_revision") or ""),
                }, segment_id=segment_id, logical_unit_id=logical_unit_id)
                if not any(row["candidate_id"] == candidate["candidate_id"] for row in segment.get("candidates") or []):
                    segment["candidates"].append(candidate)
                segment["pending_reason"] = "vision_candidate_needs_review"
                doc["summary"] = contracts.public_projection(doc.get("units") or [])
                doc["revision"] = new_revision("dfrev_", {"previous": doc.get("revision"), "vision": candidate["candidate_id"]})
                state.setdefault("documents", {})[document_id] = doc
                state["revision"] = new_revision("dfus_", state.get("documents"))
                json_store.atomic_write_object(state_path(subject_id), state)
                return {"document_id": document_id, "fusion_revision": doc["revision"],
                        "segment_id": segment_id, "candidate": candidate}
    raise _error(WorkbenchCode.DOCUMENT_FUSION_INVALID, detail="补读片段已变化，请刷新融合结果。")
