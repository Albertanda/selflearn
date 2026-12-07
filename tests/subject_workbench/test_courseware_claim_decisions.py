"""Independent crop answers retain their original identities through manual publication."""

import uuid

import pytest

from deeptutor.subjects import (
    courseware_drafts as drafts,
)
from deeptutor.subjects import (
    courseware_figure_recovery as recovery,
)
from deeptutor.subjects import (
    courseware_figures as figures,
)
from deeptutor.subjects import (
    courseware_publication as pub,
)
from deeptutor.subjects import (
    material_text,
    study_extract,
)
from tests.subject_workbench.test_courseware_confirmation import course

BOX = [0.1, 0.2, 0.8, 0.9]


def candidate_pair(sid, mid, rec):
    parent = figures.validate_reply(
        {
            "kind": "diagram",
            "objects": [
                {"id": "a", "label": "A", "bbox": [0.1, 0.1, 0.2, 0.2]},
            ],
        },
        source_sha256=rec["sha256"],
        page=1,
        bbox=BOX,
        image_sha256="a" * 64,
    )
    parent["delivery_status"] = "cached"
    figures.write_result(sid, mid, parent)
    children = []
    for idx, goal in enumerate(["Compare peaks", "Compare dates"], 1):
        item = dict(
            parent,
            review_question=goal,
            focus_review={
                "version": 2,
                "questions": [
                    {"id": "q", "text": goal, "status": "partial"},
                    {
                        "id": "r",
                        "text": "Which interval is shaded?",
                        "zh": "哪段区间有阴影？",
                        "status": "unanswered",
                    },
                ],
                "claims": [
                    {
                        "text": "Second trace peaks later",
                        "claim_id": "first",
                        "question_id": "q",
                        "location_status": "review",
                        "evidence": [{"role": "end", "bbox": [0, 0, 0.5, 0.5]}],
                    },
                    {
                        "text": "Unfounded plateau inference",
                        "claim_id": "second",
                        "question_id": "q",
                        "adoptable": False,
                        "location_status": "review",
                        "evidence": [],
                    },
                ],
            },
            recovered_receipt={"cache_key": str(idx) * 64, "previous_revision": parent["revision"]},
        )
        assert recovery.alternate(sid, mid, parent, save=item)
        assert recovery.alternate(sid, mid, parent, save=item)
        children.append(item)
    assert len(recovery.alternatives(sid, mid, parent)) == 2
    return parent, children


def test_adopt_one_crop_claim_retry_conflict_publish_and_inherit(wb_client, wb_subject, no_worker):
    sid, mid, rec, url = course(wb_client, wb_subject)
    parent, children = candidate_pair(sid, mid, rec)
    revision = wb_client.get(url).json()["revision"]
    details = wb_client.get(url + "/pages/1/details", params={"revision": revision}).json()
    items = details["figure_alternatives"][parent["figure_id"]]
    assert len(items) == 2 and not details["historical_figure_alternatives"]
    selected = items[0]
    a, b = selected["claims"]
    assert a["question"] in {"Compare dates", "Compare peaks"} and a["location_status"] == "coarse"
    decision = dict(
        figure_id=parent["figure_id"],
        revision=parent["revision"],
        action="adopt_claim",
        candidate_id=selected["candidate_id"],
        claim_id=a["claim_id"],
        source_reviewed=True,
    )

    def patch(rev, dec, rid=None):
        return wb_client.patch(
            url + "/pages/1",
            json=dict(expected_revision=rev, request_id=rid or str(uuid.uuid4()), figures=[dec]),
        )

    assert not patch(revision, dict(decision, claim_id=b["claim_id"])).is_success
    assert not patch(
        revision, dict(decision, claim_id=b["claim_id"], action="correct_claim", text=b["text"])
    ).is_success
    assert a["adoption_mode"] == "review_source" and a["review_bbox"] == BOX
    assert a["bbox"] is None and not b["adoptable"]
    assert not patch(
        revision, {k: v for k, v in decision.items() if k != "source_reviewed"}
    ).is_success
    assert not patch(revision, dict(decision, source_reviewed=False)).is_success
    rid = str(uuid.uuid4())
    adopted = patch(revision, decision, rid)
    assert adopted.is_success, adopted.text
    rev2 = adopted.json()["revision"]
    old_revisions = material_text.read_state(sid)["materials"]
    assert patch(revision, decision, rid).json()["revision"] == rev2
    assert patch(revision, dict(decision, action="revoke_claim"), rid).status_code == 409
    assert patch(revision, decision).status_code == 409
    edited = patch(rev2, dict(decision, action="correct_claim", text="Reviewed second peak"))
    assert edited.is_success, edited.text
    undone = patch(edited.json()["revision"], dict(decision, action="revoke_claim"))
    assert (
        undone.is_success
        and not undone.json()["pages"][0]["figure_edits"][parent["figure_id"]]["claim_reviews"]
    )
    final = patch(undone.json()["revision"], decision)
    assert final.is_success and old_revisions == material_text.read_state(sid)["materials"]
    published = wb_client.post(
        url + "/confirm",
        json={
            "expected_revision": final.json()["revision"],
            "accept_partial": True,
            "request_id": str(uuid.uuid4()),
        },
    )
    assert published.is_success, published.text
    rev = published.json()["text_revision"]
    assert not published.json()["indexed"]
    blocks = material_text.read_revision(sid, mid, rev)["blocks"]
    assert not any("Unfounded plateau inference" in r["text"] for r in blocks)
    (block,) = (r for r in blocks if a["text"] in r["text"])
    assert pub.guarded(block) and "第 1 页" in block["text"] and "精确位置待核对" in block["text"]
    assert a["question"] in block["text"] and block["text"].count("哪段区间有阴影？") == 1
    assert sum(item["text"].count("哪段区间有阴影？") for item in blocks) == 1
    stored = drafts.json_store.read_object(drafts._root(sid, mid) / (rev + ".json"), default={})
    (entry,) = stored["pages"][0]["figures"]
    assert entry["claim_blocks"][a["claim_id"]] == block["id"]
    assert (
        entry["decision"]["claim_reviews"][a["claim_id"]]["image_sha256"] == parent["image_sha256"]
    )
    manifest = material_text.prepare_index_source(sid, rec["kb_name"], material_ids=[mid])
    file = material_text.read_index_source(
        manifest["manifest"].parent, subject_id=sid, kb_name=rec["kb_name"]
    )["files"][rec["filename"]]
    assert any(
        u.get("semantic_pending") and u["text"] == block["text"] for u in file["source_units"]
    )
    src = study_extract.source_materials(sid, [mid])[0]
    window = study_extract.plan_material_windows(
        src["blocks"], context_window=None, max_tokens=2048
    )[0]
    model_answer = {
        "questions": [
            {
                "text": a["text"],
                "source_answer": a["text"],
                "extraction_status": "complete",
                "source_refs": [{"block_id": block["id"], "quote": a["text"]}],
            }
        ],
        "concepts": [],
    }
    result = study_extract.build_material_result(sid, src, [window], {0: model_answer})
    card = next(q for q in result["questions"] if q["source_refs"][0]["block_id"] == block["id"])
    assert card["source_answer"] is None and card["text"] == block["text"]


def test_stale_evidence_is_visible_only_in_history(wb_client, wb_subject, no_worker):
    sid, mid, rec, url = course(wb_client, wb_subject)
    parent, children = candidate_pair(sid, mid, rec)
    bad = dict(children[0], image_sha256="b" * 64)
    assert not recovery.alternate(sid, mid, parent, save=bad)
    bad["recovered_receipt"] = {
        **bad["recovered_receipt"],
        "parent_evidence": {k: parent[k] for k in ("figure_id", "bbox", "image_sha256")},
    }
    assert not recovery.alternate(sid, mid, parent, save=bad)
    diff = figures.validate_reply(
        {"kind": "chart"}, source_sha256=rec["sha256"], page=1, bbox=BOX, image_sha256="b" * 64
    )
    figures.write_result(sid, mid, diff)
    rev = wb_client.get(url).json()["revision"]
    details = wb_client.get(url + "/pages/1/details", params={"revision": rev}).json()
    assert not details["figure_alternatives"]
    history = details["historical_figure_alternatives"]
    assert len(history) == 2 and all(not h["applicable"] for h in history)
    r = wb_client.patch(
        url + "/pages/1",
        json={
            "expected_revision": rev,
            "request_id": str(uuid.uuid4()),
            "figures": [
                {
                    "figure_id": diff["figure_id"],
                    "revision": diff["revision"],
                    "action": "adopt_claim",
                    "candidate_id": history[0]["candidate_id"],
                    "claim_id": history[0]["claims"][0]["claim_id"],
                }
            ],
        },
    )
    assert r.status_code == 409


def test_answered_question_keeps_unselected_sibling_and_coarse_panel():
    from deeptutor.subjects import courseware_figure_candidates as candidates

    figure = figures.validate_reply(
        {"kind": "chart"}, source_sha256="a" * 64, image_sha256="b" * 64, page=1, bbox=BOX
    )
    rows = [
        {
            "text": text,
            "claim_id": text,
            "question_id": "q",
            "location_status": "review",
            "adoption_mode": "review_source",
            "evidence_scope": "panel",
            "review_bbox": [0, 0.5, 1, 1],
            "evidence": [],
        }
        for text in ("first", "second")
    ]
    figure["focus_review"] = {
        "questions": [{"id": "q", "status": "answered", "text": "Compare both directions."}],
        "claims": rows,
    }
    opt = candidates.project(figure, applicable=True)
    a, b = opt["claims"]
    assert a["review_bbox"] == pytest.approx([BOX[0], (BOX[1] + BOX[3]) / 2, BOX[2], BOX[3]])
    assert a["bbox"] is None and a["location_status"] == "coarse"
    chosen = [
        dict(
            c,
            candidate_id=opt["candidate_id"],
            candidate_questions=candidates._question_snapshot(opt),
        )
        for c in (a, b)
    ]
    assert candidates.pending_questions(figure, chosen[:1]) == ["Compare both directions."]
    assert candidates.claim_questions(None, None, figure, chosen[:1])[a["claim_id"]] == [
        "Compare both directions."
    ]
    assert candidates.pending_questions(figure, chosen) == []
    assert candidates.claim_questions(None, None, figure, chosen)[a["claim_id"]] == []


def test_withdraw_previous_choice_if_local_evidence_rules_stop_admitting_it(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import courseware_figure_candidates as candidates
    from deeptutor.subjects import courseware_focus_evidence as evidence

    sid, mid, rec, url = course(wb_client, wb_subject)
    parent, _ = candidate_pair(sid, mid, rec)
    choice = candidates.options(sid, mid, parent)[0]
    selected = choice["claims"][0]
    revision = wb_client.get(url).json()["revision"]
    operation = {
        "figure_id": parent["figure_id"],
        "revision": parent["revision"],
        "candidate_id": choice["candidate_id"],
        "claim_id": selected["claim_id"],
        "action": "adopt_claim",
        "source_reviewed": True,
    }

    def change(rev, decision):
        return wb_client.patch(
            url + "/pages/1",
            json={"request_id": str(uuid.uuid4()), "expected_revision": rev, "figures": [decision]},
        )

    saved = change(revision, operation)
    assert saved.is_success, saved.text
    revision = saved.json()["revision"]
    # The source and the raw candidate remain current; the local verifier rejects
    # its interpretation. An existing decision must remain inspectable and revocable.
    monkeypatch.setattr(evidence, "recheck_stored_scope", lambda review: dict(review, claims=[]))
    details = wb_client.get(url + "/pages/1/details", params={"revision": revision}).json()
    historical = [
        c for o in details["figure_alternatives"][parent["figure_id"]] for c in o["claims"]
    ]
    assert len(historical) == 1
    assert historical[0]["historical_decision"] and not historical[0]["adoptable"]
    assert historical[0]["claim_id"] == selected["claim_id"]
    assert not change(revision, operation).is_success
    undone = change(revision, dict(operation, action="revoke_claim"))
    assert (
        undone.is_success
        and not undone.json()["pages"][0]["figure_edits"][parent["figure_id"]]["claim_reviews"]
    )


@pytest.mark.parametrize("only_diagnostic", [True, False])
def test_same_response_older_assessment_cannot_bypass_new_rejection(
    wb_client, wb_subject, no_worker, only_diagnostic
):
    from deeptutor.subjects import courseware_figure_candidates as candidates
    from deeptutor.subjects.courseware_focus import ASSESSMENT_REVISION
    from deeptutor.subjects.courseware_focus_evidence import SCOPE_VERSION

    sid, mid, rec, url = course(wb_client, wb_subject)
    parent, samples = candidate_pair(sid, mid, rec)
    wire, raw = "e" * 64, "c" * 64

    def reading(key, response, scope, text):
        item = dict(samples[0])
        review = dict(item["focus_review"], scope_version=scope)
        review["claims"] = [dict(review["claims"][0], text=text)]
        receipt = dict(item["recovered_receipt"], cache_key=key, raw_sha256=response)
        item.update(review_question="Comparison", focus_review=review, recovered_receipt=receipt)
        assert candidates.save(sid, mid, parent, item)
        return candidates.project(item, applicable=True)

    old = reading(wire, raw, 2, "Unsupported old direction")
    other = reading("a" * 64, raw, 2, "Different request")
    alternate = reading(wire, "b" * 64, 2, "Different raw response")

    def change(option, action="adopt_claim", text=None):
        revision = wb_client.get(url).json()["revision"]
        decision = dict(
            figure_id=parent["figure_id"],
            revision=parent["revision"],
            action=action,
            candidate_id=option["candidate_id"],
            claim_id=option["claims"][0]["claim_id"],
            source_reviewed=True,
        )
        if text is not None:
            decision["text"] = text
        return wb_client.patch(
            url + "/pages/1",
            json=dict(expected_revision=revision, request_id=str(uuid.uuid4()), figures=[decision]),
        )

    assert change(old).is_success
    if only_diagnostic:
        state = drafts._state(sid, mid)
        state["pages"]["1"].setdefault("focus_reviews", {})[wire] = {
            "assessment_version": ASSESSMENT_REVISION,
            "cache_key": wire,
            "receipt_sha256": raw,
            "questions": [{"id": "q", "text": "Comparison", "status": "unanswered"}],
        }
        drafts._save(sid, mid, state)
    else:
        # New reading of this wire response supports a different claim only.
        reading(wire, raw, SCOPE_VERSION, "Verifiable position")
    revision = wb_client.get(url).json()["revision"]
    detail = wb_client.get(url + "/pages/1/details", params={"revision": revision}).json()
    options = {o["candidate_id"]: o for o in detail["figure_alternatives"][parent["figure_id"]]}
    historical = options[old["candidate_id"]]
    key = historical["claims"][0]["claim_id"]
    assert historical["superseded_assessment"] and not historical["claims"][0]["adoptable"]
    assert key in detail["figure_edits"][parent["figure_id"]]["claim_reviews"]
    assert change(old, "revoke_claim").is_success
    assert not change(old).is_success
    assert not change(old, "correct_claim", old["claims"][0]["text"]).is_success
    assert change(old, "correct_claim", "The feature lies below the anchor on the page").is_success
    for independent in (other, alternate):
        assert options[independent["candidate_id"]]["claims"][0]["adoptable"]
        assert change(independent).is_success
