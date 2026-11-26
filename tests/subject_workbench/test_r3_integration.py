"""SUB-R3-08: full synthetic course from files to guide and review consumption."""

from __future__ import annotations

import json
from pathlib import Path
import uuid

from deeptutor.services.pdf import review_guide
from deeptutor.subjects import (
    export_bundle,
    knowledge_points,
    material_catalog,
    question_links,
    study_index,
    uploads,
)
from tests.subject_workbench.test_source_anchors import _write_parse_cache
from tests.subject_workbench.test_study_jobs import (
    _fake_model,
    _release,
    _run_build,
    _upload,
)

FIXTURES = Path(__file__).parent / "fixtures/r3"


def _upload_pdf(client, subject, fixtures: dict):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("slides.pdf", b"%PDF-1.4 synthetic R3 slides", "application/pdf"))],
        data={"kind": "ppt", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    _release(subject)
    rows = client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
    row = next(item for item in rows if item["filename"] == "slides.pdf")
    _write_parse_cache(subject, "slides.pdf", "ppt", fixtures["slides_blocks"])
    return row


def _upload_scan(client, subject):
    revision = client.get(f"/api/v1/subjects/{subject.subject_id}").json()["revision"]
    response = client.post(
        f"/api/v1/subjects/{subject.subject_id}/materials/upload",
        files=[("files", ("scan.pdf", b"%PDF-1.4 no existing parse artifact", "application/pdf"))],
        data={"kind": "textbook", "request_id": str(uuid.uuid4()), "expected_revision": revision},
    )
    assert response.status_code == 202, response.text
    _release(subject)
    rows = client.get(f"/api/v1/subjects/{subject.subject_id}/materials?limit=100").json()["items"]
    return next(item for item in rows if item["filename"] == "scan.pdf")


def _set_exam_year(subject, material_id: str, year: int | None, term: str | None) -> None:
    catalog = material_catalog.read_catalog(subject.subject_id)
    row = next(item for item in catalog["materials"] if item["material_id"] == material_id)
    row["exam_year"] = year
    row["term"] = term
    material_catalog.json_store.atomic_write_object(material_catalog.catalog_path(subject.subject_id), catalog)


def _truth_window(names: list[str]):
    async def fake(window, *, max_tokens, subject_id):
        blocks = window["blocks"]
        concepts = []
        for block in blocks:
            text = str(block["text"])
            if "知识点：" in text:
                name = text.split("知识点：", 1)[1].strip()
                if not any(item["name"] == name for item in concepts):
                    concepts.append({"name": name, "quote": text, "block_id": block["id"], "aliases": []})
        concept_names = [item["name"] for item in concepts]
        questions = []
        for index, block in enumerate(blocks):
            text = str(block["text"])
            if not text.startswith("例"):
                continue
            refs = [{"block_id": block["id"], "quote": text}]
            question_text = text
            if index + 1 < len(blocks) and str(blocks[index + 1]["text"]).startswith("（续）"):
                following = blocks[index + 1]
                refs.append({"block_id": following["id"], "quote": str(following["text"])})
                question_text += "\n" + str(following["text"])
            answer = None
            for following in blocks[index + 1:index + 2]:
                value = str(following["text"])
                if value.startswith("答案："):
                    answer = value
            incomplete = any(
                marker in str(row["text"])
                for row in blocks
                for marker in ("答案缺失", "本题源文没有")
            )
            questions.append({
                "number": text.split(" ", 1)[0],
                "text": question_text,
                "source_refs": refs,
                "concept_names": concept_names,
                "question_type": "计算/证明题",
                "source_answer": answer,
                "source_analysis": None,
                "extraction_status": "incomplete" if incomplete else "complete",
            })
        signals = []
        for block in blocks:
            text = str(block["text"])
            for claim in ("必考", "不考"):
                if claim == "不考" and "考不考" in text:
                    continue
                if claim in text:
                    signals.append({
                        "claim": "required" if claim == "必考" else "excluded",
                        "quote": text,
                        "block_id": block["id"],
                        "term": "2026秋",
                        "exam_year": None,
                        "concept_names": concept_names,
                    })
        return {"concepts": concepts, "questions": questions, "relations": [], "exam_signals": signals}

    return fake


def test_full_synthetic_course_has_verifiable_guide_wrong_links_and_review_sources(
    wb_client, wb_subject, no_worker, monkeypatch
):
    truth = json.loads((FIXTURES / "truth_table.json").read_text(encoding="utf-8"))
    fixtures = {
        "slides_blocks": json.loads((FIXTURES / "slides_blocks.json").read_text(encoding="utf-8"))
    }
    rows = {}
    for name, kind in (
        ("textbook_ch1.txt", "textbook"),
        ("textbook_ch2.txt", "textbook"),
        ("assignment.txt", "assignment"),
        ("exam_2024.txt", "past_exam"),
        ("exam_2025.txt", "past_exam"),
        ("exam_unknown.txt", "past_exam"),
        ("lecture.txt", "other"),
    ):
        rows[name] = _upload(
            wb_client, wb_subject, name, (FIXTURES / name).read_text(encoding="utf-8"), kind=kind
        )
    rows["slides.pdf"] = _upload_pdf(wb_client, wb_subject, fixtures)
    rows["scanned.pdf"] = _upload_scan(wb_client, wb_subject)
    _set_exam_year(wb_subject, rows["exam_2024.txt"]["material_id"], 2024, "2024秋")
    _set_exam_year(wb_subject, rows["exam_2025.txt"]["material_id"], 2025, "2025秋")
    _set_exam_year(wb_subject, rows["exam_unknown.txt"]["material_id"], None, None)
    _set_exam_year(wb_subject, rows["lecture.txt"]["material_id"], None, "2026秋")

    existing = knowledge_points.add_point(wb_subject.subject_id, name="条件概率")
    material_ids = [row["material_id"] for row in rows.values()]
    _fake_model(monkeypatch)
    job_id, job = _run_build(
        wb_subject, material_ids, monkeypatch, _truth_window(list(rows))
    )
    assert job["status"] == "completed", job
    index = study_index.read_index(wb_subject.subject_id)
    assert index is not None
    assert job["coverage"]["state"] == "partial"

    concept_ids = {row["name"]: row["concept_id"] for row in index["concepts"]}
    for expected in truth["concepts"]:
        assert expected["name"] in concept_ids
    assert concept_ids["条件概率"] == existing["id"]
    assert len(index["questions"]) == 6
    example_one = [
        row for row in index["questions"] if row["number"] == "例1"
    ]
    assert len({row["question_id"] for row in example_one}) == 6
    ch1 = next(row for row in index["questions"] if row["material_id"] == rows["textbook_ch1.txt"]["material_id"])
    ch2 = next(row for row in index["questions"] if row["material_id"] == rows["textbook_ch2.txt"]["material_id"])
    assert ch1["text"] == truth["questions"][0]["text"]
    assert ch2["text"] == truth["questions"][1]["text"]
    assert ch2["source_answer"] == "答案：3.5"
    assert ch1["source_answer"] is None
    slides_question = next(
        row for row in index["questions"] if row["material_id"] == rows["slides.pdf"]["material_id"]
    )
    assert slides_question["text"] == truth["questions"][2]["text"]
    assert len(slides_question["source_refs"]) == 2
    assert slides_question["extraction_status"] == "incomplete"
    assert [row["page"] for row in slides_question["source_refs"]] == [2, 3]
    assert slides_question["source_answer"] is None

    # A known-year and an unknown-year past paper stay different material facts.
    detail_2024 = study_index.get_question_detail(
        wb_subject.subject_id,
        next(row["question_id"] for row in index["questions"] if row["material_id"] == rows["exam_2024.txt"]["material_id"]),
    )
    assert detail_2024["source_material"]["kind"] == "past_exam"
    assert detail_2024["source_material"]["exam_year"] == 2024
    detail_unknown = study_index.get_question_detail(
        wb_subject.subject_id,
        next(row["question_id"] for row in index["questions"] if row["material_id"] == rows["exam_unknown.txt"]["material_id"]),
    )
    assert detail_unknown["source_material"]["exam_year"] is None

    signals = {row["claim"]: row for row in index["exam_signals"]}
    assert signals["required"]["quote"] == "同学们，条件概率这个知识点必考。"
    assert signals["excluded"]["quote"] == "去年考过条件概率，但今年不考。"
    assert signals["excluded"]["speaker_verified"] is False
    # Confirm the classroom signal so its bounded source reaches review/chat.
    reviewed = study_index.review_signal(
        wb_subject.subject_id,
        signals["excluded"]["signal_id"],
        review_state="confirmed",
        expected_revision=index["revision"],
        request_id=str(uuid.uuid4()),
    )
    assert reviewed["review_state"] == "confirmed"
    summary = study_index.context_summary(wb_subject.subject_id)
    assert "exam_signal" in summary
    assert "/sources/src_" in summary
    assert len(summary) <= 8000
    assert "2026秋" in summary and "excluded" in summary  # explicit scope and negation survive consumption

    # Source-question → wrong book keeps zero attempts, while the legacy wrong
    # book and knowledge-point ID are unchanged.
    links_revision = question_links.read_links(wb_subject.subject_id)["revision"]
    added = question_links.add_question_as_wrong(
        wb_subject.subject_id,
        ch1["question_id"],
        expected_revision=links_revision,
        request_id=str(uuid.uuid4()),
    )
    assert added["entry"]["attempts"] == []
    assert added["attempts_added"] == 0
    assert knowledge_points.get_point(wb_subject.subject_id, existing["id"])["name"] == "条件概率"

    # The actual review pipeline receives the confirmed relation, with sources.
    data = review_guide._aggregate(wb_subject.subject_id, "2026秋")
    assert data["study_relations"]
    assert "exam_signal" in data["study_relations"]
    assert "/sources/src_" in review_guide._format_input(data)

    # Export the published whitelist and prove private work is absent.
    uploads.reset_registry_for_tests()
    exported = export_bundle.export_subject_bundle(wb_subject.subject_id)
    import zipfile

    with zipfile.ZipFile(exported["zip_path"]) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        assert "learning/study_index.json" in names
        assert "learning/question_links.json" in names
        assert not any("study_index_work" in name or "study_index_requests" in name for name in names)
        payload = json.loads(archive.read("learning/study_index.json"))
        assert len(payload["questions"]) == 6
        assert any(row["review_state"] == "confirmed" for row in payload["relations"])
