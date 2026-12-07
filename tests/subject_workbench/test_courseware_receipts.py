import json
import uuid

import pytest

from deeptutor.subjects import courseware_drafts as drafts
from deeptutor.subjects import courseware_preparation as prep
from deeptutor.subjects import courseware_receipt_recovery as recovery
from deeptutor.subjects import courseware_receipts as receipts
from deeptutor.subjects import json_store
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_courseware_confirmation import course

BODY = "Given x₁ ≠ x₂.\nShow that $P(A|B) > 0$."
SCHEMA = receipts.SCHEMA
FIG = {"kind": "diagram", "objects": [], "relations": [], "values": [], "uncertainties": []}


@pytest.mark.parametrize(
    "wrap",
    [
        lambda tx: {"schema": SCHEMA, "transcript": tx, "figures": []},
        lambda tx: {"kind": SCHEMA, "transcript": tx, "figures": []},
        lambda tx: {SCHEMA: {"transcript": tx, "figures": []}},
        lambda tx: {"kind": "diagram", "transcript": tx, "figures": []},
        lambda tx: {"transcript": tx, "figures": []},
    ],
)
def test_historical_shapes_only_return_literal_transcript(wrap):
    fence = chr(96) * 3
    raw = json.dumps(wrap(BODY))
    fenced = fence + "json\n" + fence + "json\n" + raw + "\n" + fence + "\n" + fence
    assert receipts.decode_page(fenced, structured=True).transcript == BODY
    literal = json.dumps({"transcript": BODY, "figures": []})
    assert receipts.decode_page(literal, structured=False).transcript == literal


def test_exhibit_only_and_broken_envelopes_never_publish_json():
    raw = json.dumps(FIG)
    fence = chr(96) * 3
    assert (
        receipts.decode_page(
            fence + "json\n" + raw + "\n" + fence + "\n</details>", structured=True
        ).kind
        == "figure_only"
    )
    tail = '{"' + SCHEMA + '":{"transcript":' + json.dumps(BODY) + ',"figures":[{"bad":'
    result = receipts.decode_page(tail, structured=True)
    assert (result.kind, result.transcript, result.issue) == (
        "partial_envelope",
        BODY,
        "receipt_structure_incomplete",
    )
    for data in (
        tail + '"transcript":',
        '{"transcript":"a","transcript":"b","figures":[]}',
        '{"schema":"courseware-page-figures-v8","transcript":"unsafe","figures":[]}',
        '{"schema":"courseware-page-figures-v1","transcript":"without end',
    ):
        assert not receipts.decode_page(data, structured=True).transcript
    for data in (
        fence + "json\n" + '{"nickname":"transcript"}' + "\n" + fence,
        "Code example\n" + raw,
        '{"kind":"chart","title":"Quarterly report"}',
    ):
        assert receipts.decode_page(data, structured=True).transcript == data


def test_exact_crop_hash_and_unique_coordinates():
    region = {"bbox": [0, 0, 1, 1], "image_sha256": "a" * 64}
    entry = {**region, "exhibit": FIG}
    for figs, ok in (
        ([entry], True),
        ([entry, entry], False),
        ([dict(entry, image_sha256="b" * 64)], False),
    ):
        decoded = receipts.decode_page(
            json.dumps({"transcript": BODY, "figures": figs}), structured=True
        )
        assert bool(receipts.bound_exhibits(decoded, [region])) == ok


def fixture(client, subject):
    sid, mid, rec, base = course(client, subject)
    state = drafts._state(sid, mid)
    inputs = []
    for n in (1, 2):
        pixel = str(n) * 64
        ev = {
            "physical_page": n,
            "pdf_sha256": rec["sha256"],
            "artifact_sha256": rec["sha256"],
            "image_sha256": pixel,
            "model_fingerprint": "f" * 64,
            "active_figure_ids": [],
        }
        # Explicit schema binds a structured response even in older ordinary transcription.
        raw = json.dumps({"schema": SCHEMA, "transcript": BODY if n == 1 else "", "figures": []})
        prompt = prep.document_visual.VISUAL_SYSTEM_PROMPT
        key = prep._page_key(rec["sha256"], ev["model_fingerprint"], pixel, n, prompt)
        path = prep._reading_path(key)
        json_store.make_directory(path.parent)
        json_store.atomic_write_object(
            path, {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
        )
        row = state["pages"].setdefault(str(n), {"versions": {}})
        row.update(evidence=ev, status="success", slide_id=None)
        cid = drafts._add_reading(
            row, text=raw, method="page_ocr", evidence=ev, source_sha256=rec["sha256"], page=n
        )
        row["latest"] = cid
        inputs.append((cid, key, raw))
    drafts._save(sid, mid, state)
    return sid, mid, rec, base, inputs


def test_recovery_atomic_cas_retains_manual_and_diagnostics(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, rec, base, data = fixture(wb_client, wb_subject)
    state = drafts._state(sid, mid)
    state["edits"] = {"1": {"candidate_id": data[0][0]}, "2": {"text": "Human notes"}}
    drafts._save(sid, mid, state)
    old = drafts._digest(state)

    def forbidden(*args, **kwargs):
        pytest.fail("offline repair attempted a model call")

    monkeypatch.setattr(prep.document_visual, "_call_vision", forbidden)
    preview = recovery.recover(sid, mid)
    assert preview["changed_pages"] == [1, 2]
    assert drafts._digest(drafts._state(sid, mid)) == old
    with pytest.raises(WorkbenchError):
        recovery.recover(
            sid,
            mid,
            apply=True,
            expected_source_revision=rec["revision"],
            expected_draft_digest="stale",
        )
    assert drafts._digest(drafts._state(sid, mid)) == old
    args = {
        "apply": True,
        "expected_source_revision": rec["revision"],
        "expected_draft_digest": preview["draft_digest"],
    }
    recovery.recover(sid, mid, **args)
    after = drafts._state(sid, mid)
    assert after["edits"] == state["edits"]
    assert after["pages"]["1"]["versions"][after["pages"]["1"]["latest"]]["text"] == BODY
    assert (
        after["pages"]["2"]["reason"] == "missing_page_transcript"
        and "latest" not in after["pages"]["2"]
    )
    assert data[0][0] in after["pages"]["1"]["receipt_archive"]
    assert recovery.diagnostics(sid, mid, 1)["raw"] == data[0][2]
    assert not recovery.recover(sid, mid, **args)["changed_pages"]
    assert drafts._state(sid, mid) == after
    snap = wb_client.get(base).json()
    assert (
        not snap["pages"][0]["text"]
        and "receipt_selection_needs_review" in snap["pages"][0]["issues"]
    )
    assert (
        data[0][0] not in snap["pages"][0]["candidates"]
        and snap["pages"][1]["text"] == "Human notes"
    )
    response = wb_client.post(
        base + "/confirm",
        json={
            "expected_revision": snap["revision"],
            "request_id": str(uuid.uuid4()),
            "accept_partial": True,
        },
    )
    assert not response.is_success


def test_recovery_stale_receipt_and_source_block(wb_client, wb_subject, no_worker):
    sid, mid, rec, base, data = fixture(wb_client, wb_subject)
    before = drafts._state(sid, mid)
    preview = recovery.recover(sid, mid)
    key = data[0][1]
    json_store.atomic_write_object(
        prep._reading_path(key), {"cache_key": key, "text": "unbound", "text_digest": "broken"}
    )
    with pytest.raises(WorkbenchError):
        recovery.recover(
            sid,
            mid,
            apply=True,
            expected_source_revision=rec["revision"],
            expected_draft_digest=preview["draft_digest"],
        )
    assert recovery.diagnostics(sid, mid, 1)["status"] == "cache_corrupt"
    assert drafts._state(sid, mid) == before
    before["pages"]["2"]["evidence"]["physical_page"] = 1
    drafts._save(sid, mid, before)
    assert recovery.diagnostics(sid, mid, 2)["status"] == "source_evidence_changed"


def test_historical_prompt_cache_preserves_unknown_delivery_and_bound_page(wb_runtime):
    frozen = [{"bbox": [0, 0, 1, 1], "image_sha256": "b" * 64}]
    sha, fp, image = ("c" * 64, "d" * 64, "e" * 64)
    old_prompt = prep._legacy_combined_prompt(frozen)
    new_prompt = prep._combined_prompt(frozen)
    assert old_prompt != new_prompt
    assert new_prompt.count("Return exactly ONE JSON object") == 1
    assert "Return ONE JSON object with kind" not in new_prompt
    key = prep._page_key(sha, fp, image, 7, old_prompt)
    path = prep._reading_path(key)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, {"cache_key": key, "delivery": "unknown"})
    assert prep._page_prompt(sha, fp, image, 7, frozen) == old_prompt
    assert prep._page_prompt(sha, fp, image, 8, frozen) == prep.PAGE_BODY_PROMPT
    raw = json.dumps({SCHEMA: {"transcript": BODY, "figures": []}})
    json_store.atomic_write_object(
        path, {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
    )
    assert prep._page_prompt(sha, fp, image, 7, frozen) == old_prompt


def test_damaged_exhibit_leaves_exact_page_body_and_only_live_issues(
    wb_client, wb_subject, no_worker
):
    sid, mid, rec, _, data = fixture(wb_client, wb_subject)
    key = data[0][1]
    raw = '{"' + SCHEMA + '":{"transcript":' + json.dumps(BODY) + ',"figures":[{"bbox":[0,1'
    json_store.atomic_write_object(
        prep._reading_path(key), {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
    )
    state = drafts._state(sid, mid)
    row = state["pages"]["1"]
    row.pop("latest")
    row["versions"] = {}
    row.update(status="failed", reason="missing_page_transcript")
    row["evidence"]["issues"] = ["missing_page_transcript", "coverage_gap"]
    drafts._save(sid, mid, state)
    p = recovery.recover(sid, mid)
    assert p["counts"]["partial_envelope"] == 1
    recovery.recover(
        sid,
        mid,
        apply=True,
        expected_source_revision=rec["revision"],
        expected_draft_digest=p["draft_digest"],
    )
    row = drafts._state(sid, mid)["pages"]["1"]
    assert row["versions"][row["latest"]]["text"] == BODY
    assert set(row["evidence"]["issues"]) == {"coverage_gap", "receipt_structure_incomplete"}
    assert row["reason"] is None


def test_prior_machine_publication_cannot_reintroduce_quarantined_wire_body(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, _, _, inputs = fixture(wb_client, wb_subject)
    raw = inputs[0][2]
    monkeypatch.setattr(drafts, "_pair_basis", lambda *_: (None, {1: raw}))
    snapshot = drafts.view(sid, mid)
    assert snapshot["pages"][0]["text"] != raw
    assert all(item["text"] != raw for item in snapshot["pages"][0]["candidates"].values())


@pytest.mark.parametrize("prompt", [prep.PAGE_BODY_PROMPT, prep.TRANSCRIPT_ONLY_PROMPT, prep.REGION_TEXT_PROMPT])
def test_text_request_does_not_treat_code_as_historical_joint_protocol(prompt):
    structured = prep._structured_prompt(prompt)
    assert not structured
    literal = '{"schema":"lesson-example","transcript":"chapter","figures":[]}'
    assert receipts.decode_page(literal, structured=structured) == receipts.PageReceipt("plain", literal)
    ambiguous = '{"transcript":"chapter","figures":[]}'
    code_fence = chr(96) * 3
    fenced = code_fence + "json\n" + ambiguous + "\n" + code_fence
    for raw in (ambiguous, fenced, '{"kind":"table","objects":[],"relations":[]}'):
        parsed = receipts.decode_page(raw, structured=structured)
        assert parsed.transcript == raw and parsed.issue == "literal_or_figure_receipt"
    explicit = json.dumps({"schema": SCHEMA, "figures": []})
    bare = receipts.decode_page(explicit, structured=structured)
    assert bare.kind == "figure_only" and not bare.transcript and bare.issue == "missing_page_transcript"
    old = receipts.decode_page(ambiguous, structured=prep._structured_prompt(prep._legacy_combined_prompt([])))
    assert old.kind == "envelope" and old.transcript == "chapter"


@pytest.mark.parametrize("raw,previous,kind", [
    ('{"schema":"demo","transcript":"chapter","figures":[]}', "", "invalid_envelope"),
    ('{"transcript":"chapter","figures":[]}', "chapter", "envelope"),
])
def test_recover_misdecoded_literal_from_exact_page_receipt_without_model(monkeypatch, raw, previous, kind):
    from deeptutor.subjects import courseware_receipt_recovery as recovery

    key = "a" * 64
    ev = {"image_sha256":"b"*64, "model_fingerprint":"config",
          "receipt_kind":kind, "page_receipt_key":key, "receipt_structured":True}
    row = {"reason":"invalid_page_receipt", "versions":{}, "evidence":ev, "slide_id":None}
    if previous:
        row["latest"] = drafts._add_reading(row, text=previous, method="page_ocr", evidence=ev, source_sha256="c"*64, page=1)
    monkeypatch.setattr(recovery, "_receipt", lambda *args: ("cached", key, raw, False))
    rec = {"sha256":"c"*64, "revision":"r"}
    report, changed = recovery._recover_page(rec,row,1,{}, {})
    assert changed, report
    assert row["versions"][row["latest"]]["text"] == raw
    assert not recovery._recover_page(rec,row,1,{}, {})[1]
