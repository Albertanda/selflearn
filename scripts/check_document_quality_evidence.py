#!/usr/bin/env python3
"""Replay the PRODUCT coverage/router over frozen JSON; labels are read last."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from deeptutor.subjects import document_candidate_quality as quality
from deeptutor.subjects import document_content_inventory as inventories
from deeptutor.subjects import document_quality_contracts as contracts
from deeptutor.subjects import document_quality_routing as routing

POLICY_VERSION = quality.POLICY_VERSION
MAX_PAGES = 10000


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _identity(ref):
    """Views use format aliases; fusion assigns UUIDs to the same physical source."""
    kind, number = ref.get("unit_kind"), ref.get("physical_number")
    prefix, separator, locator = str(ref.get("unit_id") or "").partition("|")
    # Older fixtures may use opaque unit IDs. Only match those verbatim within
    # the same variant; the alias join is reserved for explicit physical locators.
    opaque = not separator
    if opaque:
        locator = f"{ref.get('variant_id')}|{prefix}" if prefix and ref.get("variant_id") else ""
    expected = f"page:{number}" if kind == "page" and not opaque else None
    if (not locator or (not opaque and prefix != ref.get("variant_id")) or type(number) is not int or number < 1
            or not ref.get("material_id") or not ref.get("material_revision")
            or not re.fullmatch(r"[0-9a-f]{64}", str(ref.get("source_sha256") or ""))
            or kind not in {"page", "slide"} or (expected and locator != expected)
            or (kind == "slide" and not opaque and not locator.startswith("slide:"))):
        raise ValueError("invalid frozen physical source identity")
    if ref.get("slide_id") and locator != "slide:" + ref["slide_id"]:
        raise ValueError("slide identity mismatch")
    return ref["material_id"], ref["material_revision"], ref["source_sha256"], kind, number, locator


def _calculate(chapters):
    """No rejection list, labels, chosen lengths or expected answers are inputs."""
    output = []
    for chapter, data in chapters.items():
        source_units = {}
        for view in (data["pdf"], data["pptx"]):
            for raw in view["units"]:
                key = _identity(raw)
                if key in source_units:
                    raise ValueError("duplicate source identity")
                source_units[key] = raw
        seen_sources = set()
        for unit in data["fusion"].get("units") or []:
            results, sources = [], []
            for segment in unit.get("segments") or []:
                segment_refs = segment.get("sources") or []
                segment_keys = {_identity(ref) for ref in segment_refs}
                if not segment_keys or segment_keys - source_units.keys():
                    raise ValueError("alignment references unknown physical source")
                seen_sources.update(segment_keys)
                sources.extend(segment_refs)
                candidates = []
                for candidate in segment.get("candidates") or []:
                    refs = candidate.get("source_unit_refs") or []
                    invs = []
                    if not refs or any(ref not in segment_refs for ref in refs):
                        raise ValueError("candidate reference does not match aligned source/region")
                    for ref in refs:
                        raw = source_units[_identity(ref)]
                        bound = {**raw, "variant_id": ref["variant_id"], "unit_id": ref["unit_id"]}
                        regions = []
                        for region in raw.get("source_regions") or []:
                            if _identity({"variant_id": raw["variant_id"], **region["source_ref"]}) != _identity(raw):
                                raise ValueError("region belongs to another source")
                            normalized = contracts.region({
                                **{k: v for k, v in region.items() if k != "region_id"},
                                "source_ref": {**region["source_ref"], "unit_id": ref["unit_id"]}})
                            regions.append((normalized, (raw.get("region_texts") or {}).get(region["region_id"], "")))
                        invs.append(inventories.unit_inventory(bound, source_regions=regions,
                            structural_text=str(raw.get("structural_text") or ""), facts=raw.get("source_facts") or {}))
                    text = str(candidate.get("text") or "")
                    result = quality.assess(candidate_id=candidate["candidate_id"], text=text,
                        inventory={"units": invs}, source_refs=refs)
                    candidates.append({**candidate, "quality_assessment": result})
                evaluated = {**segment, "candidates": quality.apply_shortfall(candidates)}
                targets, skipped, unresolved = routing.candidate_routes(evaluated)
                results.append({"segment_id": segment["segment_id"], "sources": segment_refs,
                    "candidates": [{"candidate_id": c["candidate_id"], "text_sha256": hashlib.sha256(c["text"].encode()).hexdigest(),
                                    "characters": len(c["text"]), "quality_assessment": c["quality_assessment"]}
                                   for c in evaluated["candidates"]],
                    "targets": targets, "skipped": skipped, "unresolved": unresolved})
            # Keys for report lookup come from explicit alignment refs, never
            # from assuming that PDF page N means PPTX slide N.
            page_numbers = sorted({r["physical_number"] for r in sources if r.get("unit_kind") == "page"})
            candidates = [c for s in results for c in s["candidates"]]
            issues = [i for c in candidates for i in c["quality_assessment"]["issues"]]
            actions = [t for s in results for t in [*s["targets"], *s["unresolved"]]]
            actionable = next((t for t in actions if t["action"] in {"transcribe", "verify"}), None)
            action = actionable or (actions[0] if actions else None)
            primary = next((i for i in issues if i["code"] == "cross_source_shortfall"), None)
            primary = primary or (issues[0] if issues else None)
            output.append({"chapter": chapter, "page": page_numbers[0] if page_numbers else None,
                "physical_pdf_pages": page_numbers, "logical_unit_id": unit.get("logical_unit_id"),
                "segments": results, "source_refs": sources,
                "risk": {"code": primary["code"] if primary else "no_detected_issue",
                         "reason": primary["observed_difference"] if primary else "未发现已测范围的问题；不代表原件每个字符正确。"},
                "next_route": action["action"] if action else "reuse",
                "model_calls": 0, "index_jobs": 0})
            if len(output) > MAX_PAGES:
                raise ValueError("frozen evidence exceeds replay page limit")
        if seen_sources != set(source_units):
            raise ValueError("alignment omits physical source units")
    return output



def _page_rows(calculated):
    """Flatten product decisions to one row per physical PDF page.

    This function runs after all product decisions and before label lookup.
    A unit with several physical pages shares its decision, but each page keeps
    its own identity and source refs; no page is inferred from PDF page N.
    """
    rows = []
    for unit in calculated:
        pages = list(unit.get("physical_pdf_pages") or [])
        if not pages:
            continue
        for page in pages:
            segment_rows = []
            targets, skipped, unresolved = [], [], []
            for segment in unit.get("segments") or []:
                if not any(ref["unit_kind"] == "page" and ref["physical_number"] == page
                           for ref in segment["sources"]):
                    continue
                segment_rows.append({
                    "sources": segment["sources"],
                    "segment_id": segment.get("segment_id"),
                    "candidates": segment.get("candidates") or [],
                    "targets": segment.get("targets") or [],
                    "skipped": segment.get("skipped") or [],
                    "unresolved": segment.get("unresolved") or [],
                })
                targets.extend(segment.get("targets") or [])
                skipped.extend(segment.get("skipped") or [])
                unresolved.extend(segment.get("unresolved") or [])
            source_refs = [ref for segment in segment_rows for ref in segment["sources"]
                           if ref["unit_kind"] == "slide" or ref["physical_number"] == page]
            pptx_slides = sorted({str(ref.get("slide_id") or ref.get("unit_id"))
                                  for ref in source_refs if ref.get("unit_kind") == "slide"})
            actions = targets + unresolved
            action = next((t for t in actions if t["action"] in {"transcribe", "verify"}), actions[0] if actions else {})
            issues = [issue for seg in segment_rows for c in seg["candidates"] for issue in c["quality_assessment"]["issues"]]
            primary = next((i for i in issues if i["code"] == "cross_source_shortfall"), issues[0] if issues else {})
            row = {
                **unit,
                "page_id": f"ch{unit['chapter']}:pdf:{page}",
                "pdf_page": page,
                "pptx_slides": pptx_slides,
                "page_source_refs": source_refs,
                "segments": segment_rows,
                "targets": targets,
                "skipped": skipped,
                "unresolved": unresolved,
                "source_hashes": sorted({str(ref.get("source_sha256") or "") for ref in source_refs}),
                "candidate_hashes": sorted({str(candidate.get("text_sha256") or "")
                                             for segment in segment_rows for candidate in segment["candidates"]}),
                "region_ids": sorted({str(target.get("region_id") or "")
                                      for target in targets + unresolved if target.get("region_id")}),
                "decision": action.get("action", "reuse") if any(seg["candidates"] for seg in segment_rows) else "manual_review",
                "risk": {"code": primary.get("code", "no_detected_issue"), "reason": primary.get("observed_difference", "请结合该物理页的候选与来源判断。")},
                "reason": primary.get("observed_difference", "请结合该物理页的候选与来源判断。"),
            }
            rows.append(row)
    return rows


def _partition(rows, rejected):
    rejected_pages = {(int(row["chapter"]), int(row["page"])) for row in rejected.get("rows") or []}
    all_pages = {(int(row["chapter"]), int(row["pdf_page"])) for row in rows if row.get("pdf_page") is not None}
    if len(all_pages) != len(rows) or len(rejected_pages) != len(rejected.get("rows") or []):
        raise ValueError("duplicate or missing physical page identity")
    if rejected_pages - all_pages:
        raise SystemExit("rejected page identities are absent from product replay")
    selected = [row for row in rows if (int(row["chapter"]), int(row["pdf_page"])) in rejected_pages]
    remaining = [row for row in rows if (int(row["chapter"]), int(row["pdf_page"])) not in rejected_pages]
    selected_pages = {(row["chapter"], row["pdf_page"]) for row in selected}
    remaining_pages = {(row["chapter"], row["pdf_page"]) for row in remaining}
    if len(selected_pages) != len(rejected_pages) or selected_pages & remaining_pages or selected_pages | remaining_pages != all_pages:
        raise SystemExit("24/270 page partition is not exact")
    return selected, remaining


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--originals", type=Path, help="verify original PDF and slide identities; load no credentials")
    parser.add_argument("--review", type=Path, help="coordinator disposition for each pending physical page")
    args = parser.parse_args(argv)
    evidence, out = Path(args.evidence).resolve(), Path(args.out).resolve()
    allowed_roots = [(REPO / ".phase1-evidence").resolve(), Path(tempfile.gettempdir()).resolve()]
    if not any(root in out.parents for root in allowed_roots) or out == evidence or evidence in out.parents:
        raise SystemExit("output must be a fresh evidence or temporary directory, outside historical inputs")
    if out.exists():
        raise SystemExit("refusing to overwrite existing evidence")
    chapters, paths = {}, []
    for directory in sorted(evidence.glob("chapter-*")):
        match = re.fullmatch(r"chapter-(\d+)", directory.name)
        if not match:
            continue
        files = {"fusion": directory / "fusion-with-visual.json", "pdf": directory / "pdf-source-view.json",
                 "pptx": directory / "pptx-source-view.json"}
        if not all(p.is_file() for p in files.values()):
            raise SystemExit("incomplete frozen chapter inputs")
        chapters[int(match.group(1))] = {key: _load(path) for key, path in files.items()}
        paths.extend(files.values())
    if not chapters:
        raise SystemExit("no frozen fusion/source inputs")
    calculated = _calculate(chapters)
    # No labels or rejection file is opened before ALL product decisions finish.
    rejection_path, label_path = evidence / "completeness-rejections.json", evidence / "human-audit.json"
    rejected = _load(rejection_path)
    labels = _load(label_path) if label_path.is_file() else {"pages": []}
    page_rows = _page_rows(calculated)
    selected_pages, remaining_pages = _partition(page_rows, rejected)
    wanted = {(r["chapter"], r["pdf_page"]) for r in selected_pages}
    label_map = {(r["chapter"], r["page"]): r for r in labels.get("pages") or []}
    comparison = []
    for row in page_rows:
        key = (row["chapter"], row["pdf_page"])
        row["regression_page"] = key in wanted
        row["label"] = label_map.get(key)
        row["next_route"] = row["decision"]
        row["page"] = row["pdf_page"]
        if row["regression_page"] and row["label"]:
            comparison.append({"chapter": key[0], "page": key[1], "label": row["label"], "next_route": row["decision"]})
    selected = selected_pages
    offline = {
        "schema_version": 1, "policy_version": POLICY_VERSION,
        "scope": "Product rules computed before rejection identities and labels; labels only annotate.",
        "rows": page_rows, "partition": {
            "rejected_24": len(selected_pages), "remaining_270": len(remaining_pages),
            "total": len(page_rows), "disjoint": True,
            "rejected_page_ids": [row["page_id"] for row in selected_pages],
            "remaining_page_ids": [row["page_id"] for row in remaining_pages],
        },
        "label_comparison": {"compared_pages": len(comparison), "observations": comparison},
        "summary": {"model_calls": 0, "index_jobs": 0, "external_calls": 0,
                    "reused": sum(row["decision"] == "reuse" for row in page_rows),
                    "locate": sum(row["decision"] == "locate" for row in page_rows),
                    "transcribe": sum(row["decision"] == "transcribe" for row in page_rows),
                    "verify": sum(row["decision"] == "verify" for row in page_rows),
                    "manual_review": sum(row["decision"] in {"manual_review", "unsupported"} for row in page_rows)},
    }
    from scripts.document_quality_batch import build_batch
    if bool(args.review) != bool(args.originals):
        raise ValueError("supply review and original files together for a wire proposal")
    live_batch = build_batch(page_rows, selected_pages, chapters, evidence, args.originals, args.review)
    counts = {}
    for row in page_rows:
        code = row["risk"]["code"]
        counts[code] = counts.get(code, 0) + 1
    replay = {"schema_version": 1, "policy_version": POLICY_VERSION,
        "scope": "Computed using product rules before reading rejection identities or labels.",
        "rows": selected, "summary": {"pages": len(selected),
            "with_specific_reason": sum(bool(r["risk"]["reason"]) for r in selected),
            "with_actionable_route": sum(r["next_route"] in {"locate", "transcribe", "verify"} for r in selected),
            "model_calls": 0, "index_jobs": 0},
        "human_label_comparison": {"compared_pages": len(comparison), "observations": comparison,
                                   "note": "Coordinator observations, not independent human gold."}}
    overview = {"schema_version": 1, "policy_version": POLICY_VERSION, "pages": len(page_rows),
        "risk_counts": counts, "rows": page_rows, "model_calls": 0, "index_jobs": 0,
        "note": "Frozen files lack some current region inventories; unknown is not an accuracy verdict."}
    out.mkdir(parents=True, exist_ok=False)
    for name, value in (("replay-24.json", replay), ("replay-all-294.json", overview),
                        ("offline-replay.json", offline), ("LIVE_BATCH.json", live_batch)):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    live_bytes = (out / "LIVE_BATCH.json").read_bytes()
    live_sha = hashlib.sha256(live_bytes).hexdigest()
    (out / "LIVE_BATCH.sha256").write_text(live_sha + "\n")
    # sidecar hash covers exact bytes; no self-referential field in the JSON.
    paths.extend(p for p in (rejection_path, label_path) if p.exists())
    receipt = {"schema_version": 1, "policy_version": POLICY_VERSION,
        "evidence_sha256": {str(p.relative_to(evidence)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
        "replay_tools_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__), Path(__file__).with_name("document_quality_batch.py"))},
        "rule_modules_sha256": {str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest()
                                for m in (quality, contracts, inventories, routing)},
        "page_count": len(page_rows), "replay_24_pages": len(selected), "offline_pages": len(page_rows),
        "remaining_pages": len(remaining_pages), "live_batch_sha256": live_sha,
        "live_batch_authorized": False, "model_calls": 0, "index_jobs": 0}
    (out / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"pages": len(page_rows), "selected": len(selected), "risk_counts": counts}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
