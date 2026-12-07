"""Bounded wire formats for the questions actually asked about a crop."""

from deeptutor.subjects import courseware_figures as figures


def format_of(payload, frozen):
    """Do not pass unfamiliar question envelopes to the permissive old exhibit parser."""
    if not isinstance(payload, dict):
        return "unsupported"
    ids = {q["id"] for q in frozen}
    legacy = (
        isinstance(payload.get("kind"), str)
        and payload["kind"] in figures.KINDS
        and any(isinstance(payload.get(key), list) for key in ("objects", "relations", "values"))
    )
    keyed = bool(ids.intersection(payload)) or any(
        isinstance(v, dict) and "observations" in v for k, v in payload.items() if k != "answers"
    )
    if ("answers" in payload and keyed) or (("answers" in payload or keyed) and legacy):
        return "ambiguous"
    if "answers" in payload or keyed:
        return "questions"
    return "legacy" if legacy else "unsupported"


_PAIRS = {"panel_dates": ("before", "after"), "visible_change": ("before_shape", "after_shape")}


def _bind_halves(question, observations):
    roles = _PAIRS.get(question["id"])
    if not roles or not any(len(row) == 1 and set(row).intersection(roles) for row in observations):
        return observations, None
    complete = [o for o in observations if isinstance(o, dict) and all(r in o for r in roles)]
    if len(observations) != 2 or any(not isinstance(o, dict) or len(o) != 1 for o in observations):
        return complete, "ambiguous_panel_observations"
    parts = {k: v for o in observations for k, v in o.items()}
    if set(parts) != set(roles):
        return [], "missing_or_ambiguous_panel_role"
    panels = [figures._box(b) for b in question.get("source_panels", [])]
    if len(panels) != 2 or not all(panels):
        return [], "unbound_source_panels"
    # Captions may sit immediately below each image. Use the same bounded
    # margin as the evidence evaluator, and never accept overlapping ownership.
    if question["id"] == "panel_dates":
        panels = [
            [x, max(0, y - 0.15 * (b - y)), r, min(1, b + 0.15 * (b - y))] for x, y, r, b in panels
        ]
    for i, role in enumerate(roles):
        part = parts[role]
        box = figures._box(part.get("bbox")) if isinstance(part, dict) else None
        if not box:
            return [], "unbound_source_panels"
        owners = [
            j
            for j, (x, y, r, b) in enumerate(panels)
            if x <= box[0] and y <= box[1] and box[2] <= r and box[3] <= b
        ]
        if owners != [i]:
            return [], "unbound_source_panels"
    return [parts], None


def normalize_answers(payload, frozen):
    """Return known questions and diagnostics; preserve raw label and box values."""
    questions = {q["id"]: q for q in frozen}
    shape = format_of(payload, frozen)
    if shape != "questions":
        reason = (
            "conflicting_focus_envelopes" if shape == "ambiguous" else "unsupported_focus_envelope"
        )
        return {}, {k: reason for k in ("*", *questions)}
    if "answers" in payload:
        rows = payload["answers"]
        if not isinstance(rows, list) or len(rows) > 12:
            return {}, {k: "invalid_focus_answers" for k in ("*", *questions)}
    else:
        if len(payload) > 12:
            return {}, {k: "invalid_focus_answers" for k in ("*", *questions)}
        rows = []
        for key, item in payload.items():
            if isinstance(item, dict) and item.get("question_id", key) == key:
                rows.append({**item, "question_id": key})
            else:
                rows.append({"question_id": key})

    answers, issues, seen = {}, {}, set()
    for item in rows:
        key = item.get("question_id") if isinstance(item, dict) else None
        if not isinstance(key, str) or key not in questions:
            issues["*"] = "unknown_focus_question"
            continue
        if key in seen:
            issues[key] = "duplicate_focus_question"
            answers.pop(key, None)
            continue
        seen.add(key)
        obs = item.get("observations")
        if not isinstance(obs, list) or len(obs) > 6:
            issues[key] = "invalid_focus_observations"
            continue
        if any(not isinstance(o, dict) for o in obs):
            issues[key] = "invalid_focus_observations"
            obs = [o for o in obs if isinstance(o, dict)]
        bound, problem = _bind_halves(questions[key], obs)
        if problem:
            issues[key] = problem
        answer = {"question_id": key, "observations": bound, "uncertainty": item.get("uncertainty")}
        if problem and key in _PAIRS:
            unbound = []
            for row in obs:
                if row in bound:
                    continue
                for role in _PAIRS[key]:
                    entry = row.get(role)
                    if (
                        isinstance(entry, dict)
                        and isinstance(entry.get("label"), str)
                        and (
                            0 < len(entry["label"].strip()) <= 200
                            and figures._box(entry.get("bbox"))
                        )
                    ):
                        unbound.append({role: {"label": entry["label"], "bbox": entry["bbox"]}})
            if unbound:
                answer["unbound_observations"] = unbound
        answers[key] = answer
    for key in questions.keys() - seen:
        issues[key] = "missing_focus_question"
    return answers, issues
