"""User-authored excerpts stay bound to one received passage and source crop."""

import hashlib
import uuid

from deeptutor.subjects import courseware_figure_candidates as candidates
from deeptutor.subjects import material_text
from tests.subject_workbench.test_courseware_claim_decisions import candidate_pair
from tests.subject_workbench.test_courseware_confirmation import course


def test_excerpt_is_a_separate_revocable_human_observation(wb_client, wb_subject, no_worker):
    sid, mid, rec, url = course(wb_client, wb_subject)
    parent, (child, _) = candidate_pair(sid, mid, rec)
    raw = "📷深色线延伸。可能分叉，像湾口；末端不清。"
    digest = hashlib.sha256(raw.encode()).hexdigest()
    context = {
        "receipt_sha256": digest,
        "context": raw,
        "spans": [{"start": 0, "end": len(raw), "text": raw}],
    }
    review = dict(
        child["focus_review"],
        excerptable=[{"excerpt_id": "a" * 64, "question_id": "q", "source_quote": context}],
    )
    receipt = dict(child["recovered_receipt"], raw_sha256=digest)
    child = dict(child, focus_review=review, recovered_receipt=receipt)
    assert candidates.save(sid, mid, parent, child)
    cid = candidates.project(child, applicable=True)["candidate_id"]

    def details():
        rev = wb_client.get(url + "/summary").json()["revision"]
        return wb_client.get(url + "/pages/1/details", params={"revision": rev}).json()

    def change(rev, op, rid=None):
        return wb_client.patch(
            url + "/pages/1",
            json={
                "expected_revision": rev,
                "request_id": rid or str(uuid.uuid4()),
                "figures": [
                    dict(
                        figure_id=parent["figure_id"],
                        revision=parent["revision"],
                        candidate_id=cid,
                        **op,
                    )
                ],
            },
        )

    rev = details()["revision"]
    action = dict(
        action="excerpt_claim",
        excerpt_id="a" * 64,
        start=1,
        end=6,
        text="核图确认线状地物向右下弯伸。",
        source_reviewed=True,
    )
    for changes in [
        dict(start=0, end=len(raw) + 1),
        dict(start=5, end=4),
        dict(excerpt_id="x"),
        dict(text=" "),
        dict(source_reviewed=False),
    ]:
        assert not change(rev, dict(action, **changes)).is_success
    assert details()["revision"] == rev
    rid = str(uuid.uuid4())
    save = change(rev, action, rid)
    assert save.is_success, save.text
    assert change(rev, action, rid).json() == save.json()
    assert not change(rev, dict(action, text="另一种人工读法"), rid).is_success

    d = details()
    rows = d["figure_edits"][parent["figure_id"]]["claim_reviews"]
    ((key, saved),) = rows.items()
    assert saved["origin"] == "manual_excerpt" and saved["text"] == action["text"]
    assert saved["source_quote"] == dict(context, spans=[{"start": 1, "end": 6, "text": raw[1:6]}])
    option = next(
        o for o in d["figure_alternatives"][parent["figure_id"]] if o["candidate_id"] == cid
    )
    assert next(c for c in option["claims"] if c["claim_id"] == key)["adoptable"] is False
    assert change(d["revision"], dict(action="revoke_claim", claim_id=key)).is_success
    assert not details()["figure_edits"][parent["figure_id"]]["claim_reviews"]
    assert change(details()["revision"], action).is_success
    response = wb_client.post(
        url + "/confirm",
        json={
            "expected_revision": details()["revision"],
            "request_id": str(uuid.uuid4()),
            "accept_partial": True,
        },
    )
    assert response.is_success, response.text
    blocks = material_text.read_revision(sid, mid, response.json()["text_revision"])["blocks"]
    (selected,) = [b for b in blocks if action["text"] in b["text"]]
    assert "人工核实摘录" in selected["text"] and "待核对" in selected["text"]
    assert not any("湾口" in b["text"] for b in blocks)
