"""Read-only discovery and claim-by-claim adoption through authenticated material routes."""

import asyncio
import uuid

import pymupdf

from deeptutor.api.routers import courseware
from deeptutor.subjects import material_text, workbench_jobs
from deeptutor.subjects import teaching_figure_review as review
from tests.subject_workbench.test_text1_revisions import _release, _upload


def material(client, subject):
    client.app.include_router(courseware.router, prefix="/api/v1/subjects")
    with pymupdf.open() as doc:
        pdf = doc.new_page()
        pdf.insert_text((40, 42), "Figure 1. A and B")
        pdf.draw_rect((40, 55, 180, 145))
        pdf.draw_line((50, 70), (165, 125))
        data = doc.tobytes()
    mid = _upload(client, subject, [("engineering.pdf", data, "application/pdf")])[0]["material_id"]
    sid = subject.subject_id
    _release(subject)
    return (
        sid,
        mid,
        review.current(sid, mid),
        f"/api/v1/subjects/{sid}/materials/{mid}/teaching-figures",
    )


def test_explicit_discovery_without_wire_and_batch_adoption(wb_client, wb_subject, no_worker):
    client = wb_client
    sid, mid, record, url = material(client, wb_subject)
    initial = client.get(url).json()
    assert initial["state"] == "not_started" and not review._root(sid, record).exists()
    result = client.post(
        url + "/start", json={"expected_revision": initial["revision"], "recognize": False}
    )
    assert result.status_code == 202, result.text
    found = client.get(url).json()
    assert found["inventory_complete"] and found["figures"], found
    fid = found["figures"][0]["figure_id"]
    assert client.get(url + "/" + fid + "/image?view=context").content.startswith(b"\x89PNG")
    assert not found["results"]
    evidence = {
        "figure_id": fid,
        "source_sha256": record["sha256"],
        "page": 1,
        "tool": "native_shapes",
    }
    claim = {
        "claim_id": "c1",
        "text": "A connects to B.",
        "status": "needs_review",
        "evidence": [evidence],
        "uncertainty": ["The direction is unmarked."],
    }
    review._merge(sid, record, results={fid: {"claims": [claim], "status": "reviewable"}})
    before = list(material_text.resolve_material_text(sid, mid)["blocks"])

    def decide(action, **extra):
        return {
            "request_id": str(uuid.uuid4()),
            "expected_revision": client.get(url).json()["revision"],
            "actions": [
                {
                    "action": action,
                    "figure_id": fid,
                    "claim_id": "c1",
                    "source_reviewed": True,
                    **extra,
                }
            ],
        }

    stale = decide("accept")
    bad = decide("accept")
    bad["actions"].append({**bad["actions"][0], "claim_id": "not_a_claim"})
    assert client.post(url + "/decisions", json=bad).status_code == 409
    assert not review.accepted_claims(sid, record)
    body = decide("accept")
    result = client.post(url + "/decisions", json=body)
    assert result.status_code == 200, result.text
    assert client.post(url + "/decisions", json=body).json() == result.json()
    assert client.post(url + "/decisions", json=stale).status_code == 409
    now = material_text.resolve_material_text(sid, mid)["blocks"]
    assert now[:-1] == before
    assert "The direction is unmarked" in now[-1]["text"] and now[-1]["page"] == 1
    assert (
        client.post(
            url + "/decisions", json=decide("edit", text="The segment joins A and B.")
        ).status_code
        == 200
    )
    assert client.post(url + "/decisions", json=decide("revoke")).status_code == 200
    assert material_text.resolve_material_text(sid, mid)["blocks"] == before
    assert all(
        j["kind"] not in ("retrieval_index", "study_index")
        for j in workbench_jobs.list_job_records(sid)
    )


def test_prepare_uses_one_owner_and_skips_completed_on_resume(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import teaching_figure_agent as agent
    from deeptutor.subjects import teaching_figure_inventory as inventory
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger

    sid, mid, row, url = material(wb_client, wb_subject)
    figures = [{"figure_id": n, "page": 1, "bbox": [0, 0, 1, 1]} for n in "abc"]
    monkeypatch.setattr(
        inventory,
        "build_inventory",
        lambda *_: {"source_sha256": row["sha256"], "figures": figures},
    )
    ledger = BudgetLedger.open(sid, "teaching-integration")
    calls = []

    async def run(s, r, f, **options):
        assert options["ledger"].ledger_id == "teaching-integration"
        calls.append(f["figure_id"])
        if calls == ["a", "b"]:
            return {"status": "pending", "stop_reason": "delivery_unconfirmed", "claims": []}
        return {
            "status": "reviewable",
            "stop_reason": "evidence_selected",
            "claims": [{"claim_id": "q"}],
        }

    monkeypatch.setattr(agent, "review_figure", run)
    review.start(sid, row, run_id="test", ledger_id=ledger.ledger_id)
    asyncio.run(review.execute(sid, row, ledger=ledger))
    assert calls == ["a", "b"] and review.details(sid, mid)["state"] == "paused"
    asyncio.run(review.execute(sid, row, ledger=ledger))
    assert calls == ["a", "b", "c"]
    result = review.details(sid, mid)["results"]["a"]
    assert result["attempt_completed"] and not result["finished"]
    assert not review.accepted_claims(sid, row)


def test_interrupted_worker_is_resumable_without_any_get_writes(wb_client, wb_subject, no_worker):
    sid, mid, record, _ = material(wb_client, wb_subject)
    review.start(sid, record, run_id="lost-worker", ledger_id="lost-worker")
    review._merge(sid, record, state="running")
    path = review._root(sid, record) / "review.json"
    before = path.read_bytes()
    assert review.details(sid, mid)["stop_reason"] == "worker_interrupted"
    assert path.read_bytes() == before


def test_scoped_new_question_reuses_budget_and_leaves_another_figure_alone(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from deeptutor.subjects import teaching_figure_agent as agent, teaching_figure_wire as wire
    from deeptutor.subjects.learning.budget_ledger import BudgetLedger

    sid, mid, rec, url = material(wb_client, wb_subject)
    owner = BudgetLedger.open(sid, "figure-target-question")
    refs = {"vision": None, "planner": None}
    monkeypatch.setattr(wire, "model_refs", lambda: refs)
    review.start(sid, rec, run_id="f", ledger_id=owner.ledger_id, models=refs)
    prior = {
        "finished": False,
        "coverage": "partial",
        "status": "reviewable",
        "stop_reason": "evidence_selected",
        "receipts": [{"status": "complete"}],
        "claims": [
            {
                "claim_id": "old",
                "text": "Previously read",
                "evidence": [{"source_sha256": rec["sha256"], "figure_id": "A"}],
            }
        ],
    }
    assert review._attempt_completed(prior)
    assert not review._attempt_completed(dict(prior, receipts=[]))
    review._merge(
        sid,
        rec,
        figures=[{"figure_id": "A", "page": 1}, {"figure_id": "B", "page": 1}],
        results={"A": prior},
        inventory_complete=True,
    )
    calls = []

    async def fixture(s, r, f, **kw):
        assert kw["ledger"].ledger_id == owner.ledger_id
        calls.append((f["figure_id"], kw["question"]))
        return {
            "claims": [],
            "status": "pending",
            "coverage": "unanswered",
            "stop_reason": "insufficient_evidence",
        }

    monkeypatch.setattr(agent, "review_figure", fixture)

    def start(q):
        return wb_client.post(
            url + "/start",
            json={
                "expected_revision": wb_client.get(url).json()["revision"],
                "question": q,
                "figure_id": "A",
                "recognize": True,
            },
        )

    assert start(agent.DEFAULT_QUESTION).status_code == 400
    q = "Which arrow has a printed direction?"
    assert start(q).status_code == 202
    assert calls == [("A", q)]
    assert start(q).status_code == 400
    view = wb_client.get(url).json()
    assert not view["accepted"] and view["results"]["A"]["history"][0]["claim_id"] == "old"
    body = {
        "expected_revision": view["revision"],
        "request_id": str(uuid.uuid4()),
        "actions": [
            {"figure_id": "A", "claim_id": "old", "action": "accept", "source_reviewed": True}
        ],
    }
    assert wb_client.post(url + "/decisions", json=body).status_code == 200
    assert len(wb_client.get(url).json()["accepted"]) == 1
