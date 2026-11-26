"""DL-03-03 deterministic alignment: content, order, regions and stale CAS."""

from __future__ import annotations

import uuid

from deeptutor.subjects import document_alignment, store, uploads
from tests.subject_workbench.test_document_pairs import (
    _materials,
    _pair,
    _pdf_bytes,
    _pptx_bytes,
    _release,
    _upload,
)


def _unit(fmt: str, number: int, text: str, *, hidden=None) -> dict:
    kind = "page" if fmt == "pdf" else "slide"
    return {
        "variant_id": f"v_{fmt}",
        "material_id": f"m_{fmt}",
        "material_revision": "rev",
        "source_sha256": "sha",
        "unit_id": f"v_{fmt}|{kind}:{number}",
        "physical_number": number,
        "unit_kind": kind,
        "hidden": hidden,
        "parse_signature": "parse",
        "text_signature": "text",
        "text_revision": "txt",
        "text": text,
        "structural_text": text,
    }


def _views(pdf: list[dict], pptx: list[dict]) -> dict:
    return {
        "source_set_digest": "dss_test",
        "coverage": "complete",
        "sources": {
            "pdf": {"coverage": "complete", "units": pdf},
            "pptx": {"coverage": "complete", "units": pptx},
        },
    }


def _sample_units():
    pdf = [
        _unit("pdf", 1, "Course cover 2026 introduction"),
        _unit("pdf", 2, "Topic A conditional probability definition formula P(A|B)"),
        _unit("pdf", 3, "Topic B total probability law\nTopic C Bayes theorem"),
        _unit("pdf", 4, "Topic D independent events"),
    ]
    pptx = [
        _unit("pptx", 1, "Topic A conditional probability definition formula P(A|B)"),
        _unit("pptx", 2, "Topic B total probability law"),
        _unit("pptx", 3, "Topic C Bayes theorem"),
        _unit("pptx", 4, "Topic D independent events"),
        _unit("pptx", 5, "Extra hidden appendix", hidden=True),
    ]
    return pdf, pptx


def _blocks():
    return {
        3: [
            {"text": "Topic B total probability law", "bbox": [0.1, 0.1, 0.9, 0.4]},
            {"text": "Topic C Bayes theorem", "bbox": [0.1, 0.5, 0.9, 0.9]},
        ]
    }


def test_content_alignment_handles_cover_group_order_and_missing():
    pdf, pptx = _sample_units()
    plan = document_alignment.plan_units(
        {"document_id": "doc_test"}, _views(pdf, pptx), pdf_blocks=_blocks()
    )
    summary = plan["summary"]
    assert summary["one_to_one"] == 2
    assert summary["many_to_one"] == 1
    assert summary["unmatched"] == 2
    assert summary["physical_units"] == 9

    mapped = [row for row in plan["units"] if row["relation"] != "unmatched"]
    # The cover insertion did not shift slide 1 onto page 1.
    first = next(row for row in mapped if row["relation"] == "one_to_one")
    assert [row["physical_number"] for row in first["sources"]] == [2, 1]
    group = next(row for row in plan["units"] if row["relation"] == "many_to_one")
    assert [row["physical_number"] for row in group["sources"]] == [3, 2, 3]
    bboxes = [row["bbox"] for row in group["sources"] if row["unit_kind"] == "page"]
    assert bboxes == [None]  # one physical page, two independently located parts
    assert [link['pdf_bbox'] for link in group['region_links']] == [
        [0.1, 0.1, 0.9, 0.4], [0.1, 0.5, 0.9, 0.9]]
    assert group["sources"][1]["unit_kind"] == "slide"
    # Every physical unit appears exactly once.
    seen = [(row["variant_id"], row["unit_id"]) for unit in plan["units"] for row in unit["sources"]]
    assert len(seen) == len(set(seen)) == 9
    assert {row["status"] for row in plan["units"]} == {"proposed"}


def test_multiple_slides_without_regions_stay_unresolved():
    pdf = [
        _unit("pdf", 1, "Topic A conditional probability"),
        _unit("pdf", 2, "Topic B total probability\nTopic C Bayes theorem"),
    ]
    pptx = [
        _unit("pptx", 1, "Topic A conditional probability"),
        _unit("pptx", 2, "Topic B total probability"),
        _unit("pptx", 3, "Topic C Bayes theorem"),
    ]
    plan = document_alignment.plan_units(
        {"document_id": "doc_test"}, _views(pdf, pptx), pdf_blocks={}
    )
    assert not any(row["relation"] in {"many_to_one", "one_to_many"} for row in plan["units"])
    page_two = next(
        row for row in plan["units"] if any(
            source["unit_kind"] == "page" and source["physical_number"] == 2
            for source in row["sources"]
        )
    )
    assert page_two["relation"] == "unmatched"
    assert page_two["status"] == "ambiguous"
    assert "ambiguous_candidates" in page_two["reasons"]


def test_duplicate_titles_and_bodies_are_not_auto_aligned():
    pdf = [_unit("pdf", 1, "Topic A identical body")]
    pptx = [
        _unit("pptx", 1, "Topic A identical body"),
        _unit("pptx", 2, "Topic A identical body"),
    ]
    plan = document_alignment.plan_units(
        {"document_id": "doc_test"}, _views(pdf, pptx), pdf_blocks={}
    )
    assert plan["summary"]["one_to_one"] == 0
    assert plan["summary"]["ambiguous"] >= 1
    assert all(
        row["status"] == "ambiguous"
        for row in plan["units"]
        if row["relation"] == "unmatched"
    )


def _real_pair(client, subject):
    pages = [
        "Chapter one: conditional probability. Definition and multiplication rule.",
        "Chapter two: total probability and Bayes theorem. Worked examples.",
    ]
    slides = [
        "Chapter one: conditional probability. Definition and multiplication rule.",
        "Chapter two: total probability and Bayes theorem. Worked examples.",
    ]
    rows = _upload(
        client,
        subject,
        [
            ("alignment.pdf", _pdf_bytes(pages), "application/pdf"),
            (
                "alignment.pptx",
                _pptx_bytes(slides),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ],
    )
    by_name = {row["filename"]: row for row in _materials(client, subject)}
    _release(subject)
    pair = _pair(
        client,
        subject,
        by_name["alignment.pdf"]["material_id"],
        by_name["alignment.pptx"]["material_id"],
    )
    assert pair.status_code == 201, pair.text
    return pair.json()


def test_plan_confirm_and_source_change_reject_old_confirmation(wb_client, wb_subject, no_worker):
    document = _real_pair(wb_client, wb_subject)
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{document['document_id']}"
    plan_response = wb_client.post(
        f"{base}/alignment/plan",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": document["collection_revision"],
            "expected_document_revision": document["revision"],
            "expected_alignment_revision": None,
        },
    )
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()
    assert plan["alignment"]["summary"]["one_to_one"] == 2
    assert plan["alignment"]["summary"]["unmatched"] == 0
    units = plan["alignment"]["units"]
    assert {
        source["variant_id"] for unit in units for source in unit["sources"]
    } == {row["variant_id"] for row in document["variants"]}

    confirmed = [
        {
            "logical_unit_id": unit["logical_unit_id"],
            "relation": unit["relation"],
            "status": "confirmed",
            "sources": [
                {
                    "variant_id": source["variant_id"],
                    "unit_id": source["unit_id"],
                    "bbox": source["bbox"],
                }
                for source in unit["sources"]
            ],
        }
        for unit in units
    ]
    save = wb_client.put(
        base + "/alignment",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": plan["collection_revision"],
            "expected_document_revision": plan["document"]["revision"],
            "expected_alignment_revision": plan["alignment"]["revision"],
            "source_set_digest": plan["alignment"]["source_set_digest"],
            "units": confirmed,
            "confirm": True,
        },
    )
    assert save.status_code == 200, save.text
    saved = save.json()
    assert saved["alignment"]["summary"]["confirmed"] == 2
    assert saved["document"]["state"] == "aligned"
    assert saved["document"]["effective_material_id"] is None

    read = wb_client.get(base + "/alignment").json()
    assert read["available"] is True
    assert read["stale"] is False
    assert read["alignment"]["summary"]["confirmed"] == 2

    # A second save based on the old alignment revision cannot overwrite the
    # confirmed mapping.
    stale_revision = wb_client.put(
        base + "/alignment",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": saved["collection_revision"],
            "expected_document_revision": saved["document"]["revision"],
            "expected_alignment_revision": plan["alignment"]["revision"],
            "source_set_digest": saved["alignment"]["source_set_digest"],
            "units": confirmed,
            "confirm": True,
        },
    )
    assert stale_revision.status_code == 409, stale_revision.text
    assert stale_revision.json()["error"]["code"] == "workbench_document_alignment_stale"

    # Changing the PDF bytes after confirmation makes the old digest stale and
    # the old confirmation cannot be saved again.
    from deeptutor.subjects import material_reader

    record = material_reader.get_material(
        wb_subject.subject_id, document["primary_material_id"]
    )[1]
    path = material_reader.resolve_material_file(wb_subject.subject_id, record)
    path.write_bytes(path.read_bytes() + b"\n% changed\n")
    rejected = wb_client.put(
        base + "/alignment",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": saved["collection_revision"],
            "expected_document_revision": saved["document"]["revision"],
            "expected_alignment_revision": saved["alignment"]["revision"],
            "source_set_digest": saved["alignment"]["source_set_digest"],
            "units": confirmed,
            "confirm": True,
        },
    )
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()["error"]["code"] == "workbench_document_alignment_stale"
    read_after = wb_client.get(base + "/alignment").json()
    assert read_after["stale"] is True


def test_many_to_one_regions_can_be_confirmed_with_real_bboxes(wb_client, wb_subject, no_worker):
    import pymupdf

    from tests.subject_workbench.test_document_pairs import (
        _materials,
        _pair,
        _pptx_bytes,
        _release,
        _upload,
    )

    document = pymupdf.open()
    page = document.new_page()
    page.insert_textbox(pymupdf.Rect(50, 50, 550, 150), "Topic B total probability law")
    page.insert_textbox(pymupdf.Rect(50, 350, 550, 450), "Topic C Bayes theorem")
    pdf_bytes = document.tobytes()
    document.close()
    rows = _upload(
        wb_client,
        wb_subject,
        [
            ("handout.pdf", pdf_bytes, "application/pdf"),
            (
                "slides.pptx",
                _pptx_bytes(["Topic B total probability law", "Topic C Bayes theorem"]),
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
            ),
        ],
    )
    by_name = {row["filename"]: row for row in _materials(wb_client, wb_subject)}
    _release(wb_subject)
    pair = _pair(
        wb_client,
        wb_subject,
        by_name["handout.pdf"]["material_id"],
        by_name["slides.pptx"]["material_id"],
    )
    assert pair.status_code == 201, pair.text
    pair_body = pair.json()
    base = f"/api/v1/subjects/{wb_subject.subject_id}/document-pairs/{pair_body['document_id']}"
    plan_response = wb_client.post(base + "/alignment/plan", json={
        "request_id": str(uuid.uuid4()), "expected_revision": pair_body["collection_revision"],
        "expected_document_revision": pair_body["revision"], "expected_alignment_revision": None,
    })
    assert plan_response.status_code == 200, plan_response.text
    plan = plan_response.json()
    group = next(unit for unit in plan["alignment"]["units"] if unit["relation"] == "many_to_one")
    assert [source["physical_number"] for source in group["sources"]] == [1, 1, 2]
    assert group["sources"][0]["bbox"] is None
    assert len(group['region_links']) == 2
    assert group['region_links'][0]['pdf_bbox'] != group['region_links'][1]['pdf_bbox']
    assert group["sources"][1]["bbox"] is None
    assert group["sources"][2]["bbox"] is None
    units = [
        {
            "logical_unit_id": unit["logical_unit_id"],
            "region_links": unit.get("region_links", []),
            "relation": unit["relation"],
            "status": "confirmed",
            "sources": [
                {"variant_id": source["variant_id"], "unit_id": source["unit_id"], "bbox": source["bbox"]}
                for source in unit["sources"]
            ],
        }
        for unit in plan["alignment"]["units"]
    ]
    saved = wb_client.put(base + "/alignment", json={
        "request_id": str(uuid.uuid4()), "expected_revision": plan["collection_revision"],
        "expected_document_revision": plan["document"]["revision"],
        "expected_alignment_revision": plan["alignment"]["revision"],
        "source_set_digest": plan["alignment"]["source_set_digest"],
        "units": units, "confirm": True,
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["document"]["state"] == "aligned"
    saved_group = next(unit for unit in body["alignment"]["units"] if unit["relation"] == "many_to_one")
    assert saved_group["status"] == "confirmed"
    assert saved_group["sources"][0]["bbox"] == group["sources"][0]["bbox"]
    assert saved_group['region_links'] == group['region_links']


def test_one_to_many_pages_require_and_keep_ordered_pdf_regions():
    pdf = [
        _unit("pdf", 1, "Topic A first half definition and multiplication rule"),
        _unit("pdf", 2, "Topic A second half worked example and conclusion"),
    ]
    slide_text = (
        "Topic A first half definition and multiplication rule\n"
        "Topic A second half worked example and conclusion"
    )
    pptx = [_unit("pptx", 1, slide_text)]
    blocks = {
        1: [{"text": "Topic A first half definition and multiplication rule", "bbox": [0.05, 0.05, 0.9, 0.45]}],
        2: [{"text": "Topic A second half worked example and conclusion", "bbox": [0.05, 0.5, 0.9, 0.95]}],
    }
    plan = document_alignment.plan_units(
        {"document_id": "doc_test"}, _views(pdf, pptx), pdf_blocks=blocks
    )
    assert plan["summary"]["one_to_many"] == 1
    unit = next(row for row in plan["units"] if row["relation"] == "one_to_many")
    assert [source["physical_number"] for source in unit["sources"]] == [1, 2, 1]
    assert unit["sources"][0]["bbox"] == [0.05, 0.05, 0.9, 0.45]
    assert unit["sources"][1]["bbox"] == [0.05, 0.5, 0.9, 0.95]
    assert unit["sources"][2]["bbox"] is None


def test_cross_discipline_synthetic_gold_uses_content_not_subject_dictionaries():
    # The algorithm has no subject dictionary, course name, chapter name or
    # page-number rule.  These four unrelated domains exercise only content
    # correspondence: mathematics, statistics, chemistry/units and history/table.
    pairs = [
        (
            "Integral of x squared. Power rule: integral x^2 dx equals x^3/3 plus C.",
            "Integral of x squared. Power rule: integral x^2 dx equals x^3/3 plus C.",
        ),
        (
            "Conditional probability P(A|B). Multiplication rule and Bayes theorem.",
            "Conditional probability P(A|B). Multiplication rule and Bayes theorem.",
        ),
        (
            "Reaction stoichiometry. 2 mol H2 plus 1 mol O2 yields 2 mol H2O; molar mass g/mol.",
            "Reaction stoichiometry. 2 mol H2 plus 1 mol O2 yields 2 mol H2O; molar mass g/mol.",
        ),
        (
            "史料辨析表：年份、出处、作者与可信度；同一事件的不同记载并列。",
            "史料辨析表：年份、出处、作者与可信度；同一事件的不同记载并列。",
        ),
    ]
    pdf = [_unit("pdf", index + 1, left) for index, (left, _right) in enumerate(pairs)]
    pptx = [_unit("pptx", index + 1, right) for index, (_left, right) in enumerate(pairs)]
    plan = document_alignment.plan_units(
        {"document_id": "doc_cross_discipline"}, _views(pdf, pptx), pdf_blocks={}
    )
    assert plan["summary"]["one_to_one"] == 4
    assert plan["summary"]["unmatched"] == 0
    assert all(row["status"] == "proposed" for row in plan["units"])
    assert {
        tuple(source["physical_number"] for source in row["sources"])
        for row in plan["units"]
    } == {(1, 1), (2, 2), (3, 3), (4, 4)}


def test_equal_count_repeated_text_and_swap_keep_numbered_suggestions():
    same_version = {"variants":[{"relationship":"same_content"},{"relationship":"same_content"}]}
    first, second = "Electrolytes and the electric charge on individual ions", "Ancient treaties and the transfer of territory"
    pages = ["Overview\n"+first, "Overview\n"+second, "Overview", ""]
    slides = [pages[1], pages[0], pages[2], ""]
    result = document_alignment.plan_units(same_version, _views(
        [_unit("pdf",i,t) for i,t in enumerate(pages,1)],[_unit("pptx",i,t) for i,t in enumerate(slides,1)]))
    assert [[s["physical_number"] for s in u["sources"]] for u in result["units"]] == [[i,i] for i in range(1,5)]
    assert [u["evidence"][0].get("alternative_slide") for u in result["units"]] == [2,1,None,None]
    assert all(u["status"]=="ambiguous" for u in result["units"])
