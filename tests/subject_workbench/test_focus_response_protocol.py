import asyncio
import hashlib
import json

import pytest

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_focus as focus
from deeptutor.subjects import courseware_focus_protocol as protocol
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects import json_store
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench import test_courseware_focused_crops as focused_fixtures

receipt_sheet = focused_fixtures.scope_sheet
REF = focused_fixtures.REF


def test_formats_use_only_frozen_questions_and_preserve_valid_siblings():
    frozen = [{"id": "one"}, {"id": "two"}]
    obs = {"observations": [{}], "uncertainty": "approximate"}
    listed = dict(answers=[dict(obs, question_id="one"), dict(obs, question_id="two")])
    keyed = dict(one=obs, two=obs)
    assert protocol.normalize_answers(listed, frozen) == protocol.normalize_answers(keyed, frozen)
    unknown = {"question_id": "outside", **obs}
    rows, issues = protocol.normalize_answers(dict(answers=[*listed["answers"], unknown]), frozen)
    assert set(rows) == {"one", "two"} and issues["*"] == "unknown_focus_question"
    rows, issues = protocol.normalize_answers(
        dict(answers=[*listed["answers"], listed["answers"][0]]), frozen
    )
    assert set(rows) == {"two"} and issues["one"] == "duplicate_focus_question"
    assert protocol.normalize_answers({**listed, **keyed}, frozen)[0] == {}
    assert protocol.normalize_answers(dict(one=dict(obs, question_id="two")), frozen)[0] == {}
    assert protocol.format_of({"kind": "chart", "objects": []}, frozen) == "legacy"
    assert protocol.format_of({"kind": "chart", "objects": [], **listed}, frozen) == "ambiguous"
    assert protocol.format_of({"answer_like": "free prose"}, frozen) == "unsupported"


def test_split_roles_are_joined_only_with_unique_panel_ownership():
    def parse(obs, panels):
        q = {"id": "panel_dates", "source_panels": panels}
        return protocol.normalize_answers({"panel_dates": {"observations": obs}}, [q])

    panels = [[0, 0, 0.46, 0.8], [0.51, 0, 1, 0.8]]
    before = {"label": "1997", "bbox": [0.02, 0.81, 0.35, 0.9]}
    after = {"label": "2021", "bbox": [0.6, 0.82, 0.91, 0.9]}
    a, b = {"before": before}, {"after": after}
    rows, issues = parse([b, a], panels)
    assert not issues and rows["panel_dates"]["observations"] == [{**a, **b}]
    for obs, scope in [
        ([a, b, a], panels),
        ([a, a], panels),
        ([a, b], panels[::-1]),
        ([a, b], []),
        ([a, {"after": before}], panels),
    ]:
        rows, issues = parse(obs, scope)
        assert "panel_dates" in issues and rows["panel_dates"]["observations"] == []
        unresolved = rows["panel_dates"]["unbound_observations"]
        assert unresolved and all(set(o) in ({"before"}, {"after"}) for o in unresolved)
        assert all(set(v) == {"label", "bbox"} for o in unresolved for v in o.values())


def test_wire_cache_rescans_via_local_assessor_once_and_never_rebills(receipt_sheet, monkeypatch):
    sid, rec, _, _, t, _ = receipt_sheet
    mid = rec["material_id"]
    key = focus._cache_key(rec, REF, t)
    raw = json.dumps({"peak_order": {"observations": [], "uncertainty": "peaks illegible"}})
    sha = hashlib.sha256(raw.encode()).hexdigest()
    cache = prep._reading_path(key)
    json_store.make_directory(cache.parent)
    use = dict(actual_input_tokens=13, actual_output_tokens=24, usage_source="provider_reported")
    json_store.atomic_write_object(
        cache,
        dict(
            cache_key=key,
            text=raw,
            text_digest=prep._digest(raw),
            usage=use,
            attempt="recorded-attempt",
        ),
    )

    def execute(target):
        return asyncio.run(
            focus.execute(sid, rec, target, None, "offline", REF, lambda: False, allow_send=False)
        )

    assert execute(t) == "unanswered"
    state = drafts._state(sid, mid)
    old = state["pages"]["1"]["focus_reviews"][key]
    assert old.pop("assessment_version") == focus.ASSESSMENT_REVISION
    drafts._save(sid, mid, state)
    original = cache.read_bytes()
    monkeypatch.setattr(prep, "_call", lambda *a, **kw: pytest.fail("unexpected call"))
    targets, _ = focus.targets(sid, rec, state, drafts.view(sid, mid), REF)
    (target,) = [v for v in targets if v["image_sha256"] == t["image_sha256"]]
    assert target["local_reassessment"] and target["cache_available"]
    with pytest.raises(WorkbenchError):
        focus.restore_recorded_response(
            sid, rec, target, REF, raw=raw + " ", expected_raw_sha256=sha, apply=True
        )
    assert execute(target) == "unanswered"
    fresh = drafts._state(sid, mid)
    current = fresh["pages"]["1"]["focus_reviews"][key]
    assert current["assessment_version"] == focus.ASSESSMENT_REVISION
    assert current["usage"] == use and current["attempt"] == "recorded-attempt"
    assert cache.read_bytes() == original
    assert not focus.restore_recorded_response(sid, rec, t, REF, apply=True)["changed"]
    assert not focus.targets(sid, rec, fresh, drafts.view(sid, mid), REF)[0]
    assert drafts._state(sid, mid) == fresh


def test_archived_raw_without_tenant_cache_remains_bound_and_immutable(receipt_sheet, monkeypatch):
    from deeptutor.subjects import courseware_figure_candidates as candidates

    sid, rec, parent, _, t, _ = receipt_sheet
    mid = rec["material_id"]
    key = focus._cache_key(rec, REF, t)
    raw = json.dumps({"peak_order": {"observations": [], "uncertainty": "illegible"}})
    sha = hashlib.sha256(raw.encode()).hexdigest()
    cache = prep._reading_path(key)
    json_store.make_directory(cache.parent)
    json_store.atomic_write_object(
        cache, dict(cache_key=key, text=raw, text_digest=prep._digest(raw))
    )
    asyncio.run(focus.execute(sid, rec, t, None, "offline", REF, lambda: False, allow_send=False))
    state = drafts._state(sid, mid)
    record = state["pages"]["1"]["focus_reviews"][key]
    record.pop("assessment_version")
    # A human correction made to a distinct reading of the same original figure.
    # New interpretations are append-only and do not erase previously chosen IDs.
    old = dict(
        parent,
        revision="e" * 64,
        focus_review={
            "questions": [{"id": "peak_order", "status": "partial"}],
            "claims": [
                {
                    "claim_id": "old",
                    "question_id": "peak_order",
                    "text": "alternative",
                    "location_status": "review",
                    "evidence": [{"role": "panel", "bbox": [0, 0, 1, 0.8]}],
                }
            ],
        },
        recovered_receipt={"previous_revision": parent["revision"]},
    )
    assert candidates.save(sid, mid, parent, old)
    option = candidates.project(old, applicable=True)
    claim = option["claims"][0]
    explicit = candidates.decide(
        sid,
        mid,
        parent,
        {},
        dict(
            action="correct_claim",
            candidate_id=option["candidate_id"],
            claim_id=claim["claim_id"],
            text="Human reading",
            source_reviewed=True,
        ),
    )
    explicit.update(action="edit", text="Entire human reading")
    state["edits"] = {"1": {"figures": {parent["figure_id"]: explicit}}}
    drafts._save(sid, mid, state)
    monkeypatch.setattr(prep, "_cached_reading", lambda *a, **kw: None)
    monkeypatch.setattr(prep, "_call", lambda *a, **kw: pytest.fail("unexpected model call"))

    def restore(apply=True):
        return focus.restore_recorded_response(
            sid, rec, t, REF, raw=raw, expected_raw_sha256=sha, apply=apply
        )

    assert not restore(False)["changed"]
    assert focus.archived_raw_text(sid, mid, rec["sha256"], record) is None
    assert restore()["changed"]
    current = drafts._state(sid, mid)
    assert current["edits"] == state["edits"]
    old_options = candidates.options(sid, mid, parent, decisions=explicit["claim_reviews"])
    assert any(
        c["candidate_id"] == option["candidate_id"]
        and any(k["claim_id"] == claim["claim_id"] for k in c["claims"])
        for c in old_options
    )
    assert focus.archived_raw_text(sid, mid, rec["sha256"], record) == raw
    assert not restore()["changed"]
    assert not focus.restore_recorded_response(sid, rec, t, REF, apply=True)["changed"]
    for field, value in [
        ("page", 2),
        ("image_sha256", "8" * 64),
        ("bbox", [0.1, 0, 0.8, 0.9]),
        ("receipt_sha256", "a" * 64),
        ("question", "cell_grid"),
        ("cache_key", "../elsewhere"),
    ]:
        assert (
            focus.archived_raw_text(sid, mid, rec["sha256"], dict(record, **{field: value})) is None
        )
    assert focus.archived_raw_text(sid, mid, "a" * 64, record) is None
    path, identity = focus._archived_raw_binding(sid, mid, rec["sha256"], record)
    json_store.atomic_write_object(path, dict(identity=identity, text="wrong original"))
    assert focus.archived_raw_text(sid, mid, rec["sha256"], record) is None
    with pytest.raises(WorkbenchError):
        restore()
    assert json_store.read_object(path, default={})["text"] == "wrong original"
    assert drafts._state(sid, mid) == current
