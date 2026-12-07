import asyncio
from copy import deepcopy
import uuid

from deeptutor.subjects import (
    courseware_preparation as prepare,
)
from deeptutor.subjects import (
    courseware_upgrade as up,
)
from deeptutor.subjects import (
    document_visual,
)
from deeptutor.subjects.learning import budget_ledger
from tests.subject_workbench.test_courseware_confirmation import course


def test_scan_reports_usage_by_kind_and_keeps_wire_limits(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, record, _ = course(wb_client, wb_subject)
    model = {
        "ref": {"profile_id": "vision-p", "model_id": "vision-m", "fingerprint": "f" * 64},
        "recipient": "vision.test",
        "model": "test-model",
    }
    monkeypatch.setattr(up, "_model", lambda: model)
    monkeypatch.setattr(up, "_busy", lambda *args: False)
    box = [0.1, 0.2, 0.3, 0.5]
    orig = up._item

    def item(*args):
        result = orig(*args)
        result["targets"] = [[2, None], [2, box]]
        return result

    monkeypatch.setattr(up, "_item", item)
    asyncio.run(up.scan())
    p = up.status()["plan"]
    assert p["max_calls"] == 2 and p["max_input_tokens"] == 8192
    assert all(
        r["sample_count"] == 0 and r["input_tokens"] is None
        for r in p["historical_estimate"].values()
    )

    def previous(targets, calls, *, frozen=None, identified_full_page=False):
        job = "swj_" + uuid.uuid4().hex
        ledger = budget_ledger.open_for_job(sid, job)
        frozen = frozen or model
        for inputs, outputs, status in calls:
            attempt_id = None
            if identified_full_page:
                key = prepare._digest(
                    [
                        record["sha256"],
                        model["ref"]["fingerprint"],
                        "a" * 64,
                        1,
                        None,
                        document_visual.VISUAL_SYSTEM_PROMPT,
                        "no-reasoning-v2",
                    ]
                )
                attempt_id = "att_" + prepare._digest([job, mid, record["revision"], key])[:32]
            a = ledger.reserve(
                attempt_id=attempt_id,
                input_tokens=1000,
                output_tokens=100,
                model_id="vision-m",
                provider_profile_id="vision-p",
            )
            aid = a["attempt_id"]
            if status == "released":
                ledger.release(aid)
                continue
            ledger.mark_sent(aid)
            if status == "unknown":
                ledger.mark_unknown(aid)
            else:
                ledger.settle(
                    aid,
                    status="succeeded",
                    usage={
                        "actual_input_tokens": inputs,
                        "actual_output_tokens": outputs,
                        "usage_source": "provider_reported",
                        "usage_complete": outputs is not None,
                    },
                )
        up._save(
            "run-" + job,
            {
                "job_id": job,
                "ledger_subject": sid,
                "status": "complete",
                "plan": {
                    "model": frozen,
                    "materials": [
                        {
                            "source_revision": record["revision"],
                            "source_sha256": record["sha256"],
                            "material_id": mid,
                            "subject_id": sid,
                            "targets": targets,
                        }
                    ],
                },
            },
        )
        return job

    previous(
        [[2, None]],
        [
            (100, 10, "ok"),
            (140, 20, "ok"),
            (None, None, "unknown"),
            (0, 0, "released"),
            (50, None, "ok"),
        ],
    )
    previous([[2, box]], [(50, 0, "ok")])
    changed = deepcopy(model)
    changed["ref"]["fingerprint"] = "x" * 64
    previous([[2, None]], [(999, 99, "ok")], frozen=changed)
    previous([[2, None], [2, box]], [(999, 99, "ok")])  # unclassified mixed receipt
    previous([[1, None], [2, box]], [(240, 30, "ok")], identified_full_page=True)
    # A truncated archive must not prevent a fresh plan or turn into a zero-cost sample.
    (up._root() / "run-swj_corrupt.json").write_text("{")
    asyncio.run(up.scan())
    p = up.status()["plan"]
    assert p["max_calls"] == 2 and p["max_input_tokens"] == 8192 and p["max_output_tokens"] == 8192
    assert p["historical_estimate"] == {
        "page": {"targets": 1, "sample_count": 3, "input_tokens": 160, "output_tokens": 20},
        "figure": {"targets": 1, "sample_count": 1, "input_tokens": 50, "output_tokens": 0},
    }


def test_model_changed_during_authorized_upgrade_keeps_the_parent_resumable(
    wb_client, wb_subject, no_worker, monkeypatch
):
    sid, mid, _, _ = course(wb_client, wb_subject)
    model = {
        "ref": {"profile_id": "v", "model_id": "v", "fingerprint": "v"},
        "recipient": "stub",
        "model": "v",
    }
    monkeypatch.setattr(up, "_model", lambda: model)
    monkeypatch.setattr(up, "_busy", lambda *args: False)
    asyncio.run(up.scan())
    plan = up.status()["plan"]
    assert plan["max_calls"] > 0
    up.control(
        "approve", plan["digest"], max_calls=1, max_input_tokens=4096, max_output_tokens=4096
    )
    attempts = []

    async def prepare(_sid, rec, *, ledger, job_id, **kwargs):
        attempts.append((job_id, ledger.path))
        if len(attempts) == 1:
            return {"state": "partial", "reason": "model_changed"}
        return {"state": "prepared", "reason": ""}

    monkeypatch.setattr(up.prepare, "run_material", prepare)
    asyncio.run(up.drive())
    assert up.status()["run"]["status"] == "paused" and up.status()["run"]["done"] == []
    up.control("resume", plan["digest"])
    asyncio.run(up.drive())
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert up.status()["run"]["status"] == "complete" and up.status()["run"]["done"] == [
        sid + "/" + mid
    ]


def test_upgrade_keeps_actionable_preparation_failures_private_until_recognized(
    tmp_path, monkeypatch
):
    """Run a five-material upgrade against frozen identities and a no-send reader."""
    import asyncio
    from contextlib import nullcontext

    from deeptutor.subjects import courseware_upgrade as up

    reasons = (
        "source_changed",
        "pair_changed",
        "layout_reference_changed",
        "material_busy",
        "unexpected",
    )
    model = {"ref": {"fingerprint": "f"}}
    materials = [
        dict(
            subject_id="subject",
            material_id=mid,
            source_revision="r",
            source_sha256="sha",
            strategy="full_page",
            legacy=True,
            targets=[[1, None]],
        )
        for mid in reasons
    ]
    monkeypatch.setattr(up, "_root", lambda **kwargs: tmp_path)
    monkeypatch.setattr(up, "_exclusive", lambda: nullcontext(True))
    monkeypatch.setattr(up, "_model", lambda: model)
    monkeypatch.setattr(up.budget_ledger, "open_for_job", lambda *a, **k: object())
    monkeypatch.setattr(
        up.material_catalog,
        "find_material",
        lambda sid, mid: (
            dict(
                revision="changed" if mid == "source_changed" else "r",
                sha256="sha",
                material_id=mid,
            ),
        ),
    )
    monkeypatch.setattr(
        up.document_pairs,
        "active_variant_context",
        lambda sid, mid: (
            {"document_id": "other", "is_primary": True} if mid == "pair_changed" else None
        ),
    )
    monkeypatch.setattr(
        up.drafts,
        "_state",
        lambda sid, mid: (
            {"layout_reference": {"pdf_sha256": "different"}}
            if mid == "layout_reference_changed"
            else {}
        ),
    )
    monkeypatch.setattr(up, "_busy", lambda sid, mid: mid == "material_busy")
    attempts = []

    async def reader(sid, rec, **kw):
        attempts.append(rec["material_id"])
        raise ValueError("an internal path with user information")

    monkeypatch.setattr(up.prepare, "run_material", reader)
    up._save(
        "run",
        dict(
            status="authorized",
            job_id="swj_test",
            ledger_subject="subject",
            plan={"materials": materials, "model": model},
            budget={},
            done=[],
            errors={},
        ),
    )
    asyncio.run(up.drive())
    saved = up._read("run")
    assert saved["status"] == "partial" and attempts == ["unexpected"]
    assert saved["errors"] == {
        "subject/" + mid: mid if mid != "unexpected" else "ValueError" for mid in reasons
    }
