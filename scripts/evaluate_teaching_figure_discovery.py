"""Replay the shared inventory against a frozen MinerU chart-layout CSV and local originals."""

import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import sys

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deeptutor.subjects import teaching_figure_inventory as inventory
from deeptutor.subjects.document_visual import _pdf_page_png


def evaluate(references, sources, parser_results, out):
    by_source = defaultdict(list)
    with references.open(encoding="utf-8-sig") as src:
        for row in csv.DictReader(src):
            by_source[row["doc_id"]].append(row)
    originals = {}
    for path in sources.glob("*.pdf"):
        with path.open("rb") as src:
            originals[hashlib.file_digest(src, "sha256").hexdigest()] = path
    out.mkdir(exist_ok=True, parents=True)
    results = []
    for name, checks in by_source.items():
        sha = checks[0]["original_sha256"]
        if any(r["original_sha256"] != sha for r in checks):
            raise ValueError("mixed source versions")
        source = originals[sha]
        pages = sorted({int(c["physical_page"]) for c in checks})
        blocks = []
        for part in sorted((parser_results / name / "parts").iterdir()):
            first = int(part.name.split("-")[0])
            if not any(first <= p <= int(part.name.split("-")[-1]) for p in pages):
                continue
            files = list(part.rglob("*_content_list.json"))
            if len(files) != 1:
                raise ValueError(f"Ambiguous parser artifact for {part.name}")
            for b in json.loads(files[0].read_text()):
                if b["page_idx"] + first in pages:
                    blocks.append(dict(b, page_idx=b["page_idx"] + first - 1))
        with pymupdf.open(source) as pdf:
            found = inventory.discover_pdf(
                pdf, blocks, source_sha256=sha, material_id=name, pages=pages
            )
        for case in checks:
            page = int(case["physical_page"])
            gold = json.loads(case["reference_box_xyxy_page01"])

            def scores(row):
                a = inventory._area(row["bbox"])
                b = inventory._area(gold)
                overlap = inventory._intersection(row["bbox"], gold)
                return overlap / b, overlap / (a + b - overlap)

            rows = [r for r in found if r["page"] == page]
            best = max(rows, key=scores, default=None)
            coverage, iou = scores(best) if best else (0.0, 0.0)
            entry = {
                "document": name,
                "source_sha256": sha,
                "page": page,
                "chart_on_page": case["chart_on_page"],
                "reference": gold,
                "old_coverage": float(case["best_coverage"]),
                "old_iou": float(case["iou_same_candidate"] or 0),
                "coverage": round(coverage, 6),
                "iou": round(iou, 6),
                "figure": best,
            }
            if best and best.get("related_panel_boxes"):
                prefix = f"{name}-p{page}-{case['chart_on_page']}"
                entry["images"] = {}
                for key, view in [("bbox", "detail"), ("context_bbox", "context")]:
                    img, width, height = _pdf_page_png(source, page=page, bbox=best[key])
                    dst = out / (prefix + "-" + view + ".png")
                    dst.write_bytes(img)
                    entry["images"][view] = {
                        "file": dst.name,
                        "sha256": hashlib.sha256(img).hexdigest(),
                        "width": width,
                        "height": height,
                    }
            results.append(entry)
    summary = {
        "cases": len(results),
        "pages": len({(r["document"], r["page"]) for r in results}),
        "before_coverage_90": sum(r["old_coverage"] >= 0.9 for r in results),
        "after_coverage_90": sum(r["coverage"] >= 0.9 for r in results),
        "before_iou_50": sum(r["old_iou"] >= 0.5 for r in results),
        "after_iou_50": sum(r["iou"] >= 0.5 for r in results),
        "model_calls": 0,
        "basis": "Reference boxes from the same cached layout. This measures retention of detected regions.",
    }
    (out / "20-chart-regions.json").write_text(
        json.dumps({"summary": summary, "rows": results}, ensure_ascii=False, indent=2)
    )
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("references", "sources", "parser-results", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            evaluate(args.references, args.sources, args.parser_results, args.output),
            ensure_ascii=False,
        )
    )
