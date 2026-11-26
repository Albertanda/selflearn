"""Preview a subject's v3 limit corrections. --apply writes only derived catalogs."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from deeptutor.services.parsing import pptx_formula_objects as formulas
from deeptutor.subjects import material_catalog, material_reader, store


def migrate(subject_id, record, *, apply=False):
    mid = record["material_id"]
    old = formulas.objects_for_material(subject_id, record)
    report = {"material_id": mid, "source_sha256": record["sha256"], "changes": []}
    if old is None or old["extractor_version"] == formulas.EXTRACTOR_VERSION:
        report["status"] = "catalog_missing" if old is None else "current"
        return report
    before = formulas.catalog_digest(old)
    report["previous_catalog_sha256"] = before
    if not any(row.get("mtef_version") == 3 for row in old["objects"]):
        report["status"] = "unaffected"
        return report
    fresh = formulas.collect_pptx_objects(material_reader.resolve_material_file(subject_id, record))
    if fresh["source_sha256"] != record["sha256"]:
        raise ValueError("original source hash changed")
    originals = {r["occurrence_id"]: r for r in old["objects"]}
    if originals.keys() != {r["occurrence_id"] for r in fresh["objects"]}:
        raise ValueError("formula occurrence inventory changed")
    objects = []
    for row in fresh["objects"]:
        previous = originals[row["occurrence_id"]]
        if previous.get("mtef_version") != 3 and not row.get("corrected_limits"):
            objects.append(previous)
            continue
        if row.get("payload_digest") != previous.get("payload_digest"):
            raise ValueError("formula payload hash changed")
        if (previous.get("mtef_version") == 3 and previous.get("mathml") and not row.get("mathml")):
            raise ValueError("previously decoded v3 object can no longer be decoded")
        if row.get("corrected_limits") and row.get("mathml") != previous.get("mathml"):
            if previous.get("status") != row.get("status"):
                raise ValueError("formula decode completeness changed")
            objects.append(row)
            report["changes"].append({"page": row["slide"], "occurrence_id": row["occurrence_id"],
                                      "payload_sha256": row["payload_digest"], "limits": row["corrected_limits"]})
        else:
            objects.append(previous)
    if not report["changes"]:
        report["status"] = "unaffected"
        return report
    candidate = {**old, "extractor_version": formulas.EXTRACTOR_VERSION,
                 "previous_catalog_sha256": before, "objects": objects}
    report["catalog_sha256"] = formulas.catalog_digest(candidate)
    report["status"] = "planned"
    if apply:
        with store.subject_transaction(subject_id, directory=store.subject_dir(subject_id)):
            current, _, _ = material_catalog.find_material(subject_id, mid)
            active = formulas.objects_for_material(subject_id, current)
            if current.get("deleted") or current["sha256"] != record["sha256"] or not active:
                raise ValueError("material changed during migration")
            digest = formulas.catalog_digest(active)
            if digest != report["catalog_sha256"]:
                if digest != before:
                    raise ValueError("formula catalog changed during migration")
                formulas.write_material_objects(subject_id, current, candidate)
        report["status"] = "applied"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", required=True, help="existing subject ID")
    parser.add_argument("--apply", action="store_true", help="write the reviewed corrections to the active workspace")
    args = parser.parse_args()
    records, _, _ = material_catalog.effective_materials(args.subject)
    results = [migrate(args.subject, row, apply=args.apply) for row in records
               if Path(row["filename"]).suffix.lower() == ".pptx"]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
