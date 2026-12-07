"""Workspace-scoped, explicit authorization for outstanding courseware pages and figures."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import contextmanager
import logging
from math import ceil
from urllib.parse import urlsplit
import uuid

from deeptutor.subjects import (
    courseware_drafts as drafts,
    courseware_focus,
)
from deeptutor.subjects import (
    courseware_preparation as prepare,
)
from deeptutor.subjects import (
    document_auto_repair,
    document_pairs,
    document_visual,
    json_store,
    material_catalog,
    store,
    workbench_jobs,
)
from deeptutor.subjects.errors import SubjectStorageError
from deeptutor.subjects.json_store import fcntl
from deeptutor.subjects.learning import budget_ledger
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

log = logging.getLogger(__name__)
_RUNNING = set()


def _root(*, create=True):
    workspace = store.subjects_root().parent
    path = json_store.confined(workspace, workspace / "courseware-upgrade")
    if create:
        json_store.make_directory(path)
    return path


def _read(name):
    return json_store.read_object(_root(create=False) / (name + ".json"), default={})


def _save(name, value):
    json_store.atomic_write_object(_root() / (name + ".json"), value)


@contextmanager
def _exclusive():
    if fcntl is None:
        yield False
        return
    path = _root()
    lock = json_store.confined(path, path / "worker.lock")
    with lock.open("a+b") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def _model():
    ref = document_auto_repair._model_ref()
    if not ref:
        return None
    try:
        resolved = document_visual.resolve_model_ref(ref)
    except WorkbenchError:
        return None
    runtime = resolved["runtime"]
    endpoint = runtime.get("base_url") or runtime.get("base_url_override") or ""
    # Never return credentials, query strings or secret-bearing URL paths.
    return {
        "ref": ref,
        "recipient": urlsplit(endpoint).hostname or "",
        "model": runtime.get("model") or ref["model_id"],
    }


def in_flight(sid, mid):
    run = _read("run")
    return run.get("status") in {"running", "authorized"} and any(
        m["subject_id"] == sid and m["material_id"] == mid for m in run["plan"]["materials"]
    )


def _busy(sid, mid):
    return any(
        j["status"] in {"queued", "running", "cancelling"}
        and any(m.get("material_id") == mid for m in j.get("source_set") or [])
        for j in workbench_jobs.list_job_records(sid)
    )


def _item(sid, rec, state, pair, model=None, scopes=None):
    mid = rec["material_id"]
    targets = []
    reused = held = 0
    supplements = []
    preserve_figures = set()
    for n in range(1, state["total_pages"] + 1):
        row = state["pages"].get(str(n), {})
        status = row.get("status")
        supplement = prepare.needs_transcript_only(row)
        if supplement:
            preserve_figures.add(n)
            if status != "unknown_delivery":
                supplements.append(n)
        if status == "cached" and not supplement:
            reused += 1
        if status == "unknown_delivery":
            held += 1
        elif supplement or status not in {"success", "cached", "native", "blank", "unchanged"}:
            targets.append([n, None])
    figures = drafts.current_figures(sid, mid, state)
    for fig in figures:
        if fig["page"] in preserve_figures or fig.get("status") != "pending":
            continue
        if fig.get("delivery_status") == "unknown_delivery" or "unknown_delivery" in (
            fig.get("uncertainties") or []
        ):
            held += 1
        else:
            targets.append([fig["page"], fig["bbox"]])
    region_targets = []
    seen_regions = set()
    snapshot = drafts.view(sid, mid)
    focus_error = None
    try:
        focused, blocked = courseware_focus.targets(
            sid, rec, state, snapshot, (model or {}).get("ref"), scopes=scopes
        )
    except (WorkbenchError, OSError, ValueError, RuntimeError):
        focused, blocked = [], 0
        focus_error = "figure_reference_unavailable"
    held += blocked
    for target in prepare.remaining_text_regions(snapshot):
        n = target["page"]
        if n in preserve_figures:
            continue
        ev = state["pages"].get(str(n), {}).get("evidence", {})
        records = [
            e
            for e in ev.get("region_transcripts", [])
            if prepare._region_key(n, e) == prepare._region_key(n, target)
            and e.get("pdf_sha256") == ev.get("pdf_sha256")
            and e.get("model_fingerprint") == ev.get("model_fingerprint")
        ]
        if any(e.get("status") == "unknown_delivery" for e in records):
            held += 1
        elif not any(e.get("text") for e in records):
            region_targets.append(target)
            seen_regions.add((n, tuple(target["bbox"])))
    return {
        "subject_id": sid,
        "material_id": mid,
        "name": rec["filename"],
        "source_revision": rec["revision"],
        "source_sha256": rec["sha256"],
        "pages": state["total_pages"],
        "figures": len(figures),
        "reused": reused,
        "unknown_delivery": held,
        "document_id": (pair or {}).get("document_id"),
        "strategy": state["strategy"],
        "legacy": state["legacy"],
        "layout_sha256": (state.get("layout_reference") or {}).get("pdf_sha256"),
        "targets": targets,
        "text_region_targets": region_targets,
        "focus_targets": focused,
        "text_region_calls": len(seen_regions),
        "transcript_only_pages": supplements,
        "error": state.get("preparation_error") or focus_error,
    }


def _verified_usage(row):
    return (
        row.get("status") in {"succeeded", "failed"}
        and row.get("sent_at")
        and row.get("settled_at")
        and not row.get("released")
        and not row.get("cache_reused")
        and row.get("usage_source") == "provider_reported"
        and row.get("usage_complete") is True
        and all(
            type(row.get(k)) is int and row[k] >= 0
            for k in ("actual_input_tokens", "actual_output_tokens")
        )
    )


def _attempt_kinds(sid, item, job_id, fingerprint):
    """Reconstruct the exact request identities used by the courseware reader."""
    from deeptutor.subjects import courseware_figures

    mid, sha = item["material_id"], item.get("source_sha256") or item.get("sha256")
    revision = item.get("source_revision") or item.get("material_revision")
    state = drafts._state(sid, mid)
    if not state or state.get("source_sha256") != sha or state.get("source_revision") != revision:
        return {}
    kinds = {}

    def register(n, image, box, prompt, scope=None):
        if not image:
            return
        identity = [sha, fingerprint, image, n, box, prompt, "no-reasoning-v2"]
        if scope is not None:
            identity.append(scope)
        key = prepare._digest(identity)
        aid = "att_" + prepare._digest([job_id, mid, revision, key])[:32]
        kinds[aid] = "text_region" if prompt == prepare.REGION_TEXT_PROMPT else ("page" if box is None else "figure")

    for t in item.get("focus_targets", []):
        register(t["page"], t["image_sha256"], t["bbox"], courseware_focus._prompt(t),
                 [t["pdf_sha256"], t["slide_id"]])
    figures = drafts.current_figures(sid, mid, state)
    by_id = {f["figure_id"]: f for f in figures}
    allowed = {(n, tuple(box)) for n, box in item["targets"] if box} if "targets" in item else None
    for f in figures:
        register(f["page"], f.get("image_sha256"), f["bbox"], courseware_figures.FIGURE_PROMPT)
    for num, page in state.get("pages", {}).items():
        ev = page.get("evidence") or {}
        n = int(num)
        for entry in ev.get("region_transcripts", []):
            register(
                n,
                entry.get("image_sha256"),
                entry.get("bbox"),
                prepare.REGION_TEXT_PROMPT,
                [entry.get("pdf_sha256"), entry.get("slide_id")],
            )
        register(n, ev.get("image_sha256"), None, document_visual.VISUAL_SYSTEM_PROMPT)
        register(n, ev.get("image_sha256"), None, prepare.TRANSCRIPT_ONLY_PROMPT)
        register(n, ev.get("image_sha256"), None, prepare.PAGE_BODY_PROMPT)
        frozen = [
            {"bbox": by_id[fid]["bbox"], "image_sha256": by_id[fid]["image_sha256"]}
            for fid in (ev.get("active_figure_ids") or [])[:4]
            if fid in by_id
            and by_id[fid].get("image_sha256")
            and (allowed is None or (n, tuple(by_id[fid]["bbox"])) in allowed)
        ]
        if frozen:
            register(n, ev.get("image_sha256"), None, prepare._combined_prompt(frozen))
            register(n, ev.get("image_sha256"), None, prepare._legacy_combined_prompt(frozen))
    return kinds


def _historical_estimate(model, subjects, materials):
    targets = {"page": 0, "figure": 0}
    for m in materials:
        if m.get("text_region_calls"):
            targets["text_region"] = targets.get("text_region", 0) + m["text_region_calls"]
        targets["figure"] += sum(not target.get("cache_available") for target in m.get("focus_targets", []))
        for _, box in m["targets"]:
            targets["page" if box is None else "figure"] += 1
    samples = defaultdict(list)
    seen = set()
    ref = (model or {}).get("ref") or {}

    def collect(sid, lid, job, sources, fixed=None):
        if sid not in subjects or not lid or not job:
            return
        try:
            ledger = budget_ledger.BudgetLedger(sid, lid)
            if not ledger.path.is_file():
                return
            attempts = [
                row
                for row in ledger.summary()["attempts"]
                if _verified_usage(row)
                and row["provider_profile_id"] == ref.get("profile_id")
                and row["model_id"] == ref.get("model_id")
            ]
            if not attempts:
                return
            kinds = {}
            if not fixed:
                for m in sources:
                    scope = m.get("subject_id", sid)
                    if scope in subjects and m.get("material_id"):
                        kinds.update(_attempt_kinds(scope, m, job, ref["fingerprint"]))
            for row in attempts:
                uid = (sid, lid, row["attempt_id"])
                # A suffix represents a reservation released before dispatch.
                kind = fixed or kinds.get(row["attempt_id"].split("-", 1)[0])
                if kind and uid not in seen:
                    seen.add(uid)
                    samples[kind].append((row["actual_input_tokens"], row["actual_output_tokens"]))
        except (
            SubjectStorageError,
            WorkbenchError,
            OSError,
            ValueError,
            KeyError,
            budget_ledger.BudgetError,
        ):
            log.warning("Could not verify historical courseware receipt for %s", lid)

    if ref.get("fingerprint"):
        for path in [_root() / "run.json", *sorted(_root().glob("run-swj_*.json"))]:
            if path.is_symlink() or not path.is_file():
                continue
            try:
                run = json_store.read_object(path, default={})
            except (SubjectStorageError, OSError):
                log.warning("Ignoring unreadable archived courseware upgrade receipt")
                continue
            plan = run.get("plan") or {}
            if plan.get("model") != model:
                continue
            sources = plan.get("materials") or []
            kinds = {
                "page" if box is None else "figure"
                for m in sources
                for _, box in m.get("targets") or []
            }
            if any(m.get("focus_targets") for m in sources):
                kinds.add("figure")
            if any(m.get("text_region_targets") for m in sources):
                kinds.add("text_region")
            collect(
                run.get("ledger_subject"),
                run.get("job_id"),
                run.get("job_id"),
                sources,
                next(iter(kinds)) if len(kinds) == 1 else None,
            )
        for sid in subjects:
            for job in workbench_jobs.list_job_records(sid):
                meta = job.get("metadata") or {}
                if (meta.get("auto_repair") or {}).get("model_ref") == ref and meta.get(
                    "courseware_results"
                ):
                    collect(
                        sid,
                        meta.get("budget_ledger_id") or job["job_id"],
                        job["job_id"],
                        job.get("source_set") or [],
                    )
    estimate = {}
    for kind, count in targets.items():
        rows = samples[kind]
        estimate[kind] = {
            "targets": count,
            "sample_count": len(rows),
            "input_tokens": ceil(sum(r[0] for r in rows) * count / len(rows)) if rows else None,
            "output_tokens": ceil(sum(r[1] for r in rows) * count / len(rows)) if rows else None,
        }
    return estimate


async def scan():
    with _exclusive() as acquired:
        if not acquired or _read("run").get("status") in {"authorized", "running", "paused"}:
            return
        model = await asyncio.to_thread(_model)
        prior_plan = _read("plan")
        scopes = prior_plan.get("focus_scopes", {})
        entries = []
        subjects = await asyncio.to_thread(store.load_subjects)
        for subject in subjects:
            sid = subject["id"]
            for rec in (await asyncio.to_thread(material_catalog.effective_materials, sid))[0]:
                if not drafts.eligible(rec):
                    continue
                mid = rec["material_id"]
                if await asyncio.to_thread(_busy, sid, mid):
                    continue
                pair = await asyncio.to_thread(document_pairs.active_variant_context, sid, mid)
                if pair and not pair["is_primary"]:
                    continue
                state = drafts._state(sid, mid)
                legacy = not state or state.get("legacy", False)
                # A new courseware upload may already have exhausted its original ledger.
                # A fresh consent sheet lists only the remaining physical targets.
                if legacy or not state.get("total_pages") or state.get("layout_reference"):
                    try:
                        await prepare.run_material(
                            sid,
                            rec,
                            ledger=None,
                            job_id="offline",
                            strategy=state.get("strategy", "all_pages"),
                            enabled=False,
                            legacy=legacy,
                        )
                    except (ValueError, OSError, RuntimeError, WorkbenchError) as exc:
                        drafts.record_problem(sid, rec, exc, legacy=legacy)
                state = drafts._state(sid, mid)
                if state:
                    if await asyncio.to_thread(
                        courseware_focus.reassess_cached_relations, sid, rec, state
                    ):
                        state = drafts._state(sid, mid)
                    row = await asyncio.to_thread(
                        _item, sid, rec, state, pair, model, **({"scopes": scopes} if scopes else {})
                    )
                    for target in row["focus_targets"][:]:
                        if target.get("cache_available"):
                            try:
                                result = await courseware_focus.execute(
                                    sid, rec, target, None, "offline", model["ref"], lambda: False,
                                    allow_send=False,
                                )
                            except (WorkbenchError, OSError, ValueError, RuntimeError):
                                row["focus_targets"].remove(target)
                                row["error"] = "figure_reference_unavailable"
                                continue
                            if result in {"success", "cached", "retained", "failed", "unknown_delivery", "partial", "unanswered"}:
                                row["focus_targets"].remove(target)
                                row["reused"] += int(result in {"success", "cached", "retained"})
                                row["unknown_delivery"] += int(result == "unknown_delivery")
                                if result in {"partial","unanswered"}:
                                    row["error"] = "focus_questions_"+result
                    if (
                        row["targets"]
                        or row["text_region_targets"]
                        or row["focus_targets"]
                        or row["unknown_delivery"]
                        or row["error"]
                    ):
                        entries.append(row)
        calls = sum(len(m["targets"]) + m["text_region_calls"] + len(m.get("focus_targets", [])) for m in entries)
        plan = {
            "materials": entries,
            "model": model,
            "max_calls": calls,
            "max_input_tokens": calls * prepare.RESERVED_INPUT,
            "max_output_tokens": calls * prepare.MAX_SINGLE_OUTPUT,
            "max_single_output": 4096,
            "concurrency": 1,
        }
        plan["historical_estimate"] = await asyncio.to_thread(
            _historical_estimate, model, {s["id"] for s in subjects}, entries
        )
        plan["previous_run"] = _read("run").get("job_id")
        if scopes:
            plan["focus_scopes"] = scopes
        if prior_plan.get("scope_revision"):
            plan["scope_revision"] = prior_plan["scope_revision"]
        plan["digest"] = drafts._digest(plan)
        with json_store.json_transaction(_root()):
            if _read("run").get("status") not in {"authorized", "running", "paused"}:
                _save("plan", plan)


_UNCHANGED_REFERENCE = object()


def set_focus_scope(
    digest,
    material_subject_id,
    material_id,
    page,
    image_sha256,
    question,
    question_id,
    participants,
    common_reference=_UNCHANGED_REFERENCE,
):
    """Change only an unapproved local sheet. Never authorizes a ledger or enqueues work."""
    sid = material_subject_id
    with _exclusive() as acquired:
        if not acquired:
            raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
        with json_store.json_transaction(_root()):
            plan = _read("plan")
            if plan.get("digest") != digest or _read("run").get("status") in {
                "running",
                "authorized",
                "paused",
            }:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            model = plan.get("model")
            if not model or _model() != model:
                raise WorkbenchError(
                    WorkbenchCode.REVISION_CONFLICT, detail="模型已变化，请刷新清单。"
                )
            material = next(
                (
                    m
                    for m in plan["materials"]
                    if m["subject_id"] == sid and m["material_id"] == material_id
                ),
                None,
            )
            if not material:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            targets = [
                t
                for t in material.get("focus_targets", [])
                if t["question"] == question
                and t["page"] == page
                and t["image_sha256"] == image_sha256
            ]
            if (
                len(targets) != 1
                or targets[0].get("prompt_version") != courseware_focus.evidence.VERSION
            ):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            target = targets[0]
            rec = drafts._record(sid, material_id)
            state = drafts._state(sid, material_id)
            if (
                not drafts._match(rec, state)
                or rec["revision"] != material["source_revision"]
                or rec["sha256"] != material["source_sha256"]
                or _busy(sid, material_id)
            ):
                raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
            courseware_focus._target_frame(sid, rec, target)
            parent = next(
                (
                    f
                    for f in drafts.current_figures(sid, material_id, state)
                    if f["figure_id"] == target.get("parent_id")
                ),
                None,
            )
            if target.get("parent_id") and (
                not parent
                or parent["revision"] != target["parent_revision"]
                or courseware_focus._whole_figure_override(state, page, target["parent_id"])
            ):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            base = courseware_focus.evidence.base_for_target(target, parent)
            selections = dict(target.get("participant_selections") or {})
            try:
                frozen = courseware_focus.evidence.with_participants(base, selections)
            except ValueError as exc:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT) from exc
            if frozen != target.get("questions"):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if not any(q["id"] == question_id and q.get("participants") for q in base):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="该问题没有可选择的对象。")
            option = next(q for q in base if q["id"] == question_id)
            previous = next(q for q in frozen if q["id"] == question_id)
            reference = previous.get("common_reference") if common_reference is _UNCHANGED_REFERENCE else common_reference
            selections[question_id] = (
                {"participants": participants, "common_reference": reference} if reference else participants
            )
            try:
                updated = courseware_focus.evidence.with_participants(base, selections)
            except ValueError as exc:
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail=("请选择清单中的海域，并填写单一地物名称作为共同参照物。"
                            if question_id == "land_water" else "请选择清单中的对象。峰值比较至少选择两条曲线。"),
                ) from exc
            if updated == target["questions"]:
                return
            if set(participants) == set(option["participants"]) and not reference:
                selections.pop(question_id)
            selections = {
                q["id"]: ({"participants": q["participants"], "common_reference": q["common_reference"]}
                          if q.get("common_reference") else q["participants"])
                for q in updated if q["id"] in selections
            }
            old_key = courseware_focus._cache_key(rec, model["ref"], target)
            if selections:
                target["participant_selections"] = selections
            else:
                target.pop("participant_selections", None)
            target["questions"] = courseware_focus.evidence.with_participants(base, selections)
            key = courseware_focus._cache_key(rec, model["ref"], target)
            row = state["pages"][str(page)]
            recorded = row.get("focus_receipts", {}).get(key)
            cached = prepare._cached_reading(prepare._reading_path(key), key)
            if courseware_focus.pending_delivery(
                rec, model["ref"], target, base, row, other_key=old_key
            ):
                raise WorkbenchError(
                    WorkbenchCode.REVISION_CONFLICT,
                    detail="这一区域已有送达状态未知的请求，请先核实。",
                )
            target["cache_available"] = bool(
                recorded or (cached and cached[0] in {"cached", "failed"})
            )
            scopes = plan.setdefault("focus_scopes", {})
            identifier = courseware_focus.scope_id(rec, model["ref"], target, base)
            if selections:
                scopes[identifier] = selections
            else:
                scopes.pop(identifier, None)
            if not scopes:
                plan.pop("focus_scopes", None)
            calls = sum(
                len(m["targets"])
                + m["text_region_calls"]
                + sum(not t.get("cache_available") for t in m.get("focus_targets", []))
                for m in plan["materials"]
            )
            if calls != plan["max_calls"]:
                plan["historical_estimate"] = _historical_estimate(
                    model, {sub["id"] for sub in store.load_subjects()}, plan["materials"]
                )
            plan.update(
                scope_revision=uuid.uuid4().hex,
                max_calls=calls,
                max_input_tokens=calls * prepare.RESERVED_INPUT,
                max_output_tokens=calls * prepare.MAX_SINGLE_OUTPUT,
            )
            plan.pop("digest", None)
            plan["digest"] = drafts._digest(plan)
            _save("plan", plan)


def status():
    plan, run = _read("plan"), _read("run")
    if run.get("status") in {"authorized", "running", "paused"}:
        plan = run["plan"]
    result = {"plan": plan, "run": {k: v for k, v in run.items() if k not in {"plan", "model"}}}
    if run.get("job_id"):
        try:
            ledger = budget_ledger.BudgetLedger(run["ledger_subject"], run["job_id"]).summary()
            result["usage"] = {
                k: ledger.get(k)
                for k in (
                    "wire_calls",
                    "actual_input_tokens",
                    "actual_output_tokens",
                    "unknown_attempts",
                    "remaining",
                )
            }
            reported = [row for row in ledger["attempts"] if _verified_usage(row)]
            result["usage"]["reported_calls"] = len(reported)
            if ledger["wire_calls"]:
                for key in ("actual_input_tokens", "actual_output_tokens"):
                    measured = [
                        row[key]
                        for row in ledger["attempts"]
                        if row.get("sent_at")
                        and row.get("usage_source") == "provider_reported"
                        and type(row.get(key)) is int
                        and row[key] >= 0
                    ]
                    result["usage"][key] = sum(measured) if measured else None
        except (OSError, WorkbenchError, budget_ledger.BudgetError):
            pass
    return result


def control(action, digest, *, max_calls=None, max_input_tokens=None, max_output_tokens=None):
    with json_store.json_transaction(_root()):
        plan = _read("plan")
        run = _read("run")
        if action == "approve":
            if run.get("digest") == digest and run.get("status") in {
                "authorized",
                "running",
                "paused",
                "complete",
                "partial",
            }:
                return
            if (
                run.get("status") in {"authorized", "running", "paused"}
                or plan.get("digest") != digest
            ):
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            if (
                not plan.get("model")
                or not plan["model"].get("recipient")
                or not plan["max_calls"]
                or _model() != plan["model"]
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="暂无可授权的目标或视觉模型已变更。"
                )
            bounds = [max_calls, max_input_tokens, max_output_tokens]
            if any(
                type(v) != int or not 0 < v <= plan[k]
                for k, v in zip(("max_calls", "max_input_tokens", "max_output_tokens"), bounds)
            ):
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT, detail="请核对预算单上的调用和 token 上限。"
                )
            if run:
                _save("run-" + run["job_id"], run)
            run = {
                "status": "authorized",
                "digest": digest,
                "plan": plan,
                "job_id": "swj_" + uuid.uuid4().hex,
                "ledger_subject": next(
                    m["subject_id"]
                    for m in plan["materials"]
                    if m["targets"] or m.get("text_region_targets") or m.get("focus_targets")
                ),
                "done": [],
                "errors": {},
                "budget": {
                    "version": 2,
                    "mode": "limited",
                    "max_wire_calls": max_calls,
                    "max_input_tokens": max_input_tokens,
                    "max_output_tokens": max_output_tokens,
                    "max_single_output": 4096,
                    "max_concurrency": 1,
                    "deadline_seconds": 7 * 86400,
                },
            }
        else:
            if run.get("digest") != digest:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            states = {
                "pause": ({"authorized", "running"}, "paused"),
                "resume": ({"paused"}, "authorized"),
                "cancel": ({"authorized", "running", "paused"}, "cancelled"),
            }
            if action not in states:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT)
            allowed, new = states[action]
            if run.get("status") == new:
                return
            if run.get("status") not in allowed:
                raise WorkbenchError(WorkbenchCode.REVISION_CONFLICT)
            run["status"] = new
        _save("run", run)


async def drive():
    with _exclusive() as acquired:
        if not acquired:
            return
        with json_store.json_transaction(_root()):
            run = _read("run")
            if run.get("status") not in {"authorized", "running"}:
                return
            if _model() != run["plan"]["model"]:
                run["status"] = "paused"
                run["reason"] = "model_changed"
                _save("run", run)
                return
            run["status"] = "running"
            _save("run", run)
        ledger = budget_ledger.open_for_job(
            run["ledger_subject"], run["job_id"], budget=run["budget"]
        )

        def cancelled():
            return _read("run").get("status") != "running"

        deferred = []
        focused = []
        results = {}
        for item in run["plan"]["materials"]:
            if cancelled():
                return
            mid = item["material_id"]
            key = item["subject_id"] + "/" + mid
            if not (item["targets"] or item.get("text_region_targets") or item.get("focus_targets")) or key in run["done"]:
                continue
            try:
                sid = item["subject_id"]
                rec = material_catalog.find_material(sid, mid)[0]
                if (rec["revision"], rec["sha256"]) != (
                    item["source_revision"],
                    item["source_sha256"],
                ):
                    raise ValueError("source_changed")
                pair = document_pairs.active_variant_context(sid, mid)
                if (
                    (pair or {}).get("document_id") != item.get("document_id")
                    or pair
                    and not pair["is_primary"]
                ):
                    raise ValueError("pair_changed")
                if (drafts._state(sid, mid).get("layout_reference") or {}).get(
                    "pdf_sha256"
                ) != item.get("layout_sha256"):
                    raise ValueError("layout_reference_changed")
                if _busy(sid, mid):
                    raise ValueError("material_busy")
                result = {"state": "prepared"}
                if item["targets"] or item.get("text_region_targets"):
                    result = await prepare.run_material(
                        sid,
                        rec,
                        ledger=ledger,
                        job_id=run["job_id"],
                        strategy=item["strategy"],
                        authorized_model_ref=run["plan"]["model"]["ref"],
                        enabled=True,
                        cancel=cancelled,
                        legacy=item["legacy"],
                        authorized_targets={(p, tuple(b) if b else None) for p, b in item["targets"]},
                        transcript_only_pages=set(item.get("transcript_only_pages", [])),
                        text_region_targets=item.get("text_region_targets", []),
                        deferred=deferred,
                    )
                focused.extend((key, sid, rec, t) for t in item.get("focus_targets", []))
                results[key] = result
            except (
                WorkbenchError,
                OSError,
                ValueError,
                RuntimeError,
                budget_ledger.BudgetError,
            ) as exc:
                code = getattr(exc, "code", None)
                reason = getattr(code, "value", code) or type(exc).__name__
                if isinstance(exc, ValueError) and str(exc) in {
                    "source_changed", "pair_changed", "layout_reference_changed", "material_busy",
                }:
                    reason = str(exc)
                results[key] = {"state": "partial", "reason": reason}
        await prepare.finish_deferred(deferred)
        for key, sid, rec, target in focused:
            if cancelled():
                return
            try:
                status = await courseware_focus.execute(
                    sid, rec, target, ledger, run["job_id"], run["plan"]["model"]["ref"], cancelled,
                    allow_send=not target.get("cache_available", False),
                )
            except (WorkbenchError, OSError, ValueError, RuntimeError, budget_ledger.BudgetError) as exc:
                status = str(getattr(exc, "code", None) or type(exc).__name__)
            if status not in {"success", "cached", "retained"}:
                results[key].update(state="partial", reason=status)
        with json_store.json_transaction(_root()):
            run = _read("run")
            if run["status"] == "running":
                if _model() != run["plan"]["model"] or any(
                    r.get("reason") == "model_changed" for r in results.values()
                ):
                    # The parent's ledger and precise receipts survive a configuration pause.
                    # Reuse them when the authorized profile returns, including work done
                    # elsewhere in this batch just before the configuration changed.
                    run.update(status="paused", reason="model_changed")
                    _save("run", run)
                    return
                for key, result in results.items():
                    run["done"].append(key)
                    if result.get("state") == "partial" or result.get("reason"):
                        run["errors"][key] = result.get("reason") or "unresolved"
                run["status"] = "partial" if run["errors"] else "complete"
                _save("run", run)


async def resume_when_available():
    # A scan or a just-paused task can still hold the nonblocking worker lock.
    while _read("run").get("status") == "authorized":
        await drive()
        if _read("run").get("status") == "authorized":
            await asyncio.sleep(0.5)


async def _visible_workspaces(operation):
    from deeptutor.multi_user import context
    from deeptutor.subjects.document_repair_recovery import _registered_scopes

    # Called at process startup in the admin scope. A call from an authenticated
    # workspace must never enumerate other tenants.
    owners = (
        [None] if context.get_current_user_or_none() is not None else [None, *_registered_scopes()]
    )
    for owner in owners:
        token = context.set_current_user(owner) if owner is not None else None
        try:
            await operation()
        except Exception:
            log.exception("Courseware startup step failed in an individual workspace")
        finally:
            if token is not None:
                context.reset_current_user(token)


async def recover_visible(*, resume_reading_jobs=None):
    from deeptutor.subjects import courseware_receipt_recovery

    async def repair_local_receipts():
        await asyncio.to_thread(courseware_receipt_recovery.recover_workspace)

    async def resume_authorized_and_scan():
        if await asyncio.to_thread(store.load_subjects):
            await drive()
            await scan()

    # Local migration runs for every tenant before any long-running old OCR round.
    # It has no ledger/model/scheduler and does not create upgrade authorizations.
    await _visible_workspaces(repair_local_receipts)
    if resume_reading_jobs is not None:
        await resume_reading_jobs()
    await _visible_workspaces(resume_authorized_and_scan)


def schedule(coro):
    async def guarded():
        try:
            await coro
        except Exception:
            log.exception("Courseware upgrade worker interrupted")

    task = asyncio.create_task(guarded())
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)
