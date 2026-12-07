"""Replay frozen OCR into an isolated product checkout. No gold or network at assembly time."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

import pymupdf


def read_receipts(path):
    data = json.loads(path.read_text())
    result = {}
    for page in data["pages"]:
        key = (page["deck"], page["source_page"])
        if (
            key in result
            or hashlib.sha256(page["text"].encode()).hexdigest() != page["text_sha256"]
        ):
            raise ValueError(f"Duplicate or damaged receipt for {key}")
        result[key] = page
    return data["engine"], result


def assemble(checkout, pdf_root, receipt, supplemental, output):
    sys.path.insert(0, str(checkout.resolve()))
    from deeptutor.subjects import courseware_drafts, material_reader
    from tests.phase1 import helpers
    from tests.subject_workbench.conftest import workbench_client
    from tests.subject_workbench.test_mat1_upload import _upload

    engine, pages = read_receipts(receipt)
    extra_engine, extra = read_receipts(supplemental) if supplemental else (None, {})
    if supplemental and set(extra) != set(pages):
        raise ValueError("Arm C needs the same complete page set")
    rows = []
    with tempfile.TemporaryDirectory() as tmp, helpers.isolated_runtime(Path(tmp)) as admin:
        subject = helpers.make_subject(admin, "Courseware holdout")
        sid = subject.subject_id
        with (
            workbench_client() as client,
            patch("deeptutor.subjects.material_mutations._schedule_worker", new=lambda *_: None),
        ):
            pdfs = sorted(pdf_root.glob("*.pdf"))
            response = _upload(
                client,
                subject,
                [(pdf.name, pdf.read_bytes(), "application/pdf") for pdf in pdfs],
                kind="ppt",
            )
            if not response.is_success:
                raise ValueError(response.text)
            mids = {row["filename"]: row["material_id"] for row in response.json()["materials"]}
            for pdf in pdfs:
                mid = mids[pdf.name]
                record = material_reader.get_material(sid, mid)[1]
                with pymupdf.open(pdf) as doc:
                    courseware_drafts.begin(sid, record, total_pages=len(doc))
                    for index, pdf_page in enumerate(doc, 1):
                        key = (pdf.stem, index)
                        base = pages[key]
                        candidates = [(engine, base)]
                        if supplemental:
                            # The supplemental reading is an additional candidate. The initial full-page
                            # OCR remains latest to preserve the existing preference in the product.
                            candidates.insert(0, (extra_engine, extra[key]))
                        for provenance, item in candidates:
                            if (item["source_sha256"], item["image_sha256"]) != (
                                record["sha256"],
                                base["image_sha256"],
                            ):
                                raise ValueError("OCR came from another page or file")
                            fingerprint = hashlib.sha256(
                                json.dumps(provenance, sort_keys=True).encode()
                            ).hexdigest()
                            evidence = dict(
                                native_text=pdf_page.get_text(),
                                physical_page=index,
                                image_sha256=item["image_sha256"],
                                pdf_sha256=record["sha256"],
                                identity_basis="original_pdf",
                                model_fingerprint=fingerprint,
                                receipt_kind="plain",
                            )
                            courseware_drafts.record_page(
                                sid,
                                mid,
                                source_revision=record["revision"],
                                source_sha256=record["sha256"],
                                physical_page=index,
                                text=item["text"],
                                status="success",
                                evidence=evidence,
                            )
                snapshot = courseware_drafts.view(sid, mid)
                for page in snapshot["pages"]:
                    rows.append(
                        dict(
                            id=f"{pdf.stem}-{page['page']}",
                            deck=pdf.stem,
                            source_sha256=record["sha256"],
                            source_page=page["page"],
                            image_sha256=pages[(pdf.stem, page["page"])]["image_sha256"],
                            text=page["text"],
                            selected=page["selected"],
                            candidates=page["candidates"],
                            issues=page["issues"],
                            coverage_regions=page["coverage_regions"],
                        )
                    )
    if set(pages) != {(p["deck"], p["source_page"]) for p in rows}:
        raise ValueError("Extra pages in receipts")
    output.write_text(
        json.dumps(
            dict(engine=engine, supplemental=extra_engine, pages=rows), ensure_ascii=False, indent=2
        )
        + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--pdf-root", required=True, type=Path)
    parser.add_argument("--receipts", required=True, type=Path)
    parser.add_argument("--supplemental", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    assemble(args.checkout, args.pdf_root, args.receipts, args.supplemental, args.out)
