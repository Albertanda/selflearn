import io
import json
import zipfile
from pathlib import Path

from PIL import Image
from deeptutor.subjects import courseware_figures as figures
from deeptutor.subjects import courseware_figure_semantics as sem
from deeptutor.subjects import courseware_figure_recovery as recovery

BOX = [0.0, 0.0, 1.0, 1.0]
SOURCE, PIXELS = "a" * 64, "b" * 64
SLIDE = "ppt/slides/slide1.xml"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def chart(**changes):
    return {
        "kind": "chart",
        "objects": [],
        "relations": [],
        "values": [],
        "uncertainties": [],
        "legends": [
            {"formula": "y=x²", "label": "f", "style": "red", "domain": "x>0", "bbox": BOX}
        ],
        **changes,
    }


def validated(obj):
    return figures.validate_reply(
        obj, source_sha256=SOURCE, image_sha256=PIXELS, page=1, slide_id=SLIDE, bbox=BOX
    )


def test_crop_transport_and_complete_legend():
    raw = json.dumps(chart(), ensure_ascii=False)
    plain = validated(raw)
    assert plain == validated("```JSON\r\n" + raw + "\r\n```")
    assert plain["status"] == "reviewable" and plain["legends"][0]["formula"] == "y=x²"
    for bad in [
        raw[:-1],
        "Here: " + raw,
        "```json\n" + raw,
        "```\n```json\n" + raw + "\n```\n```",
        '{"kind":"chart","kind":"table"}',
    ]:
        assert "invalid_figure_receipt" in validated(bad)["uncertainties"]
    assert sem.exercise_gaps(plain, "Find the zeros of the function.") == ["zeros"]
    assert not sem.exercise_gaps(plain, "Example function y=x².")


def test_claim_based_publication_keeps_qualification_and_scope():
    row = validated(
        chart(
            kind="diagram",
            objects=[
                {"id": "M", "label": "M", "bbox": BOX},
                {"id": "axis", "label": "X轴", "bbox": BOX},
            ],
            relations=[{"from": "M", "to": "axis", "description": "M 在 X 轴上", "bbox": BOX}],
            uncertainties=["端点位置不明确"],
        )
    )
    row["relation_evidence"] = sem.assess_relations(row, {})
    first = figures.learning_parts(row, {})
    assert any(
        pending and "第 1 页" in s and "视觉推测" in s and "M 在 X 轴上" in s
        for s, pending in first
    )
    decision = {
        "revision": row["revision"],
        "relation_reviews": {"0": {"action": "correct", "text": "M 在横轴上方"}},
    }
    edited = figures.learning_parts(row, decision)
    assert any(not pending and "M 在横轴上方" in s for s, pending in edited)
    assert not any("M 在 X 轴上" in s for s, _ in edited)
    assert any(pending and "端点位置不明确" in s for s, pending in edited)
    stale = figures.learning_parts(row, dict(decision, revision="stale"))
    assert stale == first


def make_deck(path):
    gif = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(
        gif,
        format="GIF",
        save_all=True,
        append_images=[Image.new("RGB", (10, 10), "blue")],
        duration=100,
    )
    xml = f'<p:sld xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"><p:cSld><p:spTree>'
    for i, label in enumerate(("M", "O"), 1):
        xml += f'<p:sp><p:nvSpPr><p:cNvPr id="{i}"/></p:nvSpPr><p:txBody><a:p><a:r><a:t>{label}</a:t></a:r></a:p></p:txBody></p:sp>'
    xml += '<p:cxnSp><p:nvCxnSpPr><p:cNvCxnSpPr><a:stCxn id="1"/><a:endCxn id="2"/></p:cNvCxnSpPr></p:nvCxnSpPr></p:cxnSp>'
    xml += '<p:pic><p:blipFill><a:blip r:embed="rImage"/></p:blipFill></p:pic></p:spTree></p:cSld></p:sld>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(SLIDE, xml)
        z.writestr(
            "ppt/slides/_rels/slide1.xml.rels",
            '<Relationships><Relationship Id="rImage" Target="../media/animation.gif"/></Relationships>',
        )
        z.writestr("ppt/media/animation.gif", gif.getvalue())
        z.writestr("ppt/slides/slide2.xml", f'<p:sld xmlns:p="{P}"/>')
    return gif.getvalue()


def test_animated_original_and_structural_evidence(tmp_path):
    ppt = tmp_path / "source.pptx"
    raw = make_deck(ppt)
    movies = sem.animations(ppt, SLIDE)
    assert len(movies) == 1 and sem.animations(ppt, SLIDE, chosen=movies[0]["id"]) == raw
    assert not sem.animations(ppt, "ppt/slides/slide2.xml", chosen=movies[0]["id"])
    source = sem.source_evidence(ppt, [SLIDE])
    fig = {
        "slide_id": SLIDE,
        "objects": [{"id": "a", "label": "M"}, {"id": "b", "label": "O"}],
        "relations": [{"from": "a", "to": "b", "description": s} for s in ["connected", "tangent"]],
    }
    proofs = sem.assess_relations(fig, source)
    assert [r["basis"] for r in proofs] == ["native_structure", "visual_inference"]


def test_recovery_rejects_wrong_slide_or_uncertain_delivery(monkeypatch, tmp_path):
    item = validated("```json\n{}\n```")
    row = {
        "slide_id": SLIDE,
        "evidence": {
            "active_figure_ids": [item["figure_id"]],
            "model_fingerprint": "fp",
            "pdf_sha256": SOURCE,
            "artifact_sha256": SOURCE,
            "physical_page": 1,
        },
    }
    refs = {SOURCE: [SLIDE]}
    assert recovery._replacement(SOURCE, row, {SOURCE: [None]}, item) == (
        None,
        "source_evidence_changed",
    )
    monkeypatch.setattr(recovery.prep, "_reading_path", lambda key: tmp_path / key)
    monkeypatch.setattr(
        recovery.prep,
        "_cached_reading",
        lambda path, key: ("unknown_delivery", "", "unknown_delivery"),
    )
    assert recovery._replacement(SOURCE, row, refs, item) == (None, "unknown_delivery")


def test_real_edit_entry_keeps_relation_decision_across_figure_accept(
    wb_client, wb_subject, no_worker
):
    from tests.subject_workbench.test_courseware_confirmation import course

    sid, mid, rec, base = course(wb_client, wb_subject)
    item = figures.validate_reply(
        chart(
            kind="diagram",
            objects=[
                {"id": "a", "label": "M", "bbox": BOX},
                {"id": "b", "label": "axis", "bbox": BOX},
            ],
            relations=[{"from": "a", "to": "b", "description": "M lies on the axis", "bbox": BOX}],
        ),
        source_sha256=rec["sha256"],
        image_sha256=PIXELS,
        page=1,
        bbox=BOX,
    )
    figures.write_result(sid, mid, item)

    def submit(action, revision, **body):
        return wb_client.patch(
            base + "/pages/1",
            json={
                "expected_revision": revision,
                "figures": [
                    {
                        "figure_id": item["figure_id"],
                        "revision": item["revision"],
                        "action": action,
                        **body,
                    }
                ],
            },
        )

    rev = wb_client.get(base).json()["revision"]
    assert submit("correct_relation", rev, relation_index=5, text="x").status_code == 400
    corrected = submit("correct_relation", rev, relation_index=0, text="M is above the axis")
    assert corrected.is_success, corrected.text
    view = corrected.json()
    assert view["pages"][0]["figure_edits"][item["figure_id"]]["action"] == "review"
    assert submit("confirm_relation", rev, relation_index=0).status_code == 409
    accepted = submit("accept", view["revision"])
    assert accepted.is_success, accepted.text
    decision = accepted.json()["pages"][0]["figure_edits"][item["figure_id"]]
    assert decision["relation_reviews"]["0"]["text"] == "M is above the axis"


def test_recovered_alternative_does_not_replace_human_figure(
    wb_client, wb_subject, no_worker, monkeypatch
):
    from tests.subject_workbench.test_courseware_confirmation import course
    from deeptutor.subjects import courseware_drafts as drafts

    sid, mid, rec, base = course(wb_client, wb_subject)
    # Reconstitute an active legacy crop whose (valid) machine answer was discarded.
    prior = figures.validate_reply(
        {}, source_sha256=rec["sha256"], page=1, slide_id=None, bbox=BOX, image_sha256=PIXELS
    )
    prior["delivery_status"] = "cached"
    figures.write_result(sid, mid, prior)
    state = drafts._state(sid, mid)
    state["pages"]["1"]["evidence"].update(
        artifact_sha256=rec["sha256"],
        pdf_sha256=rec["sha256"],
        physical_page=1,
        model_fingerprint="fp",
        active_figure_ids=[prior["figure_id"]],
    )
    state["edits"]["1"] = {
        "figures": {
            prior["figure_id"]: {
                "figure_id": prior["figure_id"],
                "revision": prior["revision"],
                "action": "edit",
                "text": "My own account of the plot",
            }
        }
    }
    drafts._save(sid, mid, state)
    key = recovery.prep._digest(
        [rec["sha256"], "fp", PIXELS, 1, BOX, figures.LEGACY_FIGURE_PROMPT, "no-reasoning-v2"]
    )
    raw = "```json\n" + json.dumps(chart()) + "\n```"
    cache = recovery.prep._reading_path(key)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"text": raw, "cache_key": key, "text_digest": recovery.prep._digest(raw)})
    )
    monkeypatch.setattr(recovery.recovery, "_startup_protection", lambda *args: None)
    preview = recovery.replay(sid, mid)
    assert preview["counts"] == {"recoverable_alternative": 1}
    assert recovery.replay(sid, mid, apply=True, expected_digest=preview["digest"])["applied"] == 1
    repeat = recovery.replay(sid, mid)
    assert repeat["counts"] == {"alternative_already_saved": 1}
    assert recovery.replay(sid, mid, apply=True, expected_digest=repeat["digest"])["applied"] == 0
    assert drafts._state(sid, mid) == state
    snap = wb_client.get(base).json()
    detail = wb_client.get(base + "/pages/1/details", params={"revision": snap["revision"]}).json()
    assert detail["figures"][0]["revision"] == prior["revision"]
    assert detail["figure_edits"][prior["figure_id"]]["text"] == "My own account of the plot"
    assert detail["recovered_alternatives"][prior["figure_id"]]["legends"][0]["formula"] == "y=x²"


def test_transport_reasons_survive_validation_storage_and_offline_replay(tmp_path, monkeypatch):
    reason_cases = {
        '{"kind":"chart","objects":[{"id":"a","id":"b"}]}': "duplicate_key",
        '{"kind":"chart","objects":[': "truncated",
        '{"kind":"dia': "truncated",
        '```json\n{"kind":"chart"}': "truncated",
        '{"kind":"chart"} ...': "extra_text",
        'Comment before the figure: {"kind":"chart"}': "extra_text",
        "```json\n{}\n```\nExplanation here.": "extra_text",
        "```json\n```json\n{}\n```\n```": "nested_fence",
        '{"kind":wrong}': "invalid_json",
        '[{"kind":"chart"}]': "not_object",
    }
    monkeypatch.setattr(figures.store, "subject_dir", lambda subject: tmp_path)
    legacy = validated({})
    row = {
        "slide_id": SLIDE,
        "evidence": {
            "pdf_sha256": SOURCE,
            "artifact_sha256": SOURCE,
            "physical_page": 1,
            "active_figure_ids": [legacy["figure_id"]],
            "model_fingerprint": "fp",
        },
    }
    monkeypatch.setattr(recovery.prep, "_reading_path", lambda key: tmp_path / key)
    for raw, suffix in reason_cases.items():
        code = "figure_receipt_" + suffix
        assert figures.decode_exhibit(raw) is None
        item = validated(raw)
        figures.write_result("s", "mat_one", item)
        saved = figures.read_results("s", "mat_one", SOURCE)[0]
        assert saved["status"] == "partial" and saved["receipt_issue"] == code
        assert saved["uncertainties"] == ["invalid_figure_receipt"]
        assert figures.RECEIPT_ISSUES[code] in figures.learning_parts(saved, {})[0][0]
        monkeypatch.setattr(recovery.prep, "_cached_reading", lambda *args: ("cached", raw, None))
        assert recovery._replacement(SOURCE, row, {SOURCE: [SLIDE]}, legacy) == (None, code)
    raw = json.dumps(chart())
    assert figures.decode_exhibit_result("```json\n" + raw + "\n```") == (json.loads(raw), None)


def test_long_pending_figure_blocks_keep_their_own_qualification():
    item = validated(
        chart(
            objects=[{"id": str(i), "label": "A" * 1180 + str(i), "bbox": BOX} for i in range(12)],
            uncertainties=["label unclear"],
            legends=[
                {
                    "formula": "x" * 1150,
                    "style": "r" * 1150,
                    "label": "f" * 1150,
                    "conditions": "z" * 1150,
                    "bbox": BOX,
                }
            ],
        )
    )
    parts = figures.learning_parts(item, {})
    assert all("第 1 页" in text for text, pending in parts if pending)
    assert sum("可能读法" in text for text, p in parts) == 13
    assert any(len(text) > 4000 and "z" * 1150 in text for text, p in parts)
