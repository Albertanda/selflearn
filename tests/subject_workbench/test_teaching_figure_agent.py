"""Offline dispatch, cross-subject grounding and draft publication boundaries."""

import asyncio
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from deeptutor.subjects import (
    courseware_drafts,
    courseware_figures,
    json_store,
    material_text,
)
from deeptutor.subjects import (
    teaching_figure_agent as agent,
)
from deeptutor.subjects import (
    teaching_figure_inventory as inventory,
)
from deeptutor.subjects import (
    teaching_figure_review as review,
)
from deeptutor.subjects import (
    teaching_figure_tools as specialists,
)
from deeptutor.subjects import (
    teaching_figure_wire as wire,
)
from deeptutor.subjects.learning.budget_ledger import BudgetLedger
from tests.subject_workbench.test_courseware_confirmation import course
from tests.subject_workbench.test_sd06_review import embeddings as embeddings


@pytest.fixture
def rig(wb_subject, tmp_path, monkeypatch):
    sid = wb_subject.subject_id
    src = tmp_path / "sample.png"
    src.write_bytes(b"test-crop")
    h = hashlib.sha256(src.read_bytes()).hexdigest()
    record = {"material_id": "mid", "sha256": h, "revision": 1, "filename": src.name}
    fig = {
        "figure_id": "fig-one",
        "page": 1,
        "material_id": "mid",
        "source_sha256": h,
        "bbox": [0, 0, 1, 1],
        "anchor": {"kind": "source_image"},
        "kind": "chart",
        "captions": [],
    }
    monkeypatch.setattr(inventory, "verified_source_path", lambda *args: src)
    monkeypatch.setattr(inventory, "render_view", lambda *args, **kwargs: src.read_bytes())
    monkeypatch.setattr(specialists, "tool_readiness", lambda: {"native_chart": {"ready": True}})
    ref = {"model_id": "model", "profile_id": "profile", "fingerprint": "a" * 64}
    refs = {"planner": ref, "vision": ref}
    monkeypatch.setattr(wire, "model_refs", lambda: refs)
    ledger = BudgetLedger.open(sid, "figures-review")
    cache = ledger.path.parent / "fig-test-cache"

    def run(**kw):
        return asyncio.run(
            agent.review_figure(sid, record, fig, ledger=ledger, cache_dir=cache, **kw)
        )

    return run, ledger, refs, record, fig, src


def response(payload):
    return {
        "payload": payload,
        "actual_input_tokens": 23,
        "actual_output_tokens": 11,
        "usage_source": "provider_reported",
    }


def test_planner_selects_live_tool_and_cached_replay(rig, monkeypatch):
    run, ledger, _, _, _, _ = rig

    def fake_extract(name, **kwargs):
        assert name == "native_chart" and kwargs["source_path"].name == "sample.png"
        return {
            "status": "ok",
            "version": "test",
            "evidence_kind": "native_object",
            "observations": [
                {
                    "text": "Control group · week 2 = 17 mg",
                    "basis": "native_chart_cache",
                    "object_id": "series0/point1",
                    "unit": "mg",
                }
            ],
        }

    monkeypatch.setattr(specialists, "run_tool", fake_extract)
    calls = []

    async def planner(ref, prompt, system, names, cap, mark):
        mark()
        request = json.loads(prompt)
        calls.append(request)
        if len(calls) == 1:
            assert "native_chart" in names
            return response({"tools": ["native_chart"]})
        return response({"keep": [request["observations"][0]["id"]]})

    monkeypatch.setattr(wire, "planner_wire", planner)
    result = run()
    [claim] = result["claims"]
    assert (
        claim["status"] == "supported" and claim["evidence"][0]["tool_observation"]["unit"] == "mg"
    )
    assert len(calls) == ledger.summary()["wire_calls"] == 2
    assert run(allow_send=False)["claims"] == [claim]
    assert len(calls) == ledger.summary()["wire_calls"] == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"tools": ["upload_files"]},
        {"tools": ["native_chart", "native_chart"]},
        {"tools": ["native_chart"], "path": "/etc/passwd"},
        {"keep": ["invented"]},
    ],
)
def test_model_cannot_invent_tool_or_claim(rig, monkeypatch, bad):
    run, ledger, *_ = rig

    async def planner(*args):
        args[-1]()
        return response(bad)

    monkeypatch.setattr(wire, "planner_wire", planner)
    result = run()
    assert result["stop_reason"] == "invalid_planner_action" and result["claims"] == []
    assert ledger.summary()["wire_calls"] == 1


def test_visual_delivery_and_untrusted_coordinates(rig, monkeypatch):
    run, ledger, *_ = rig

    async def planner(ref, prompt, system, names, cap, mark):
        mark()
        observed = json.loads(prompt)["observations"]
        return response(
            {"keep": [r["id"] for r in observed]} if observed else {"tools": ["visual_read"]}
        )

    async def vision(ref, image, page, question, cap, mark):
        mark()
        return response(
            {
                "observations": [
                    {
                        "text": "Dashed curve lies above the solid curve.",
                        "kind": "visible_relation",
                        "subject": "dashed curve",
                        "reference": "solid curve",
                        "support": "Separated curves in panel B",
                        "bbox": [0, 0, 1, 1],
                        "basis": "native_chart_cache",
                        "uncertainty": "line width",
                    },
                    {
                        "text": "The change is caused by weather.",
                        "kind": "appearance",
                        "subject": "river",
                        "support": "The two dates differ.",
                    },
                    {
                        "text": "The sea is west of the peninsula.",
                        "kind": "visible_relation",
                        "subject": "sea",
                        "reference": "peninsula",
                        "support": "Page left",
                    },
                ]
            }
        )

    monkeypatch.setattr(wire, "planner_wire", planner)
    monkeypatch.setattr(wire, "vision_wire", vision)
    [claim] = run()["claims"]
    assert "dashed" in claim["text"].lower()
    [ev] = claim["evidence"]
    assert (
        ev["family"].startswith("pixels:")
        and ev["basis"] == "visual_reading"
        and ev["reported_bbox"] is None
    )
    assert ledger.summary()["wire_calls"] == 3


def test_unknown_delivery_and_cancel_never_resend(rig, monkeypatch):
    run, ledger, *_ = rig

    async def planner(*args):
        args[-1]()
        raise TimeoutError("provider may have accepted")

    monkeypatch.setattr(wire, "planner_wire", planner)
    assert run(cancelled=lambda: True)["stop_reason"] == "cancelled"
    assert ledger.summary()["wire_calls"] == 0
    assert run()["stop_reason"] == "delivery_unconfirmed"
    assert run()["stop_reason"] == "delivery_unconfirmed"
    assert ledger.summary()["wire_calls"] == 1


def test_cache_detects_identity_change_and_truncation_is_billed(rig, monkeypatch):
    run, ledger, refs, *_ = rig

    async def planner(*args):
        args[-1]()
        return {**response({"keep": ["whatever"]}), "truncated": True}

    monkeypatch.setattr(wire, "planner_wire", planner)
    assert run()["stop_reason"] == "truncated"
    assert run()["stop_reason"] == "truncated"
    assert ledger.summary()["wire_calls"] == 1
    result = run(expected_models={**refs, "planner": {**refs["planner"], "fingerprint": "new"}})
    assert result["stop_reason"] == "source_or_model_changed"
    assert ledger.summary()["wire_calls"] == 1


def test_adequate_joint_page_receipt_skips_every_wire(rig, monkeypatch):
    run, ledger, _, rec, fig, src = rig
    raw = {
        "kind": "chart",
        "objects": [
            {"id": "a", "label": "red line", "bbox": [0.1, 0.1, 0.2, 0.2]},
            {"id": "b", "label": "blue line", "bbox": [0.3, 0.3, 0.4, 0.4]},
        ],
        "relations": [
            {"from": "a", "to": "b", "description": "A crosses B", "bbox": [0.1, 0.1, 0.4, 0.4]}
        ],
        "values": [
            {
                "label": "A",
                "value": "2",
                "unit": "m",
                "basis": "printed",
                "bbox": [0.1, 0.1, 0.2, 0.2],
            }
        ],
    }
    item = courseware_figures.validate_reply(
        raw,
        source_sha256=rec["sha256"],
        page=1,
        bbox=fig["bbox"],
        image_sha256=hashlib.sha256(src.read_bytes()).hexdigest(),
    )
    item["status"] = "reviewable"
    monkeypatch.setattr(courseware_figures, "read_results", lambda *a, **kw: [item])
    assert run()["stop_reason"] == "existing_figure_receipt"
    assert ledger.summary()["wire_calls"] == 0


def test_only_explicit_claim_affects_courseware_revision_and_publication(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, rec, base = course(wb_client, wb_subject)
    rows = []
    monkeypatch.setattr(review, "accepted_claims", lambda s, r: list(rows))
    before = courseware_drafts.view(sid, mid)["revision"]
    rows.append(
        {
            "decision_id": str(uuid.uuid4()),
            "claim_id": "claim_test",
            "text": "A crosses B.",
            "page": 1,
            "source_sha256": rec["sha256"],
            "figure_id": "fig_test",
            "status": "needs_review",
            "evidence": [{"receipt_id": "test"}],
            "uncertainty": ["Endpoint remains uncertain."],
        }
    )
    draft = courseware_drafts.view(sid, mid)
    assert draft["revision"] != before and draft["pages"][0]["teaching_figure_claims"] == rows
    assert "teaching_figure_claims" not in draft["pages"][1]
    decision = rows.pop()
    assert courseware_drafts.view(sid, mid)["revision"] == before
    rows.append(decision)
    reply = wb_client.post(
        base + "/confirm",
        json={
            "expected_revision": draft["revision"],
            "request_id": str(uuid.uuid4()),
            "accept_partial": True,
        },
    )
    assert reply.is_success, reply.text
    blocks = courseware_drafts.index_override(
        sid, rec, material_text.resolve_material_text(sid, mid)
    )
    [block] = [b for b in blocks if "A crosses B" in b["text"]]
    assert "Endpoint remains uncertain" in block["text"] and block["page"] == 1


@pytest.mark.parametrize("native", [True, False])
def test_model_adapter_uses_bound_profile_and_single_dispatch(monkeypatch, native):
    from deeptutor.services.llm.provider_core.base import LLMResponse, ToolCallRequest

    ref = {
        "model_id": "p",
        "profile_id": "profile",
        "fingerprint": "f" * 64,
        "native_tools": native,
    }
    runtime = {
        "model": "example",
        "api_key": "",
        "base_url": "http://example.invalid",
        "binding": "openai",
        "api_version": None,
        "extra_headers": {},
    }
    monkeypatch.setattr(wire, "_planner_profile", lambda: (ref, runtime))
    sent = []

    async def fake(**kwargs):
        assert kwargs["model"] == "example" and kwargs["base_url"] == runtime["base_url"]
        assert kwargs["strict_image_attempt"] and kwargs["max_retries"] == 0
        if native:
            assert kwargs["tools"][0]["function"]["parameters"]["additionalProperties"] is False
        else:
            assert "tools" not in kwargs
        kwargs["on_wire_send"]()
        return LLMResponse(
            content=None if native else '{"tools":["native_shapes"]}',
            tool_calls=[ToolCallRequest(id="t", name="native_shapes", arguments={})]
            if native
            else [],
            finish_reason="tool_calls" if native else "stop",
        )

    monkeypatch.setattr(wire.factory, "complete_response", fake)
    result = asyncio.run(
        wire.planner_wire(
            ref,
            "question",
            "instructions",
            {"native_shapes": "test"},
            900,
            lambda: sent.append(True),
        )
    )
    assert (
        result["payload"] == {"tools": ["native_shapes"]}
        and not result["truncated"]
        and sent == [True]
    )


def test_summarization_turn_cannot_select_more_tools(rig, monkeypatch):
    run, ledger, *_ = rig
    monkeypatch.setattr(
        specialists,
        "tool_readiness",
        lambda: {
            k: {"ready": True}
            for k in ("native_chart", "native_shapes", "geometry_relations", "chart_table")
        },
    )
    monkeypatch.setattr(
        specialists,
        "run_tool",
        lambda name, **kw: {
            "version": "test",
            "evidence_kind": "native_object",
            "status": "ok",
            "observations": [
                {"text": name, "basis": "native_text_runs", "object_id": "source-object"}
            ],
        },
    )
    seen = []

    async def planner(ref, prompt, system, names, cap, mark):
        mark()
        seen.append(list(names))
        options = ("native_chart", "native_shapes") if len(seen) == 1 else ("geometry_relations",)
        return response({"tools": list(options)})

    monkeypatch.setattr(wire, "planner_wire", planner)
    outcome = run()
    assert len(seen) == 3 and seen[-1] == [] and ledger.summary()["wire_calls"] == 3
    assert outcome["stop_reason"] == "invalid_planner_action"
    assert {c["text"] for c in outcome["claims"]} == {
        "native_chart",
        "native_shapes",
        "geometry_relations",
    }


def test_offline_captions_alone_do_not_answer_plot(rig, monkeypatch):
    run, ledger, _, _, fig, _ = rig
    fig["captions"] = ["Figure 2. Fatigue crack growth rates at different frequencies."]
    monkeypatch.setattr(
        specialists, "run_tool", lambda *a, **kw: {"status": "insufficient", "observations": []}
    )
    result = run(allow_send=False)
    assert len(result["observations"]) == 1 and result["observations"][0]["text"].startswith(
        "Figure 2"
    )
    assert (
        result["claims"] == []
        and result["coverage"] == "unanswered"
        and result["status"] == "pending"
    )
    assert ledger.summary()["wire_calls"] == 0


def test_confirmed_ordinary_figure_reaches_both_manual_indexes_with_limitation(
    wb_client, wb_subject, no_worker, monkeypatch, embeddings
):
    from deeptutor.subjects import (
        courseware_publication,
        study_extract,
        study_index,
        workbench_jobs,
    )
    from deeptutor.subjects.learning import retrieval_context, retrieval_snapshot
    from tests.subject_workbench.test_sd06_review import _build
    from tests.subject_workbench.test_study_jobs import _fake_model, _fake_window_factory
    from tests.subject_workbench.test_teaching_figure_review import material

    sid, mid, record, url = material(wb_client, wb_subject)
    start = wb_client.post(
        url + "/start",
        json={"expected_revision": wb_client.get(url).json()["revision"], "recognize": False},
    )
    assert start.is_success, start.text
    inventory_ = wb_client.get(url).json()
    fid = inventory_["figures"][0]["figure_id"]
    note = "Arrows do not identify the flow direction."
    reading = "The two points are connected by a line."
    claim = {
        "claim_id": "c-direction",
        "text": reading,
        "status": "needs_review",
        "evidence": [{"figure_id": fid, "page": 1, "source_sha256": record["sha256"]}],
        "uncertainty": [note],
    }
    review._merge(sid, record, results={fid: {"claims": [claim], "status": "reviewable"}})
    req = {
        "request_id": str(uuid.uuid4()),
        "expected_revision": wb_client.get(url).json()["revision"],
        "actions": [
            {
                "action": "accept",
                "figure_id": fid,
                "claim_id": claim["claim_id"],
                "source_reviewed": True,
            }
        ],
    }
    result = wb_client.post(url + "/decisions", json=req)
    assert result.is_success, result.text
    assert not workbench_jobs.list_job_records(sid, kind="retrieval_index")
    assert not study_index.read_index(sid)
    _fake_model(monkeypatch)
    monkeypatch.setattr(study_extract, "_request_window", _fake_window_factory())
    build = _build(sid, [mid], types=("retrieval", "study"), allow_partial_material_ids=[mid])
    assert set(build["children"]) == {"retrieval:" + record["kb_name"], "study"}, build
    assert all(row["status"] in {"partial", "completed"} for row in build["children"].values()), [
        (row["status"], row.get("error_message"), row.get("error_code"))
        for row in build["children"].values()
    ]
    assert embeddings.calls
    snapshot = retrieval_snapshot.build_snapshot(sid)
    [unit] = [u for u in snapshot["units"] if reading in u["text"]]
    assert (
        unit["semantic_pending"] and not unit["quality"]["fact_eligible"] and note in unit["text"]
    )
    results, _, _ = retrieval_context.expand_results(
        sid, snapshot, [{"unit_id": unit["unit_id"], "matched_by": ["keyword"]}], intent="explain"
    )
    assert note in results[0]["content_parts"][0]["text"]
    [card] = [q for q in study_index.read_index(sid)["questions"] if reading in q["text"]]
    assert note in card["text"] and card["source_answer"] is None
    from deeptutor.subjects import source_anchors

    ref = next(r for r in card["source_refs"] if r.get("mapping") == "quality_region")
    target = source_anchors.resolve_anchor(sid, ref)
    assert target["status"] == "current" and target["anchor"]["page"] == 1 and target["url"]
    assert any(note in s for s in courseware_publication.review_notes(sid))


def test_word_local_table_only_promotes_bound_cells(rig, monkeypatch):
    run, ledger, _, _, fig, _ = rig
    fig.update(kind="table", anchor={"kind": "word_table"})
    monkeypatch.setattr(specialists, "tool_readiness", lambda: {"native_shapes": {"ready": True}})
    rows = [
        {
            "text": "Width · channel: 8 bits",
            "basis": "native_table_cell",
            "first_row_label": "channel",
            "first_column_label": "Width",
            "row": 2,
            "column": 2,
        },
        {"text": "31", "basis": "native_table_cell", "row": 1, "column": 2},
        {"text": "Res.", "basis": "native_table_cell", "row": 2, "column": 4, "grid_span": 2},
    ]
    monkeypatch.setattr(
        specialists,
        "run_tool",
        lambda *a, **kw: {"status": "ok", "evidence_kind": "native_object", "observations": rows},
    )
    result = run(allow_send=False)
    assert [c["text"] for c in result["claims"]] == ["Width · channel: 8 bits"]
    assert (
        len(result["observations"]) == 3
        and result["coverage"] == "partial"
        and ledger.summary()["wire_calls"] == 0
    )
