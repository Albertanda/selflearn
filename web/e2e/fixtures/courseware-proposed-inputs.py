"""Seed a local draft and a color grid in the throwaway S15 browser workspace."""

import io
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from pptx import Presentation
from pptx.util import Inches
import pymupdf

root, sid, stage = Path.cwd().resolve(), sys.argv[1], Path(sys.argv[2]).resolve()
assert (
    root.parent.name.startswith("selflearn-s15-")
    and root.name == "src"
    and root == Path(os.environ["DEEPTUTOR_HOME"]).resolve()
)
sys.path.insert(0, str(root))
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import subject_workbench, subjects
from deeptutor.subjects import (
    courseware_drafts as drafts,
)
from deeptutor.subjects import (
    courseware_preparation as prep,
)
from deeptutor.subjects import (
    store,
    workbench_jobs,
)

assert store.subject_dir(sid).resolve().is_relative_to(root / "data")
app = FastAPI()
app.include_router(subjects.router, prefix="/api/v1/subjects")
app.include_router(subject_workbench.router, prefix="/api/v1/subjects")


def prepare(mid):
    rec = drafts._record(sid, mid)
    pdf, info = prep.reference_pdf(sid, rec)
    drafts.begin(sid, rec, total_pages=1)
    with pymupdf.open(pdf) as doc:
        source_text = doc[0].get_text()
    drafts.record_page(
        sid,
        mid,
        source_revision=rec["revision"],
        source_sha256=rec["sha256"],
        physical_page=1,
        status="success",
        slide_id=info["slide_ids"][0],
        text=source_text,
        evidence={"pdf_sha256": info["pdf_sha256"]},
    )
    return mid, pdf


with (
    TestClient(app) as client,
    patch("deeptutor.subjects.material_mutations._schedule_worker", return_value=None),
):
    with pymupdf.open() as doc:
        page = doc.new_page()
        for j in range(3):
            page.insert_text((56, 216 + j * 12), "Group " + str(j + 1), fontsize=8)
            for i in range(5):
                x, y = 125 + i * 17, 210 + j * 12
                page.draw_rect(
                    (x, y, x + 15, y + 10), color=None, fill=(0.1 if i % 2 else 0.55, 0.4, 0.65)
                )
        page.insert_text((126, 259), "Figure 1. Cycle intervals", fontsize=8)
        grid_bytes = doc.tobytes()
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(2))
    box.text_frame.text = "Source evidence\nIndependently matched layout"
    buf = io.BytesIO()
    slides.save(buf)
    base = "/api/v1/subjects/" + sid
    response = client.post(
        base + "/materials/upload",
        files=[
            ("files", ("Cycle.pdf", grid_bytes, "application/pdf")),
            (
                "files",
                (
                    "Source.pptx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                ),
            ),
        ],
        data={
            "kind": "ppt",
            "expected_revision": client.get(base).json()["revision"],
            "request_id": str(uuid4()),
        },
    )
    assert response.status_code == 202, response.text
    job = response.json()["job"]
    workbench_jobs.request_cancel(sid, job["job_id"], expected_revision=job["revision"])
    grid, mid = (row["material_id"] for row in response.json()["materials"])
    prepare(grid)
    _, pdf = prepare(mid)
    (stage / "comparison.pdf").write_bytes(pdf.read_bytes())
(stage / "materials.json").write_text(
    json.dumps({"grid": grid, "reference": mid, "sid": sid}, ensure_ascii=False)
)
