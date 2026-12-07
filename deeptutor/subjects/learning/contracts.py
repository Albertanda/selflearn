"""SL-01 pure domain and wire contracts (C01-C16).

This module is the server-side authority for the *new* multi-subject learning
objects.  It does not import a router, settings, PathService, model client or
filesystem helper: importing it must not read or create a file, open a socket,
or mutate process state.  Persistence and legacy projection are separate
modules built on top of these shapes.

Identity
--------
Resources are identified by ``(trusted_owner_scope, subject_id, entity_id)``.
The subject id comes from the authenticated route, never from a request body.
:func:`validate_identity` therefore takes the trusted scope and route subject as
arguments and rejects a body that disagrees with either.

Strictness and compatibility
----------------------------
Version-1 objects are closed: unknown fields are rejected rather than silently
dropped, and every schema carries ``schema_version: 1`` where it is a stored
entity.  Forward compatibility is explicit through ``schema_version`` and
through domain-specific unknown values (``content.kind=unknown``,
``legacy_unmapped``), never through an unvalidated ``any`` grab-bag.  Legacy
JSON is projected read-only and is not relabelled as version 1.

Bounds are expressed in Unicode code points for text ranges and in
milliseconds for audio; byte/UTF-16 offsets are not accepted.  Every location
carries the revision of the material it was resolved against.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

SCHEMA_VERSION = 1
MAX_TEXT = 20_000
MAX_LIST = 500
MAX_CURSOR = 1024
MAX_LIMIT = 20
DEFAULT_LIMIT = 10
MAX_SAFE_INTEGER = 9_007_199_254_740_991

SUBJECT_ID_RE = re.compile(r"^[a-z0-9\u4e00-\u9fff][a-z0-9\u4e00-\u9fff-]{0,63}$")
UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
HASH_RE = re.compile(r"^[0-9a-f]{64}$")
ENTITY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,11}_[A-Za-z0-9_-]{1,100}$")
ASSET_REF_RE = re.compile(r"^asset_[A-Za-z0-9_-]{1,100}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}$")

NO_QUALITY = ("unlocated",)

CONTENT_KINDS = ("text", "math", "code", "table", "image", "caption", "unknown")
COMPLETENESS = ("complete", "partial", "incomplete", "unknown")
PROCESSING = ("pending", "processed", "failed", "unsupported")
RISK = ("pass", "warning", "error", "unknown")
REVIEW_STATES = ("unreviewed", "accepted", "rejected", "proposed", "confirmed")
# Quality uses the review subset; relations use the proposal subset.
QUALITY_REVIEW = ("unreviewed", "accepted", "rejected")
RELATION_REVIEW = ("proposed", "confirmed", "rejected")
VALIDITY = ("current", "stale", "deleted", "unavailable")
NODE_KINDS = ("unit", "chapter", "section", "topic", "custom")
MATERIAL_ROLES = ("primary", "reference", "practice", "assessment", "lecture", "unspecified")
ROLE_SOURCES = ("explicit", "inherited", "default")
CONCEPT_KINDS = (
    "concept",
    "definition",
    "principle",
    "theorem",
    "formula",
    "method",
    "procedure",
    "case",
    "pattern",
    "other",
)
ORIGINS = ("source_explicit", "user_asserted", "ai_inferred")
RELATION_ORIGINS = ("source_explicit", "user_asserted", "ai_inferred")
PREDICATES = (
    "explains",
    "exercises",
    "similar_to",
    "same_question",
    "exam_signal",
    "wrong_attempt_of",
    "requires",
    "applies_under",
)
ENTITY_KINDS = ("material", "concept", "question", "exam_signal", "wrong_entry", "course_node")
QUERY_MODES = ("factual", "exploratory")
QUERY_INTENTS = ("exact", "concept", "question", "relation", "exam", "exploratory", "unknown")
MATCHED_BY = ("exact", "keyword", "vector", "relation", "exam", "filter")
PIPELINE_STAGES = (
    "document_parse",
    "document_visual",
    "quality",
    "publish",
    "retrieval_index",
    "study_index",
    "review",
)
PIPELINE_STEP_STATUS = (
    "queued",
    "running",
    "skipped",
    "blocked_configuration",
    "awaiting_review",
    "budget_exhausted",
    "failed",
    "completed",
)
PIPELINE_STATUS = (
    "queued",
    "running",
    "awaiting_review",
    "budget_exhausted",
    "partial",
    "completed",
    "failed",
    "cancelled",
    "blocked_configuration",
)
USAGE_SOURCES = ("provider_reported", "local_estimate", "unavailable")

COMMAND_ACTIONS = (
    "upload-followup",
    "organize",
    "continue",
    "adopt-update",
    "course",
    "concept",
    "relation_review",
)

# C15 is frozen here so the backend and frontend cannot each guess a path.
API_ROUTES: dict[str, dict[str, str]] = {
    "overview": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/overview"},
    "course": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/course"},
    "concepts": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/concepts"},
    "questions": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/questions"},
    "relations": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/relations"},
    "pipeline_run": {
        "method": "GET",
        "path": "/api/v1/subjects/{subject_id}/learning/pipelines/{run_id}",
    },
    "pipeline_runs": {
        "method": "POST",
        "path": "/api/v1/subjects/{subject_id}/learning/pipeline-runs",
    },
    "query": {"method": "POST", "path": "/api/v1/subjects/{subject_id}/learning/query"},
    "budget_settings": {"method": "GET", "path": "/api/v1/subjects/{subject_id}/learning/budget-settings"},
    "course_commands": {
        "method": "POST",
        "path": "/api/v1/subjects/{subject_id}/learning/course/commands",
    },
    "concept_commands": {
        "method": "POST",
        "path": "/api/v1/subjects/{subject_id}/learning/concepts/commands",
    },
    "relation_review": {
        "method": "POST",
        "path": "/api/v1/subjects/{subject_id}/learning/relations/review",
    },
}

# These endpoints are read-only even though query is POST.  A query must not
# create an index, migrate data, or start a model job.
READ_ONLY_ROUTES = frozenset({"overview", "course", "concepts", "questions", "relations", "pipeline_run", "query"})


class ContractCode(str):
    """Stable machine codes for pure contract failures."""

    INVALID_INPUT = "invalid_input"
    UNKNOWN_SCHEMA = "unknown_schema"
    UNSUPPORTED_VERSION = "unsupported_schema_version"
    UNKNOWN_FIELD = "unknown_field"
    INVALID_RANGE = "invalid_range"
    INVALID_ENUM = "invalid_enum"
    IDENTITY_MISMATCH = "identity_mismatch"
    CROSS_SUBJECT = "cross_subject"
    INVALID_RELATION_PAIR = "invalid_relation_pair"
    RELATION_CYCLE = "relation_cycle"
    QUOTE_MISMATCH = "quote_mismatch"
    INCOMPLETE_CANNOT_BE_COMPLETE = "incomplete_cannot_be_complete"


class ContractViolation(ValueError):
    """One safe, path-addressed validation failure.

    ``detail`` is server-side and never includes a value from the request.  It
    is useful for tests and logs; :meth:`public` is the only client projection.
    """

    def __init__(self, code: str, path: str, detail: str) -> None:
        self.code = str(code)
        self.path = path
        self.detail = detail
        super().__init__(f"{self.code} at {path}: {detail}")

    def public(self) -> dict[str, Any]:
        return {
            "detail": "学习内容契约校验失败。",
            "error": {
                "code": f"learning_{self.code}",
                "message": "学习内容契约校验失败。",
                "retryable": False,
            },
        }


def _fail(code: str, path: str, detail: str) -> None:
    raise ContractViolation(code, path, detail)


def _is_int(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER
        and (not isinstance(value, float) or value.is_integer())
    )


def _is_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _obj(value: Any, path: str, required: Iterable[str], optional: Iterable[str] = ()) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(ContractCode.INVALID_INPUT, path, "expected object")
    required_set = set(required)
    allowed = required_set | set(optional)
    missing = sorted(required_set - set(value))
    unknown = sorted(set(value) - allowed)
    if missing:
        _fail(ContractCode.INVALID_INPUT, path, f"missing fields: {','.join(missing)}")
    if unknown:
        _fail(ContractCode.UNKNOWN_FIELD, path, f"unknown fields: {','.join(unknown)}")
    return value


def _list(value: Any, path: str, *, maximum: int = MAX_LIST, minimum: int = 0) -> list[Any]:
    if not isinstance(value, list):
        _fail(ContractCode.INVALID_INPUT, path, "expected array")
    if len(value) > maximum:
        _fail(ContractCode.INVALID_RANGE, path, f"array exceeds {maximum}")
    if len(value) < minimum:
        _fail(ContractCode.INVALID_RANGE, path, f"array requires at least {minimum}")
    return value


def _text(
    value: Any,
    path: str,
    *,
    maximum: int = 512,
    allow_empty: bool = False,
    allow_multiline: bool = False,
) -> str:
    if not isinstance(value, str):
        _fail(ContractCode.INVALID_INPUT, path, "expected text")
    if len(value) > maximum:
        _fail(ContractCode.INVALID_RANGE, path, f"text exceeds {maximum} characters")
    if not allow_empty and not value:
        _fail(ContractCode.INVALID_INPUT, path, "text is required")
    if not allow_multiline and ("\n" in value or "\r" in value):
        _fail(ContractCode.INVALID_INPUT, path, "line breaks are not allowed here")
    if CONTROL_RE.search(value):
        _fail(ContractCode.INVALID_INPUT, path, "control characters are not allowed")
    return value


def _literal_text(value: Any, path: str, *, maximum: int = MAX_TEXT) -> str:
    """Source-bearing text: preserve whitespace/indentation, reject NUL only."""
    if not isinstance(value, str):
        _fail(ContractCode.INVALID_INPUT, path, "expected text")
    if len(value) > maximum:
        _fail(ContractCode.INVALID_RANGE, path, f"text exceeds {maximum} characters")
    if "\x00" in value:
        _fail(ContractCode.INVALID_INPUT, path, "NUL is not allowed")
    return value


def _bool(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        _fail(ContractCode.INVALID_INPUT, path, "expected boolean")
    return value


def _int(
    value: Any,
    path: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if not _is_int(value):
        _fail(ContractCode.INVALID_INPUT, path, "expected integer")
    if minimum is not None and value < minimum:
        _fail(ContractCode.INVALID_RANGE, path, f"must be >= {minimum}")
    if maximum is not None and value > maximum:
        _fail(ContractCode.INVALID_RANGE, path, f"must be <= {maximum}")
    return int(value)


def _number(value: Any, path: str, *, minimum: float, maximum: float) -> float:
    if not _is_number(value):
        _fail(ContractCode.INVALID_INPUT, path, "expected finite number")
    if value < minimum or value > maximum:
        _fail(ContractCode.INVALID_RANGE, path, f"must be in [{minimum}, {maximum}]")
    return float(value)


def _enum(value: Any, path: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        _fail(ContractCode.INVALID_ENUM, path, "unsupported value")
    return value


def _hash(value: Any, path: str) -> str:
    if not isinstance(value, str) or HASH_RE.fullmatch(value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected lowercase sha256")
    return value


def _revision(value: Any, path: str) -> str:
    return _text(value, path, maximum=256)


def _timestamp(value: Any, path: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected UTC timestamp ending in Z")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        _fail(ContractCode.INVALID_INPUT, path, "invalid timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        _fail(ContractCode.INVALID_INPUT, path, "timestamp must be UTC")
    return value


def _uuid4(value: Any, path: str) -> str:
    if not isinstance(value, str) or UUID4_RE.fullmatch(value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected lowercase UUID4")
    return value


def _entity_id(value: Any, path: str) -> str:
    if not isinstance(value, str) or ENTITY_ID_RE.fullmatch(value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected prefixed entity id")
    return value


def _material_id(value: Any, path: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"mat_[A-Za-z0-9_-]{1,100}", value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected material id")
    return value


def _asset_ref(value: Any, path: str) -> str:
    if not isinstance(value, str) or ASSET_REF_RE.fullmatch(value) is None:
        _fail(ContractCode.INVALID_INPUT, path, "expected authorized asset reference")
    return value


def _unique(values: Sequence[str], path: str) -> None:
    if len(set(values)) != len(values):
        _fail(ContractCode.INVALID_INPUT, path, "duplicate entries are not allowed")


# ---------------------------------------------------------------------------
# C01 identity
# ---------------------------------------------------------------------------
def validate_identity(
    value: Mapping[str, Any],
    *,
    trusted_owner_scope: str,
    route_subject_id: str,
) -> dict[str, str]:
    """Validate an internal identity against trusted server context.

    No request-body user/tenant field is accepted.  The caller must pass the
    authenticated scope and the subject resolved by the route; disagreement is
    an identity failure rather than a silent repair.
    """
    obj = _obj(value, "identity", ("owner_scope", "subject_id", "entity_id"))
    owner = _text(obj["owner_scope"], "identity.owner_scope", maximum=256)
    trusted = _text(trusted_owner_scope, "trusted_owner_scope", maximum=256)
    subject = _text(obj["subject_id"], "identity.subject_id", maximum=64)
    route = _text(route_subject_id, "route_subject_id", maximum=64)
    if SUBJECT_ID_RE.fullmatch(subject) is None or SUBJECT_ID_RE.fullmatch(route) is None:
        _fail(ContractCode.INVALID_INPUT, "identity.subject_id", "invalid subject id")
    if owner != trusted:
        _fail(ContractCode.IDENTITY_MISMATCH, "identity.owner_scope", "owner scope mismatch")
    if subject != route:
        _fail(ContractCode.CROSS_SUBJECT, "identity.subject_id", "subject does not match route")
    entity = _entity_id(obj["entity_id"], "identity.entity_id")
    return {"owner_scope": owner, "subject_id": subject, "entity_id": entity}


# ---------------------------------------------------------------------------
# C02 source references, locators and content
# ---------------------------------------------------------------------------
def validate_locator(value: Mapping[str, Any], path: str = "locator") -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(ContractCode.INVALID_INPUT, path, "expected locator object")
    kind = value.get("kind")
    if kind == "page":
        obj = _obj(value, path, ("kind", "page"))
        return {"kind": "page", "page": _int(obj["page"], f"{path}.page", minimum=1)}
    if kind == "slide":
        obj = _obj(value, path, ("kind", "slide"))
        return {"kind": "slide", "slide": _int(obj["slide"], f"{path}.slide", minimum=1)}
    if kind == "image_region":
        obj = _obj(value, path, ("kind", "image_id", "x", "y", "width", "height"))
        image_id = _text(obj["image_id"], f"{path}.image_id", maximum=256)
        x = _number(obj["x"], f"{path}.x", minimum=0.0, maximum=1.0)
        y = _number(obj["y"], f"{path}.y", minimum=0.0, maximum=1.0)
        width = _number(obj["width"], f"{path}.width", minimum=0.0, maximum=1.0)
        height = _number(obj["height"], f"{path}.height", minimum=0.0, maximum=1.0)
        if width <= 0 or height <= 0 or x + width > 1.0000001 or y + height > 1.0000001:
            _fail(ContractCode.INVALID_RANGE, path, "image rectangle is outside normalized bounds")
        return {
            "kind": "image_region",
            "image_id": image_id,
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }
    if kind == "time_range":
        obj = _obj(value, path, ("kind", "start_ms", "end_ms"))
        start = _int(obj["start_ms"], f"{path}.start_ms", minimum=0)
        end = _int(obj["end_ms"], f"{path}.end_ms", minimum=0)
        if end <= start:
            _fail(ContractCode.INVALID_RANGE, path, "time range must be increasing")
        return {"kind": "time_range", "start_ms": start, "end_ms": end}
    if kind == "text_range":
        obj = _obj(value, path, ("kind", "start", "end"))
        start = _int(obj["start"], f"{path}.start", minimum=0)
        end = _int(obj["end"], f"{path}.end", minimum=0)
        if end <= start:
            _fail(ContractCode.INVALID_RANGE, path, "text range must be increasing")
        return {"kind": "text_range", "start": start, "end": end}
    if kind == "unlocated":
        obj = _obj(value, path, ("kind",))
        return {"kind": "unlocated"}
    _fail(ContractCode.INVALID_ENUM, f"{path}.kind", "unsupported locator kind")
    raise AssertionError("unreachable")


def validate_source_ref(
    value: Mapping[str, Any],
    *,
    content_text: str | None = None,
) -> dict[str, Any]:
    """Validate a source citation and, when supplied, its exact quote.

    Passing ``content_text`` is how tests and future ingest code prove that the
    quote is an exact substring of the *current* block.  A pure image/chart
    citation may have ``quote=null`` only when it also carries an asset hash and
    a real (non-``unlocated``) source position.
    """
    obj = _obj(
        value,
        "source_ref",
        (
            "material_id",
            "material_revision",
            "source_sha256",
            "text_revision",
            "block_id",
            "locator",
            "quote",
            "content_hash",
        ),
        ("asset_hash",),
    )
    material_id = _material_id(obj["material_id"], "source_ref.material_id")
    material_revision = _revision(obj["material_revision"], "source_ref.material_revision")
    source_hash = _hash(obj["source_sha256"], "source_ref.source_sha256")
    text_revision = _revision(obj["text_revision"], "source_ref.text_revision")
    block_id = _text(obj["block_id"], "source_ref.block_id", maximum=256)
    locator = validate_locator(obj["locator"], "source_ref.locator")
    if content_text is not None and locator["kind"] == "text_range" and locator["end"] > len(content_text):
        _fail(ContractCode.INVALID_RANGE, "source_ref.locator", "text range exceeds current block")
    content_hash = _hash(obj["content_hash"], "source_ref.content_hash")
    quote = obj["quote"]
    asset_hash: str | None = None
    if "asset_hash" in obj and obj["asset_hash"] is not None:
        asset_hash = _hash(obj["asset_hash"], "source_ref.asset_hash")
    if quote is not None:
        if not isinstance(quote, str) or not quote:
            _fail(ContractCode.INVALID_INPUT, "source_ref.quote", "quote must be non-empty text or null")
        if "\x00" in quote:
            _fail(ContractCode.INVALID_INPUT, "source_ref.quote", "NUL is not allowed")
        if len(quote) > MAX_TEXT:
            _fail(ContractCode.INVALID_RANGE, "source_ref.quote", "quote is too long")
        if content_text is not None and quote not in content_text:
            _fail(ContractCode.QUOTE_MISMATCH, "source_ref.quote", "quote is not an exact substring")
    else:
        if asset_hash is None:
            _fail(ContractCode.INVALID_INPUT, "source_ref.asset_hash", "asset hash is required without a quote")
        if locator["kind"] == "unlocated":
            _fail(ContractCode.INVALID_INPUT, "source_ref.locator", "asset evidence needs a real position")
    result: dict[str, Any] = {
        "material_id": material_id,
        "material_revision": material_revision,
        "source_sha256": source_hash,
        "text_revision": text_revision,
        "block_id": block_id,
        "locator": locator,
        "quote": quote,
        "content_hash": content_hash,
    }
    if asset_hash is not None:
        result["asset_hash"] = asset_hash
    return result


def validate_content_part(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "content_part",
        ("id", "kind", "text", "source_refs", "completeness"),
        ("asset_ref",),
    )
    part_id = _text(obj["id"], "content_part.id", maximum=128)
    kind = _enum(obj["kind"], "content_part.kind", CONTENT_KINDS)
    text = _literal_text(obj["text"], "content_part.text")
    completeness = _enum(obj["completeness"], "content_part.completeness", COMPLETENESS)
    refs = _list(obj["source_refs"], "content_part.source_refs", maximum=64, minimum=1)
    source_refs = [validate_source_ref(item) for item in refs]
    asset_ref: str | None = None
    if "asset_ref" in obj and obj["asset_ref"] is not None:
        asset_ref = _asset_ref(obj["asset_ref"], "content_part.asset_ref")
    if kind == "image" and asset_ref is None:
        _fail(ContractCode.INVALID_INPUT, "content_part.asset_ref", "image content needs an authorized asset")
    if asset_ref is None and any(ref["quote"] is None for ref in source_refs):
        _fail(ContractCode.INVALID_INPUT, "content_part.asset_ref", "asset evidence needs an authorized asset")
    if kind == "unknown" and completeness == "complete":
        _fail(ContractCode.INCOMPLETE_CANNOT_BE_COMPLETE, "content_part.completeness", "unknown kind cannot be complete")
    result: dict[str, Any] = {
        "id": part_id,
        "kind": kind,
        "text": text,
        "source_refs": source_refs,
        "completeness": completeness,
    }
    if asset_ref is not None:
        result["asset_ref"] = asset_ref
    return result


# ---------------------------------------------------------------------------
# C03 quality
# ---------------------------------------------------------------------------
def validate_unit_quality(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "unit_quality",
        ("unit_id", "locator", "processing", "risk", "review_state", "validity", "rule_version", "issues", "coverage"),
    )
    unit_id = _text(obj["unit_id"], "unit_quality.unit_id", maximum=256)
    locator = validate_locator(obj["locator"], "unit_quality.locator")
    processing = _enum(obj["processing"], "unit_quality.processing", PROCESSING)
    risk = _enum(obj["risk"], "unit_quality.risk", RISK)
    review = _enum(obj["review_state"], "unit_quality.review_state", QUALITY_REVIEW)
    validity = _enum(obj["validity"], "unit_quality.validity", VALIDITY)
    rule_version = _text(obj["rule_version"], "unit_quality.rule_version", maximum=128)
    raw_issues = _list(obj["issues"], "unit_quality.issues", maximum=200)
    issues: list[dict[str, Any]] = []
    for index, item in enumerate(raw_issues):
        issue = _obj(item, f"unit_quality.issues[{index}]", ("code", "severity", "locator"))
        issues.append(
            {
                "code": _text(issue["code"], f"unit_quality.issues[{index}].code", maximum=128),
                "severity": _enum(issue["severity"], f"unit_quality.issues[{index}].severity", ("info", "warning", "error")),
                "locator": validate_locator(issue["locator"], f"unit_quality.issues[{index}].locator"),
            }
        )
    coverage = _obj(obj["coverage"], "unit_quality.coverage", ("numerator", "denominator"))
    numerator = coverage["numerator"]
    denominator = coverage["denominator"]
    if numerator is None:
        if denominator is not None:
            _fail(ContractCode.INVALID_RANGE, "unit_quality.coverage", "known denominator needs a numerator")
    else:
        numerator = _int(numerator, "unit_quality.coverage.numerator", minimum=0)
        if denominator is None:
            _fail(ContractCode.INVALID_RANGE, "unit_quality.coverage", "known numerator needs a denominator")
        denominator = _int(denominator, "unit_quality.coverage.denominator", minimum=1)
        if numerator > denominator:
            _fail(ContractCode.INVALID_RANGE, "unit_quality.coverage", "numerator exceeds denominator")
    return {
        "unit_id": unit_id,
        "locator": locator,
        "processing": processing,
        "risk": risk,
        "review_state": review,
        "validity": validity,
        "rule_version": rule_version,
        "issues": issues,
        "coverage": {"numerator": numerator, "denominator": denominator},
    }


def is_fact_eligible(quality: Mapping[str, Any]) -> bool:
    """C03 default fact gate; kept pure and shared by future consumers."""
    return bool(
        quality.get("validity") == "current"
        and quality.get("processing") == "processed"
        and quality.get("review_state") != "rejected"
        and not any(
            issue.get("code") in {"empty_confirmed", "blank_page", "unprocessed_visual", "empty_visual_page"}
            for issue in quality.get("issues") or ()
            if isinstance(issue, Mapping)
        )
        and (
            quality.get("risk") == "pass"
            or (quality.get("risk") == "warning" and quality.get("review_state") == "accepted")
        )
    )


# ---------------------------------------------------------------------------
# C09 course structure and learning role
# ---------------------------------------------------------------------------
def validate_course_node(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(value, "course_node", ("id", "parent_id", "title", "order", "node_kind", "revision"))
    node_id = _entity_id(obj["id"], "course_node.id")
    parent = obj["parent_id"]
    if parent is not None:
        parent = _entity_id(parent, "course_node.parent_id")
        if parent == node_id:
            _fail(ContractCode.INVALID_RANGE, "course_node.parent_id", "node cannot parent itself")
    return {
        "id": node_id,
        "parent_id": parent,
        "title": _text(obj["title"], "course_node.title", maximum=512),
        "order": _int(obj["order"], "course_node.order", minimum=0),
        "node_kind": _enum(obj["node_kind"], "course_node.node_kind", NODE_KINDS),
        "revision": _revision(obj["revision"], "course_node.revision"),
    }


def validate_course_tree(nodes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    rows = _list(list(nodes), "course_tree", maximum=2_000)
    validated = [validate_course_node(item) for item in rows]
    ids = [row["id"] for row in validated]
    _unique(ids, "course_tree")
    by_id = {row["id"]: row for row in validated}
    for row in validated:
        parent = row["parent_id"]
        if parent is not None and parent not in by_id:
            _fail(ContractCode.INVALID_INPUT, f"course_tree.{row['id']}", "parent is missing")
    for row in validated:
        seen: set[str] = set()
        current: str | None = row["id"]
        depth = 0
        while current is not None:
            if current in seen:
                _fail(ContractCode.RELATION_CYCLE, "course_tree", "course structure contains a cycle")
            seen.add(current)
            depth += 1
            if depth > 8:
                _fail(ContractCode.INVALID_RANGE, "course_tree", "maximum depth is 8")
            current = by_id[current]["parent_id"]
    return validated


def validate_material_binding(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "material_binding",
        ("id", "material_id", "course_node_id", "source_scope", "source_revision", "validity"),
    )
    scope = obj["source_scope"]
    if not isinstance(scope, dict):
        _fail(ContractCode.INVALID_INPUT, "material_binding.source_scope", "expected object")
    scope_kind = scope.get("kind")
    if scope_kind == "whole":
        _obj(scope, "material_binding.source_scope", ("kind",))
        normalized_scope: dict[str, Any] = {"kind": "whole"}
    elif scope_kind == "range":
        scoped = _obj(scope, "material_binding.source_scope", ("kind", "locator"))
        normalized_scope = {
            "kind": "range",
            "locator": validate_locator(scoped["locator"], "material_binding.source_scope.locator"),
        }
    else:
        _fail(ContractCode.INVALID_ENUM, "material_binding.source_scope.kind", "expected whole or range")
        raise AssertionError("unreachable")
    return {
        "id": _entity_id(obj["id"], "material_binding.id"),
        "material_id": _material_id(obj["material_id"], "material_binding.material_id"),
        "course_node_id": _entity_id(obj["course_node_id"], "material_binding.course_node_id"),
        "source_scope": normalized_scope,
        "source_revision": _revision(obj["source_revision"], "material_binding.source_revision"),
        "validity": _enum(obj["validity"], "material_binding.validity", VALIDITY),
    }


def validate_material_learning_meta(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "material_learning_meta",
        ("material_id", "role", "role_source", "note", "bindings", "revision"),
    )
    role = _enum(obj["role"], "material_learning_meta.role", MATERIAL_ROLES)
    role_source = _enum(obj["role_source"], "material_learning_meta.role_source", ROLE_SOURCES)
    if role_source == "default" and role != "unspecified":
        _fail(ContractCode.INVALID_INPUT, "material_learning_meta.role", "default role is unspecified")
    bindings = [validate_material_binding(item) for item in _list(obj["bindings"], "material_learning_meta.bindings", maximum=100)]
    return {
        "material_id": _material_id(obj["material_id"], "material_learning_meta.material_id"),
        "role": role,
        "role_source": role_source,
        "note": _text(obj["note"], "material_learning_meta.note", maximum=4_000, allow_empty=True, allow_multiline=True),
        "bindings": bindings,
        "revision": _revision(obj["revision"], "material_learning_meta.revision"),
    }


# ---------------------------------------------------------------------------
# C10 concepts
# ---------------------------------------------------------------------------
def _validate_alias(value: Mapping[str, Any], path: str) -> dict[str, Any]:
    obj = _obj(value, path, ("language", "literal", "origin", "evidence", "review_state"))
    language = _text(obj["language"], f"{path}.language", maximum=35)
    if LANGUAGE_RE.fullmatch(language) is None:
        _fail(ContractCode.INVALID_INPUT, f"{path}.language", "expected BCP-47-like language tag")
    refs = [validate_source_ref(item) for item in _list(obj["evidence"], f"{path}.evidence", maximum=64)]
    return {
        "language": language,
        "literal": _text(obj["literal"], f"{path}.literal", maximum=512),
        "origin": _enum(obj["origin"], f"{path}.origin", ORIGINS),
        "evidence": refs,
        "review_state": _enum(obj["review_state"], f"{path}.review_state", RELATION_REVIEW),
    }


def validate_concept(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "concept",
        ("id", "display_name", "kind", "aliases", "course_node_ids", "descriptions", "evidence", "revision", "redirects"),
    )
    concept_id = _entity_id(obj["id"], "concept.id")
    aliases = [_validate_alias(item, f"concept.aliases[{index}]") for index, item in enumerate(_list(obj["aliases"], "concept.aliases", maximum=100))]
    node_ids = [_entity_id(item, "concept.course_node_ids") for item in _list(obj["course_node_ids"], "concept.course_node_ids", maximum=100)]
    _unique(node_ids, "concept.course_node_ids")
    descriptions = [validate_content_part(item) for item in _list(obj["descriptions"], "concept.descriptions", maximum=50)]
    evidence = [validate_source_ref(item) for item in _list(obj["evidence"], "concept.evidence", maximum=200)]
    redirects = [_entity_id(item, "concept.redirects") for item in _list(obj["redirects"], "concept.redirects", maximum=8)]
    _unique(redirects, "concept.redirects")
    if concept_id in redirects:
        _fail(ContractCode.INVALID_RANGE, "concept.redirects", "self redirect is not allowed")
    return {
        "id": concept_id,
        "display_name": _text(obj["display_name"], "concept.display_name", maximum=512),
        "kind": _enum(obj["kind"], "concept.kind", CONCEPT_KINDS),
        "aliases": aliases,
        "course_node_ids": node_ids,
        "descriptions": descriptions,
        "evidence": evidence,
        "revision": _revision(obj["revision"], "concept.revision"),
        "redirects": redirects,
    }


# ---------------------------------------------------------------------------
# C12 questions
# ---------------------------------------------------------------------------
def _subquestion(value: Mapping[str, Any], path: str) -> dict[str, Any]:
    obj = _obj(value, path, ("id", "label", "statement_parts"))
    parts = [validate_content_part(item) for item in _list(obj["statement_parts"], f"{path}.statement_parts", maximum=100, minimum=1)]
    return {
        "id": _text(obj["id"], f"{path}.id", maximum=128),
        "label": _text(obj["label"], f"{path}.label", maximum=128),
        "statement_parts": parts,
    }


def validate_question(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "question",
        (
            "id",
            "material_id",
            "source_number",
            "course_node_ids",
            "statement_parts",
            "conditions",
            "subquestions",
            "source_answer",
            "source_analysis",
            "source_refs",
            "extraction_status",
            "missing_parts",
            "revision",
        ),
    )
    question_id = _entity_id(obj["id"], "question.id")
    source_number = obj["source_number"]
    if source_number is not None:
        source_number = _text(source_number, "question.source_number", maximum=128)
    node_ids = [_entity_id(item, "question.course_node_ids") for item in _list(obj["course_node_ids"], "question.course_node_ids", maximum=100)]
    _unique(node_ids, "question.course_node_ids")
    statement = [validate_content_part(item) for item in _list(obj["statement_parts"], "question.statement_parts", maximum=200, minimum=1)]
    conditions = [validate_content_part(item) for item in _list(obj["conditions"], "question.conditions", maximum=100)]
    subquestions = [_subquestion(item, f"question.subquestions[{index}]") for index, item in enumerate(_list(obj["subquestions"], "question.subquestions", maximum=50))]
    answer = obj["source_answer"]
    analysis = obj["source_analysis"]
    if answer is not None:
        answer = [validate_content_part(item) for item in _list(answer, "question.source_answer", maximum=100, minimum=1)]
    if analysis is not None:
        analysis = [validate_content_part(item) for item in _list(analysis, "question.source_analysis", maximum=100, minimum=1)]
    refs = [validate_source_ref(item) for item in _list(obj["source_refs"], "question.source_refs", maximum=200, minimum=1)]
    status = _enum(obj["extraction_status"], "question.extraction_status", ("complete", "incomplete", "unknown"))
    missing = [_text(item, "question.missing_parts", maximum=256) for item in _list(obj["missing_parts"], "question.missing_parts", maximum=50)]
    if status == "complete" and missing:
        _fail(ContractCode.INCOMPLETE_CANNOT_BE_COMPLETE, "question.missing_parts", "complete question has missing parts")
    if status != "complete" and not missing:
        _fail(ContractCode.INCOMPLETE_CANNOT_BE_COMPLETE, "question.missing_parts", "incomplete/unknown question needs a reason")
    required_parts = statement + conditions + [part for child in subquestions for part in child["statement_parts"]]
    if status == "complete" and any(part["completeness"] != "complete" for part in required_parts):
        _fail(ContractCode.INCOMPLETE_CANNOT_BE_COMPLETE, "question.extraction_status", "complete question contains incomplete required content")
    return {
        "id": question_id,
        "material_id": _material_id(obj["material_id"], "question.material_id"),
        "source_number": source_number,
        "course_node_ids": node_ids,
        "statement_parts": statement,
        "conditions": conditions,
        "subquestions": subquestions,
        "source_answer": answer,
        "source_analysis": analysis,
        "source_refs": refs,
        "extraction_status": status,
        "missing_parts": missing,
        "revision": _revision(obj["revision"], "question.revision"),
    }


# ---------------------------------------------------------------------------
# C11 relations
# ---------------------------------------------------------------------------
def _entity_ref(value: Mapping[str, Any], path: str) -> dict[str, str]:
    obj = _obj(value, path, ("kind", "id"))
    return {
        "kind": _enum(obj["kind"], f"{path}.kind", ENTITY_KINDS),
        "id": _entity_id(obj["id"], f"{path}.id"),
    }


def _pair_allowed(predicate: str, first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    if predicate == "explains":
        return first["kind"] == "material" and second["kind"] == "concept"
    if predicate == "exercises":
        return first["kind"] == "question" and second["kind"] == "concept"
    if predicate in ("similar_to", "same_question"):
        return first["kind"] == "question" and second["kind"] == "question"
    if predicate == "exam_signal":
        return first["kind"] == "exam_signal" and second["kind"] in ("concept", "question")
    if predicate == "wrong_attempt_of":
        return first["kind"] == "wrong_entry" and second["kind"] == "question"
    if predicate in ("requires", "applies_under"):
        return first["kind"] == "concept" and second["kind"] == "concept"
    return False


def validate_relation(
    value: Mapping[str, Any],
    *,
    entity_subjects: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    obj = _obj(
        value,
        "relation",
        ("id", "predicate", "from", "to", "source_refs", "origin", "review_state", "validity", "revision"),
        ("exam_signal",),
    )
    predicate = _enum(obj["predicate"], "relation.predicate", PREDICATES)
    first = _entity_ref(obj["from"], "relation.from")
    second = _entity_ref(obj["to"], "relation.to")
    if first == second:
        _fail(ContractCode.INVALID_RELATION_PAIR, "relation", "self relation is not allowed")
    if not _pair_allowed(predicate, first, second):
        _fail(ContractCode.INVALID_RELATION_PAIR, "relation", "predicate endpoints do not match")
    refs = [validate_source_ref(item) for item in _list(obj["source_refs"], "relation.source_refs", maximum=200, minimum=1)]
    if entity_subjects is not None:
        left = entity_subjects.get(f"{first['kind']}:{first['id']}")
        right = entity_subjects.get(f"{second['kind']}:{second['id']}")
        if left is not None and right is not None and left != right:
            _fail(ContractCode.CROSS_SUBJECT, "relation", "relation endpoints belong to different subjects")
    exam = obj.get("exam_signal")
    normalized_exam = None
    if exam is not None:
        exam_obj = _obj(exam, "relation.exam_signal", ("claim", "quote", "term", "exam_year"))
        claim = _text(exam_obj["claim"], "relation.exam_signal.claim", maximum=1_000)
        quote = _literal_text(exam_obj["quote"], "relation.exam_signal.quote", maximum=MAX_TEXT)
        term = exam_obj["term"]
        if term is not None:
            term = _text(term, "relation.exam_signal.term", maximum=128)
        year = exam_obj["exam_year"]
        if year is not None:
            year = _int(year, "relation.exam_signal.exam_year", minimum=1900, maximum=2200)
        if quote not in [ref["quote"] for ref in refs if ref["quote"] is not None]:
            _fail(ContractCode.QUOTE_MISMATCH, "relation.exam_signal.quote", "signal quote is not a source quote")
        normalized_exam = {"claim": claim, "quote": quote, "term": term, "exam_year": year}
    if predicate == "exam_signal" and normalized_exam is None:
        _fail(ContractCode.INVALID_INPUT, "relation.exam_signal", "exam signal requires its source sentence")
    if predicate != "exam_signal" and normalized_exam is not None:
        _fail(ContractCode.INVALID_INPUT, "relation.exam_signal", "only exam signals carry exam metadata")
    result: dict[str, Any] = {
        "id": _entity_id(obj["id"], "relation.id"),
        "predicate": predicate,
        "from": first,
        "to": second,
        "source_refs": refs,
        "origin": _enum(obj["origin"], "relation.origin", RELATION_ORIGINS),
        "review_state": _enum(obj["review_state"], "relation.review_state", RELATION_REVIEW),
        "validity": _enum(obj["validity"], "relation.validity", VALIDITY),
        "revision": _revision(obj["revision"], "relation.revision"),
    }
    if normalized_exam is not None:
        result["exam_signal"] = normalized_exam
    return result


def validate_relation_graph(relations: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate confirmed ``requires``/``applies_under`` edges are acyclic.

    Proposed/rejected or stale edges cannot become fact and therefore do not
    impose a cycle constraint.  Self and cross-predicate invalid pairs are
    rejected for every row.
    """
    rows = [validate_relation(item) for item in _list(list(relations), "relations", maximum=2_000)]
    graph: dict[str, list[str]] = {}
    for row in rows:
        if row["review_state"] != "confirmed" or row["validity"] != "current":
            continue
        if row["predicate"] not in ("requires", "applies_under"):
            continue
        graph.setdefault(row["from"]["id"], []).append(row["to"]["id"])
    visiting: set[str] = set()
    done: set[str] = set()

    for start in graph:
        stack = [(start, False)]
        while stack:
            node, exiting = stack.pop()
            if exiting:
                visiting.remove(node)
                done.add(node)
                continue
            if node in done:
                continue
            if node in visiting:
                _fail(ContractCode.RELATION_CYCLE, "relations", "confirmed concept graph contains a cycle")
            visiting.add(node)
            stack.append((node, True))
            stack.extend((target, False) for target in graph.get(node, []))
    return rows


# ---------------------------------------------------------------------------
# C05 generation / C07 budget / C08 pipeline
# ---------------------------------------------------------------------------
def validate_generation(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "generation",
        (
            "generation_id",
            "subject_revision",
            "effective_text_manifest",
            "index_signature",
            "eligible_units",
            "omitted_units",
            "artifact_refs",
            "created_at",
        ),
    )
    manifest = obj["effective_text_manifest"]
    if not isinstance(manifest, dict) or not manifest:
        _fail(ContractCode.INVALID_INPUT, "generation.effective_text_manifest", "expected non-empty object")
    normalized_manifest: dict[str, str] = {}
    for key, revision in manifest.items():
        material_id = _material_id(key, "generation.effective_text_manifest")
        normalized_manifest[material_id] = _revision(revision, f"generation.effective_text_manifest.{material_id}")
    eligible = [_text(item, "generation.eligible_units", maximum=256) for item in _list(obj["eligible_units"], "generation.eligible_units", maximum=20_000)]
    omitted = [_text(item, "generation.omitted_units", maximum=256) for item in _list(obj["omitted_units"], "generation.omitted_units", maximum=20_000)]
    _unique(eligible, "generation.eligible_units")
    _unique(omitted, "generation.omitted_units")
    if set(eligible) & set(omitted):
        _fail(ContractCode.INVALID_INPUT, "generation", "a unit cannot be eligible and omitted")
    artifacts: list[dict[str, Any]] = []
    for index, item in enumerate(_list(obj["artifact_refs"], "generation.artifact_refs", maximum=500)):
        artifact = _obj(item, f"generation.artifact_refs[{index}]", ("name", "sha256"), ("size_bytes",))
        normalized: dict[str, Any] = {
            "name": _text(artifact["name"], f"generation.artifact_refs[{index}].name", maximum=256),
            "sha256": _hash(artifact["sha256"], f"generation.artifact_refs[{index}].sha256"),
        }
        if "size_bytes" in artifact and artifact["size_bytes"] is not None:
            normalized["size_bytes"] = _int(artifact["size_bytes"], f"generation.artifact_refs[{index}].size_bytes", minimum=0)
        artifacts.append(normalized)
    return {
        "generation_id": _entity_id(obj["generation_id"], "generation.generation_id"),
        "subject_revision": _revision(obj["subject_revision"], "generation.subject_revision"),
        "effective_text_manifest": normalized_manifest,
        "index_signature": _text(obj["index_signature"], "generation.index_signature", maximum=512),
        "eligible_units": eligible,
        "omitted_units": omitted,
        "artifact_refs": artifacts,
        "created_at": _timestamp(obj["created_at"], "generation.created_at"),
    }


def validate_budget(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one V2 budget, while preserving the legacy V1 wire shape.

    A payload without ``version`` is the historical finite budget. V2 makes the
    three cumulative limits nullable for ``mode=unlimited``. Booleans, NaN,
    infinities and integers outside the JS-safe range are rejected by the shared
    integer/timestamp helpers.
    """
    if not isinstance(value, Mapping):
        _fail(ContractCode.INVALID_INPUT, "budget", "expected object")
    if "version" not in value or value.get("version") == 1:
        legacy = dict(value)
        legacy.pop("version", None)
        obj = _obj(
            legacy,
            "budget",
            ("max_wire_calls", "max_input_tokens", "max_output_tokens", "max_single_output", "max_concurrency", "deadline_at"),
        )
        deadline = obj["deadline_at"]
        if deadline is not None:
            deadline = _timestamp(deadline, "budget.deadline_at")
        return {
            "max_wire_calls": _int(obj["max_wire_calls"], "budget.max_wire_calls", minimum=0),
            "max_input_tokens": _int(obj["max_input_tokens"], "budget.max_input_tokens", minimum=0),
            "max_output_tokens": _int(obj["max_output_tokens"], "budget.max_output_tokens", minimum=0),
            "max_single_output": _int(obj["max_single_output"], "budget.max_single_output", minimum=0),
            "max_concurrency": _int(obj["max_concurrency"], "budget.max_concurrency", minimum=1),
            "deadline_at": deadline,
        }
    version = _int(value.get("version"), "budget.version", minimum=1)
    if version != 2:
        _fail(ContractCode.INVALID_RANGE, "budget.version", "only budget version 2 is supported")
    obj = _obj(
        value,
        "budget",
        ("version", "mode", "max_wire_calls", "max_input_tokens", "max_output_tokens", "max_single_output", "max_concurrency", "deadline_at"),
    )
    mode = obj["mode"]
    if mode not in ("limited", "unlimited"):
        _fail(ContractCode.INVALID_INPUT, "budget.mode", "mode must be limited or unlimited")
    deadline = obj["deadline_at"]
    if deadline is not None:
        deadline = _timestamp(deadline, "budget.deadline_at")
    single = _int(obj["max_single_output"], "budget.max_single_output", minimum=1)
    concurrency = _int(obj["max_concurrency"], "budget.max_concurrency", minimum=1, maximum=4)
    if mode == "unlimited":
        for key in ("max_wire_calls", "max_input_tokens", "max_output_tokens"):
            if obj[key] is not None:
                _fail(ContractCode.INVALID_INPUT, f"budget.{key}", "unlimited budget requires null")
        return {
            "version": 2,
            "mode": "unlimited",
            "max_wire_calls": None,
            "max_input_tokens": None,
            "max_output_tokens": None,
            "max_single_output": single,
            "max_concurrency": concurrency,
            "deadline_at": deadline,
        }
    calls = _int(obj["max_wire_calls"], "budget.max_wire_calls", minimum=1)
    input_tokens = _int(obj["max_input_tokens"], "budget.max_input_tokens", minimum=1)
    output_tokens = _int(obj["max_output_tokens"], "budget.max_output_tokens", minimum=1)
    if single > output_tokens:
        _fail(ContractCode.INVALID_RANGE, "budget.max_single_output", "single output must not exceed max_output_tokens")
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": calls,
        "max_input_tokens": input_tokens,
        "max_output_tokens": output_tokens,
        "max_single_output": single,
        "max_concurrency": concurrency,
        "deadline_at": deadline,
    }




def validate_budget_default(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "budget_default",
        ("version", "mode", "max_wire_calls", "max_input_tokens", "max_output_tokens",
         "max_single_output", "max_concurrency", "deadline_seconds"),
    )
    if _int(obj["version"], "budget_default.version", minimum=1) != 2:
        _fail(ContractCode.INVALID_RANGE, "budget_default.version", "only version 2 is supported")
    mode = obj["mode"]
    if mode not in ("limited", "unlimited"):
        _fail(ContractCode.INVALID_INPUT, "budget_default.mode", "invalid mode")
    single = _int(obj["max_single_output"], "budget_default.max_single_output", minimum=1)
    concurrency = _int(obj["max_concurrency"], "budget_default.max_concurrency", minimum=1, maximum=4)
    if mode == "unlimited":
        for key in ("max_wire_calls", "max_input_tokens", "max_output_tokens"):
            if obj[key] is not None:
                _fail(ContractCode.INVALID_INPUT, f"budget_default.{key}", "unlimited default requires null")
        return {
            "version": 2, "mode": mode, "max_wire_calls": None, "max_input_tokens": None,
            "max_output_tokens": None, "max_single_output": single,
            "max_concurrency": concurrency, "deadline_seconds": (None if obj["deadline_seconds"] is None else
                _int(obj["deadline_seconds"], "budget_default.deadline_seconds", minimum=1)),
        }
    calls = _int(obj["max_wire_calls"], "budget_default.max_wire_calls", minimum=1)
    input_tokens = _int(obj["max_input_tokens"], "budget_default.max_input_tokens", minimum=1)
    output_tokens = _int(obj["max_output_tokens"], "budget_default.max_output_tokens", minimum=1)
    seconds = _int(obj["deadline_seconds"], "budget_default.deadline_seconds", minimum=1)
    if single > output_tokens:
        _fail(ContractCode.INVALID_RANGE, "budget_default.max_single_output", "single output exceeds reserve")
    return {
        "version": 2, "mode": mode, "max_wire_calls": calls, "max_input_tokens": input_tokens,
        "max_output_tokens": output_tokens, "max_single_output": single,
        "max_concurrency": concurrency, "deadline_seconds": seconds,
    }


def validate_budget_settings(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "budget_settings",
        ("schema_version", "revision", "learning_index", "retrieval_index"),
        ("updated_at", "revision_basis"),
    )
    if _int(obj["schema_version"], "budget_settings.schema_version", minimum=1) != 1:
        _fail(ContractCode.INVALID_RANGE, "budget_settings.schema_version", "unsupported schema version")
    updated = obj.get("updated_at")
    if updated is not None:
        updated = _timestamp(updated, "budget_settings.updated_at")
    basis = obj.get("revision_basis")
    return {
        "schema_version": 1,
        "revision": _revision(obj["revision"], "budget_settings.revision"),
        "learning_index": validate_budget_default(obj["learning_index"]),
        "retrieval_index": validate_budget_default(obj["retrieval_index"]),
        "updated_at": updated,
        **({"revision_basis": _text(basis, "budget_settings.revision_basis", maximum=128)} if basis is not None else {}),
    }


def validate_usage_record(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "usage_record",
        (
            "attempt_id",
            "provider_profile_id",
            "model_id",
            "status",
            "reserved_input_tokens",
            "reserved_output_tokens",
            "actual_input_tokens",
            "actual_output_tokens",
            "actual_reasoning_tokens",
            "usage_source",
            "units",
            "cache_reused",
            "diagnostic_code",
        ),
    )
    actual: dict[str, Any] = {}
    for field in ("actual_input_tokens", "actual_output_tokens", "actual_reasoning_tokens"):
        item = obj[field]
        actual[field] = None if item is None else _int(item, f"usage_record.{field}", minimum=0)
    source = _enum(obj["usage_source"], "usage_record.usage_source", USAGE_SOURCES)
    if source == "unavailable" and any(v is not None for v in actual.values()):
        _fail(ContractCode.INVALID_INPUT, "usage_record.usage_source", "unavailable source cannot claim actual usage")
    diagnostic = obj["diagnostic_code"]
    if diagnostic is not None:
        diagnostic = _text(diagnostic, "usage_record.diagnostic_code", maximum=128)
    return {
        "attempt_id": _entity_id(obj["attempt_id"], "usage_record.attempt_id"),
        "provider_profile_id": _text(obj["provider_profile_id"], "usage_record.provider_profile_id", maximum=128),
        "model_id": _text(obj["model_id"], "usage_record.model_id", maximum=256),
        "status": _enum(obj["status"], "usage_record.status", ("reserved", "sent", "succeeded", "failed", "cancelled", "unknown")),
        "reserved_input_tokens": _int(obj["reserved_input_tokens"], "usage_record.reserved_input_tokens", minimum=0),
        "reserved_output_tokens": _int(obj["reserved_output_tokens"], "usage_record.reserved_output_tokens", minimum=0),
        "actual_input_tokens": actual["actual_input_tokens"],
        "actual_output_tokens": actual["actual_output_tokens"],
        "actual_reasoning_tokens": actual["actual_reasoning_tokens"],
        "usage_source": source,
        "units": _int(obj["units"], "usage_record.units", minimum=0),
        "cache_reused": _bool(obj["cache_reused"], "usage_record.cache_reused"),
        "diagnostic_code": diagnostic,
    }


def _pipeline_step(value: Mapping[str, Any], path: str) -> dict[str, Any]:
    obj = _obj(value, path, ("stage", "status"), ("reason", "started_at", "finished_at"))
    started = obj.get("started_at")
    finished = obj.get("finished_at")
    if started is not None:
        started = _timestamp(started, f"{path}.started_at")
    if finished is not None:
        finished = _timestamp(finished, f"{path}.finished_at")
    reason = obj.get("reason")
    if reason is not None:
        reason = _text(reason, f"{path}.reason", maximum=512)
    status = _enum(obj["status"], f"{path}.status", PIPELINE_STEP_STATUS)
    if status in ("failed", "blocked_configuration", "budget_exhausted") and not reason:
        _fail(ContractCode.INVALID_INPUT, f"{path}.reason", "non-success step needs a safe reason")
    return {
        "stage": _enum(obj["stage"], f"{path}.stage", PIPELINE_STAGES),
        "status": status,
        "reason": reason,
        "started_at": started,
        "finished_at": finished,
    }


def validate_pipeline_run(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "pipeline_run",
        ("run_id", "material_ids", "stages", "snapshot", "policy", "budget", "status", "child_job_refs", "checkpoint"),
        ("revision",),
    )
    material_ids = [_material_id(item, "pipeline_run.material_ids") for item in _list(obj["material_ids"], "pipeline_run.material_ids", maximum=500, minimum=1)]
    _unique(material_ids, "pipeline_run.material_ids")
    stages = [_pipeline_step(item, f"pipeline_run.stages[{index}]") for index, item in enumerate(_list(obj["stages"], "pipeline_run.stages", maximum=len(PIPELINE_STAGES), minimum=1))]
    _unique([row["stage"] for row in stages], "pipeline_run.stages")
    snapshot = _obj(obj["snapshot"], "pipeline_run.snapshot", ("text_revisions", "generation_id"))
    revisions: dict[str, str] = {}
    raw_revisions = snapshot["text_revisions"]
    if not isinstance(raw_revisions, dict):
        _fail(ContractCode.INVALID_INPUT, "pipeline_run.snapshot.text_revisions", "expected object")
    for key, revision in raw_revisions.items():
        material_id = _material_id(key, "pipeline_run.snapshot.text_revisions")
        revisions[material_id] = _revision(revision, f"pipeline_run.snapshot.text_revisions.{material_id}")
    generation_id = snapshot["generation_id"]
    if generation_id is not None:
        generation_id = _entity_id(generation_id, "pipeline_run.snapshot.generation_id")
    policy = _obj(obj["policy"], "pipeline_run.policy", ("auto_publish", "auto_extract", "policy_revision"))
    jobs: list[dict[str, Any]] = []
    for index, item in enumerate(_list(obj["child_job_refs"], "pipeline_run.child_job_refs", maximum=100)):
        job = _obj(item, f"pipeline_run.child_job_refs[{index}]", ("stage", "job_id", "kind"))
        jobs.append(
            {
                "stage": _enum(job["stage"], f"pipeline_run.child_job_refs[{index}].stage", PIPELINE_STAGES),
                "job_id": _text(job["job_id"], f"pipeline_run.child_job_refs[{index}].job_id", maximum=256),
                "kind": _text(job["kind"], f"pipeline_run.child_job_refs[{index}].kind", maximum=128),
            }
        )
    checkpoint = _obj(obj["checkpoint"], "pipeline_run.checkpoint", ("completed_steps", "failed_steps", "last_step", "updated_at"))
    completed = [_text(item, "pipeline_run.checkpoint.completed_steps", maximum=128) for item in _list(checkpoint["completed_steps"], "pipeline_run.checkpoint.completed_steps", maximum=100)]
    failed = [_text(item, "pipeline_run.checkpoint.failed_steps", maximum=128) for item in _list(checkpoint["failed_steps"], "pipeline_run.checkpoint.failed_steps", maximum=100)]
    last_step = checkpoint["last_step"]
    if last_step is not None:
        last_step = _text(last_step, "pipeline_run.checkpoint.last_step", maximum=128)
    status = _enum(obj["status"], "pipeline_run.status", PIPELINE_STATUS)
    return {
        # Transient plans may precede persistence; stored runs expose the CAS
        # revision assigned by LearningRepository, just like other collections.
        **({"revision": _revision(obj["revision"], "pipeline_run.revision")} if "revision" in obj else {}),
        "run_id": _entity_id(obj["run_id"], "pipeline_run.run_id"),
        "material_ids": material_ids,
        "stages": stages,
        "snapshot": {"text_revisions": revisions, "generation_id": generation_id},
        "policy": {
            "auto_publish": _bool(policy["auto_publish"], "pipeline_run.policy.auto_publish"),
            "auto_extract": _bool(policy["auto_extract"], "pipeline_run.policy.auto_extract"),
            "policy_revision": _revision(policy["policy_revision"], "pipeline_run.policy.policy_revision"),
        },
        "budget": validate_budget(obj["budget"]),
        "status": status,
        "child_job_refs": jobs,
        "checkpoint": {
            "completed_steps": completed,
            "failed_steps": failed,
            "last_step": last_step,
            "updated_at": _timestamp(checkpoint["updated_at"], "pipeline_run.checkpoint.updated_at"),
        },
    }


# ---------------------------------------------------------------------------
# C13 query contracts
# ---------------------------------------------------------------------------
def validate_query_filters(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "subject_query.filters",
        (),
        ("course_node_ids", "material_ids", "kinds", "roles", "years", "terms"),
    )
    nodes = [_entity_id(item, "subject_query.filters.course_node_ids") for item in _list(obj.get("course_node_ids", []), "subject_query.filters.course_node_ids", maximum=100)]
    materials = [_material_id(item, "subject_query.filters.material_ids") for item in _list(obj.get("material_ids", []), "subject_query.filters.material_ids", maximum=100)]
    kinds = [_text(item, "subject_query.filters.kinds", maximum=64) for item in _list(obj.get("kinds", []), "subject_query.filters.kinds", maximum=20)]
    roles = [_enum(item, "subject_query.filters.roles", MATERIAL_ROLES) for item in _list(obj.get("roles", []), "subject_query.filters.roles", maximum=20)]
    raw_years = _list(obj.get("years", []), "subject_query.filters.years", maximum=50)
    years = [_int(item, "subject_query.filters.years", minimum=1900, maximum=2200) for item in raw_years]
    terms = [_text(item, "subject_query.filters.terms", maximum=64) for item in _list(obj.get("terms", []), "subject_query.filters.terms", maximum=50)]
    for values, name in ((nodes, "course_node_ids"), (materials, "material_ids"), (kinds, "kinds"), (roles, "roles"), (years, "years"), (terms, "terms")):
        _unique(values, f"subject_query.filters.{name}")
    return {"course_node_ids": nodes, "material_ids": materials, "kinds": kinds, "roles": roles, "years": years, "terms": terms}


def validate_subject_query(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(value, "subject_query", ("query", "filters"), ("mode", "limit", "cursor"))
    query = _text(obj["query"], "subject_query.query", maximum=2_000)
    filters = validate_query_filters(obj["filters"])
    mode = _enum(obj.get("mode", "factual"), "subject_query.mode", QUERY_MODES)
    limit = _int(obj.get("limit", DEFAULT_LIMIT), "subject_query.limit", minimum=1, maximum=MAX_LIMIT)
    cursor = obj.get("cursor")
    if cursor is not None:
        cursor = _text(cursor, "subject_query.cursor", maximum=MAX_CURSOR)
    return {"query": query, "filters": filters, "mode": mode, "limit": limit, "cursor": cursor}


def validate_query_result(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "query_result",
        ("generation_id", "intent", "results", "coverage", "degraded_reasons", "usage"),
    )
    generation_id = _entity_id(obj["generation_id"], "query_result.generation_id")
    intent = _enum(obj["intent"], "query_result.intent", QUERY_INTENTS)
    results: list[dict[str, Any]] = []
    raw_results = _list(obj["results"], "query_result.results", maximum=MAX_LIMIT)
    for index, item in enumerate(raw_results):
        path = f"query_result.results[{index}]"
        row = _obj(
            item,
            path,
            ("result_id", "entity_ref", "content_parts", "citations", "completeness", "source_revision", "quality", "matched_by"),
            ("relation_basis", "semantic_pending", "exam_pending", "exam_role",
             "exam_answer_eligible", "pending_precision"),
        )
        quality = _obj(row["quality"], f"{path}.quality", ("risk", "review_state", "validity"), ("coverage",))
        normalized_quality: dict[str, Any] = {
            "risk": _enum(quality["risk"], f"{path}.quality.risk", RISK),
            "review_state": _enum(quality["review_state"], f"{path}.quality.review_state", QUALITY_REVIEW),
            "validity": _enum(quality["validity"], f"{path}.quality.validity", VALIDITY),
        }
        if "coverage" in quality:
            coverage = quality["coverage"]
            if coverage is not None:
                cov = _obj(coverage, f"{path}.quality.coverage", ("numerator", "denominator"))
                num = cov["numerator"]
                den = cov["denominator"]
                if num is None or den is None:
                    if num is not None or den is not None:
                        _fail(ContractCode.INVALID_RANGE, f"{path}.quality.coverage", "coverage must be both known or both null")
                else:
                    num = _int(num, f"{path}.quality.coverage.numerator", minimum=0)
                    den = _int(den, f"{path}.quality.coverage.denominator", minimum=1)
                    if num > den:
                        _fail(ContractCode.INVALID_RANGE, f"{path}.quality.coverage", "numerator exceeds denominator")
                coverage = {"numerator": num, "denominator": den}
            normalized_quality["coverage"] = coverage
        matched = [_enum(entry, f"{path}.matched_by", MATCHED_BY) for entry in _list(row["matched_by"], f"{path}.matched_by", maximum=8)]
        _unique(matched, f"{path}.matched_by")
        basis = row.get("relation_basis")
        if basis is not None:
            basis = _enum(basis, f"{path}.relation_basis", PREDICATES)
        result = {
            "result_id": _text(row["result_id"], f"{path}.result_id", maximum=256),
            "entity_ref": _entity_ref(row["entity_ref"], f"{path}.entity_ref"),
            "content_parts": [validate_content_part(part) for part in _list(row["content_parts"], f"{path}.content_parts", maximum=100, minimum=1)],
            "citations": [validate_source_ref(ref) for ref in _list(row["citations"], f"{path}.citations", maximum=100, minimum=1)],
            "completeness": _enum(row["completeness"], f"{path}.completeness", COMPLETENESS),
            "source_revision": _revision(row["source_revision"], f"{path}.source_revision"),
            "quality": normalized_quality,
            "matched_by": matched,
        }
        if basis is not None:
            result["relation_basis"] = basis
        for key in ("semantic_pending", "exam_answer_eligible"):
            if key in row:
                result[key] = bool(row[key])
        if "exam_pending" in row:
            result["exam_pending"] = bool(row["exam_pending"])
        if row.get("exam_role") is not None:
            result["exam_role"] = _text(row["exam_role"], f"{path}.exam_role", maximum=32)
        if row.get("pending_precision") is not None:
            result["pending_precision"] = _enum(
                row["pending_precision"], f"{path}.pending_precision", ("page", "row")
            )
        results.append(result)
    coverage_value = obj["coverage"]
    coverage = None
    if coverage_value is not None:
        coverage_obj = _obj(coverage_value, "query_result.coverage", ("numerator", "denominator"))
        numerator = coverage_obj["numerator"]
        denominator = coverage_obj["denominator"]
        if (numerator is None) != (denominator is None):
            _fail(ContractCode.INVALID_RANGE, "query_result.coverage", "coverage must be both known or both null")
        if numerator is not None:
            numerator = _int(numerator, "query_result.coverage.numerator", minimum=0)
        if denominator is not None:
            denominator = _int(denominator, "query_result.coverage.denominator", minimum=1)
        if numerator is not None and denominator is not None and numerator > denominator:
            _fail(ContractCode.INVALID_RANGE, "query_result.coverage", "numerator exceeds denominator")
        coverage = {"numerator": numerator, "denominator": denominator}
    reasons = [_text(item, "query_result.degraded_reasons", maximum=256) for item in _list(obj["degraded_reasons"], "query_result.degraded_reasons", maximum=20)]
    usage = _obj(obj["usage"], "query_result.usage", ("wire_calls", "input_tokens", "output_tokens", "reused_units"))
    if usage["wire_calls"] is not None:
        _int(usage["wire_calls"], "query_result.usage.wire_calls", minimum=0)
    for field in ("input_tokens", "output_tokens"):
        if usage[field] is not None:
            _int(usage[field], f"query_result.usage.{field}", minimum=0)
    return {
        "generation_id": generation_id,
        "intent": intent,
        "results": results,
        "coverage": coverage,
        "degraded_reasons": reasons,
        "usage": {
            "wire_calls": usage["wire_calls"],
            "input_tokens": usage["input_tokens"],
            "output_tokens": usage["output_tokens"],
            "reused_units": _int(usage["reused_units"], "query_result.usage.reused_units", minimum=0),
        },
    }


def validate_rerank_diagnostics(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the optional, versioned per-query rerank diagnostics.

    The main ``usage.wire_calls`` remains unknown when raw + rerank calls
    cannot be reconciled; this object exposes only the observed rerank send
    count (0/1) and provider-reported or unavailable usage.
    """
    obj = _obj(
        value,
        "query_page.rerank",
        (
            "status",
            "calls",
            "input_tokens",
            "output_tokens",
            "usage_source",
            "protocol",
            "profile_id",
            "model_id",
            "elapsed_ms",
            "allow_subset",
        ),
    )
    status = _enum(obj["status"], "query_page.rerank.status", ("ok", "degraded"))
    calls = _int(obj["calls"], "query_page.rerank.calls", minimum=0)
    if calls > 1:
        _fail(ContractCode.INVALID_RANGE, "query_page.rerank.calls", "at most one send per query")
    tokens: dict[str, int | None] = {}
    for field in ("input_tokens", "output_tokens"):
        value_token = obj[field]
        tokens[field] = None if value_token is None else _int(value_token, f"query_page.rerank.{field}", minimum=0)
    usage_source = _enum(
        obj["usage_source"],
        "query_page.rerank.usage_source",
        ("provider_reported", "local_estimate", "unavailable"),
    )
    protocol = _enum(obj["protocol"], "query_page.rerank.protocol", ("jina_v1", "cohere_v2"))
    return {
        "status": status,
        "calls": calls,
        "input_tokens": tokens["input_tokens"],
        "output_tokens": tokens["output_tokens"],
        "usage_source": usage_source,
        "protocol": protocol,
        "profile_id": _text(obj["profile_id"], "query_page.rerank.profile_id", maximum=128),
        "model_id": _text(obj["model_id"], "query_page.rerank.model_id", maximum=128),
        "elapsed_ms": _int(obj["elapsed_ms"], "query_page.rerank.elapsed_ms", minimum=0),
        "allow_subset": _bool(obj["allow_subset"], "query_page.rerank.allow_subset"),
    }


def validate_query_page(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the versioned pagination envelope around one C13 result."""
    obj = _obj(
        value,
        "query_page",
        ("schema_version", "query_result", "total", "next_cursor"),
        ("rerank",),
    )
    version = _int(obj["schema_version"], "query_page.schema_version", minimum=1)
    if version != SCHEMA_VERSION:
        _fail(ContractCode.UNSUPPORTED_VERSION, "query_page.schema_version", "unsupported schema version")
    total = _int(obj["total"], "query_page.total", minimum=0)
    next_cursor = obj["next_cursor"]
    if next_cursor is not None:
        next_cursor = _text(next_cursor, "query_page.next_cursor", maximum=MAX_CURSOR)
    result: dict[str, Any] = {
        "schema_version": version,
        "query_result": validate_query_result(obj["query_result"]),
        "total": total,
        "next_cursor": next_cursor,
    }
    if obj.get("rerank") is not None:
        result["rerank"] = validate_rerank_diagnostics(obj["rerank"])
    return result


# ---------------------------------------------------------------------------
# C15 command/read envelopes
# ---------------------------------------------------------------------------
def validate_command_envelope(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a change envelope; subject id stays in the authenticated route.

    The body may not carry ``subject_id`` or an owner: accepting either would
    create a second, attacker-controlled identity path.  ``payload`` remains the
    concrete action payload validated by the route-specific schema.
    """
    obj = _obj(
        value,
        "command",
        ("schema_version", "request_id", "expected_revision", "action", "payload"),
    )
    version = _int(obj["schema_version"], "command.schema_version", minimum=1)
    if version != SCHEMA_VERSION:
        _fail(ContractCode.UNSUPPORTED_VERSION, "command.schema_version", "unsupported schema version")
    payload = obj["payload"]
    if not isinstance(payload, dict):
        _fail(ContractCode.INVALID_INPUT, "command.payload", "expected object")
    for forbidden in ("subject_id", "owner_scope", "tenant_id"):
        if forbidden in payload:
            _fail(ContractCode.IDENTITY_MISMATCH, f"command.payload.{forbidden}", "identity comes from the route")
    return {
        "schema_version": version,
        "request_id": _uuid4(obj["request_id"], "command.request_id"),
        "expected_revision": _revision(obj["expected_revision"], "command.expected_revision"),
        "action": _enum(obj["action"], "command.action", COMMAND_ACTIONS),
        "payload": payload,
    }


def validate_read_query_envelope(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(value, "read_query", ("schema_version", "query"), ("risk_mode",))
    version = _int(obj["schema_version"], "read_query.schema_version", minimum=1)
    if version != SCHEMA_VERSION:
        _fail(ContractCode.UNSUPPORTED_VERSION, "read_query.schema_version", "unsupported schema version")
    if isinstance(obj["query"], dict) and "subject_id" in obj["query"]:
        _fail(ContractCode.IDENTITY_MISMATCH, "read_query.query.subject_id", "subject comes from the route")
    risk_mode = obj.get("risk_mode", False)
    if not isinstance(risk_mode, bool):
        _fail(ContractCode.INVALID_INPUT, "read_query.risk_mode", "must be a boolean")
    return {
        "schema_version": version,
        "query": validate_subject_query(obj["query"]),
        "risk_mode": risk_mode,
    }



# ---------------------------------------------------------------------------
# C04 parse plan / C06 invalidation signature / C14 rerank / C16 migration
# ---------------------------------------------------------------------------
def validate_parse_plan(value: Mapping[str, Any]) -> dict[str, Any]:
    """A plan only; selecting an engine never starts a model or parse call."""
    obj = _obj(
        value,
        "parse_plan",
        (
            "source_signature",
            "content_probe",
            "selected_engine",
            "capability_snapshot",
            "fallback_policy",
            "estimated_units",
            "policy_revision",
        ),
    )
    signature = _obj(obj["source_signature"], "parse_plan.source_signature", ("sha256", "size_bytes", "mime_type", "suffix"))
    probe = _obj(
        obj["content_probe"],
        "parse_plan.content_probe",
        ("text_layer", "image_units", "sampled_units", "ocr_needed"),
    )
    image_units = probe["image_units"]
    if image_units is not None:
        image_units = _int(image_units, "parse_plan.content_probe.image_units", minimum=0)
    snapshot = _obj(
        obj["capability_snapshot"],
        "parse_plan.capability_snapshot",
        ("parser", "ocr", "vlm", "policy_revision"),
    )
    for field in ("ocr", "vlm"):
        if snapshot[field] is not None:
            _text(snapshot[field], f"parse_plan.capability_snapshot.{field}", maximum=128)
    estimated = obj["estimated_units"]
    if estimated is not None:
        estimated = _int(estimated, "parse_plan.estimated_units", minimum=0)
    return {
        "source_signature": {
            "sha256": _hash(signature["sha256"], "parse_plan.source_signature.sha256"),
            "size_bytes": _int(signature["size_bytes"], "parse_plan.source_signature.size_bytes", minimum=0),
            "mime_type": _text(signature["mime_type"], "parse_plan.source_signature.mime_type", maximum=256),
            "suffix": _text(signature["suffix"], "parse_plan.source_signature.suffix", maximum=32),
        },
        "content_probe": {
            "text_layer": _enum(probe["text_layer"], "parse_plan.content_probe.text_layer", ("none", "present", "mixed")),
            "image_units": image_units,
            "sampled_units": _int(probe["sampled_units"], "parse_plan.content_probe.sampled_units", minimum=0),
            "ocr_needed": _bool(probe["ocr_needed"], "parse_plan.content_probe.ocr_needed"),
        },
        "selected_engine": _text(obj["selected_engine"], "parse_plan.selected_engine", maximum=128),
        "capability_snapshot": {
            "parser": _text(snapshot["parser"], "parse_plan.capability_snapshot.parser", maximum=128),
            "ocr": snapshot["ocr"],
            "vlm": snapshot["vlm"],
            "policy_revision": _revision(snapshot["policy_revision"], "parse_plan.capability_snapshot.policy_revision"),
        },
        "fallback_policy": _enum(obj["fallback_policy"], "parse_plan.fallback_policy", ("none", "local_only", "blocked_configuration")),
        "estimated_units": estimated,
        "policy_revision": _revision(obj["policy_revision"], "parse_plan.policy_revision"),
    }


def validate_work_signature(value: Mapping[str, Any]) -> dict[str, Any]:
    """C06 reuse key: notes/roles/order are intentionally absent."""
    obj = _obj(
        value,
        "work_signature",
        (
            "algorithm_version",
            "owner_scope",
            "subject_id",
            "source_sha256",
            "text_revision",
            "block_hashes",
            "parser_version",
            "chunker_version",
            "embedding_signature",
            "model_signature",
        ),
    )
    subject = _text(obj["subject_id"], "work_signature.subject_id", maximum=64)
    if SUBJECT_ID_RE.fullmatch(subject) is None:
        _fail(ContractCode.INVALID_INPUT, "work_signature.subject_id", "invalid subject id")
    blocks = [_hash(item, "work_signature.block_hashes") for item in _list(obj["block_hashes"], "work_signature.block_hashes", maximum=20_000, minimum=1)]
    _unique(blocks, "work_signature.block_hashes")
    embedding = obj["embedding_signature"]
    if embedding is not None:
        embedding = _text(embedding, "work_signature.embedding_signature", maximum=512)
    model = obj["model_signature"]
    if model is not None:
        model = _text(model, "work_signature.model_signature", maximum=512)
    return {
        "algorithm_version": _text(obj["algorithm_version"], "work_signature.algorithm_version", maximum=128),
        "owner_scope": _text(obj["owner_scope"], "work_signature.owner_scope", maximum=256),
        "subject_id": subject,
        "source_sha256": _hash(obj["source_sha256"], "work_signature.source_sha256"),
        "text_revision": _revision(obj["text_revision"], "work_signature.text_revision"),
        "block_hashes": blocks,
        "parser_version": _text(obj["parser_version"], "work_signature.parser_version", maximum=128),
        "chunker_version": _text(obj["chunker_version"], "work_signature.chunker_version", maximum=128),
        "embedding_signature": embedding,
        "model_signature": model,
    }


def validate_rerank_request(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "rerank_request",
        ("protocol", "profile_id", "model_id", "query", "candidates", "top_n", "timeout_ms", "max_retries"),
    )
    protocol = _enum(obj["protocol"], "rerank_request.protocol", ("jina_v1", "cohere_v2"))
    query = _text(obj["query"], "rerank_request.query", maximum=2_000)
    candidates: list[dict[str, Any]] = []
    total_tokens = 0
    raw_candidates = _list(obj["candidates"], "rerank_request.candidates", maximum=30, minimum=1)
    seen: list[str] = []
    for index, item in enumerate(raw_candidates):
        path = f"rerank_request.candidates[{index}]"
        candidate = _obj(item, path, ("candidate_id", "text", "estimated_tokens"))
        candidate_id = _text(candidate["candidate_id"], f"{path}.candidate_id", maximum=128)
        see = _text(candidate["text"], f"{path}.text", maximum=MAX_TEXT)
        estimated = _int(candidate["estimated_tokens"], f"{path}.estimated_tokens", minimum=1, maximum=2_048)
        total_tokens += estimated
        seen.append(candidate_id)
        candidates.append({"candidate_id": candidate_id, "text": see, "estimated_tokens": estimated})
    _unique(seen, "rerank_request.candidates")
    if total_tokens > 12_000:
        _fail(ContractCode.INVALID_RANGE, "rerank_request.candidates", "estimated tokens exceed 12000")
    top_n = obj["top_n"]
    if top_n is not None:
        top_n = _int(top_n, "rerank_request.top_n", minimum=1, maximum=len(candidates))
    timeout = _int(obj["timeout_ms"], "rerank_request.timeout_ms", minimum=1, maximum=10_000)
    retries = _int(obj["max_retries"], "rerank_request.max_retries", minimum=0, maximum=2)
    # Jina v1 exposes top_n; Cohere v2 does too.  A protocol value is explicit
    # so a custom gateway cannot be silently treated as either vendor.
    return {
        "protocol": protocol,
        "profile_id": _text(obj["profile_id"], "rerank_request.profile_id", maximum=128),
        "model_id": _text(obj["model_id"], "rerank_request.model_id", maximum=256),
        "query": query,
        "candidates": candidates,
        "top_n": top_n,
        "timeout_ms": timeout,
        "max_retries": retries,
    }


def validate_rerank_result(value: Mapping[str, Any], *, request: Mapping[str, Any] | None = None) -> dict[str, Any]:
    obj = _obj(value, "rerank_result", ("status", "items", "degraded_reasons", "allow_subset"))
    status = _enum(obj["status"], "rerank_result.status", ("ok", "degraded"))
    allow_subset = _bool(obj["allow_subset"], "rerank_result.allow_subset")
    items: list[dict[str, Any]] = []
    valid_ids: set[str] | None = None
    if request is not None:
        validated_request = validate_rerank_request(request)
        valid_ids = {row["candidate_id"] for row in validated_request["candidates"]}
    seen: list[str] = []
    for index, item in enumerate(_list(obj["items"], "rerank_result.items", maximum=30)):
        path = f"rerank_result.items[{index}]"
        row = _obj(item, path, ("candidate_id", "score"))
        candidate_id = _text(row["candidate_id"], f"{path}.candidate_id", maximum=128)
        score = row["score"]
        if not _is_number(score):
            _fail(ContractCode.INVALID_INPUT, f"{path}.score", "score must be finite")
        if valid_ids is not None and candidate_id not in valid_ids:
            _fail(ContractCode.INVALID_INPUT, f"{path}.candidate_id", "unknown candidate")
        seen.append(candidate_id)
        items.append({"candidate_id": candidate_id, "score": float(score)})
    _unique(seen, "rerank_result.items")
    reasons = [_text(item, "rerank_result.degraded_reasons", maximum=256) for item in _list(obj["degraded_reasons"], "rerank_result.degraded_reasons", maximum=20)]
    if status == "degraded" and not reasons:
        _fail(ContractCode.INVALID_INPUT, "rerank_result.degraded_reasons", "degraded result needs a reason")
    if status == "ok" and not items:
        _fail(ContractCode.INVALID_INPUT, "rerank_result.items", "successful rerank cannot be empty")
    if valid_ids is not None and not allow_subset and set(seen) != valid_ids:
        _fail(ContractCode.INVALID_INPUT, "rerank_result.items", "protocol requires all candidates")
    return {"status": status, "items": items, "degraded_reasons": reasons, "allow_subset": allow_subset}


def validate_migration_preview(value: Mapping[str, Any]) -> dict[str, Any]:
    obj = _obj(
        value,
        "migration_preview",
        (
            "schema_version",
            "source_versions",
            "counts",
            "unmapped_items",
            "required_bytes",
            "available_bytes",
            "backup_required",
            "rollback_supported",
        ),
    )
    schema_version = _int(obj["schema_version"], "migration_preview.schema_version", minimum=1)
    if schema_version != SCHEMA_VERSION:
        _fail(ContractCode.UNSUPPORTED_VERSION, "migration_preview.schema_version", "unsupported schema version")
    versions = obj["source_versions"]
    if not isinstance(versions, dict) or not versions:
        _fail(ContractCode.INVALID_INPUT, "migration_preview.source_versions", "expected non-empty object")
    normalized_versions: dict[str, str] = {}
    for key, version in versions.items():
        normalized_versions[_text(key, "migration_preview.source_versions", maximum=128)] = _text(version, f"migration_preview.source_versions.{key}", maximum=128)
    counts = obj["counts"]
    if not isinstance(counts, dict):
        _fail(ContractCode.INVALID_INPUT, "migration_preview.counts", "expected object")
    normalized_counts: dict[str, int] = {}
    for key, count in counts.items():
        name = _text(key, "migration_preview.counts", maximum=128)
        normalized_counts[name] = _int(count, f"migration_preview.counts.{name}", minimum=0)
    unmapped = [_text(item, "migration_preview.unmapped_items", maximum=256) for item in _list(obj["unmapped_items"], "migration_preview.unmapped_items", maximum=20_000)]
    required_bytes = _int(obj["required_bytes"], "migration_preview.required_bytes", minimum=0)
    available = _int(obj["available_bytes"], "migration_preview.available_bytes", minimum=0)
    if required_bytes > available:
        _fail(ContractCode.INVALID_RANGE, "migration_preview.required_bytes", "not enough target space")
    return {
        "schema_version": schema_version,
        "source_versions": normalized_versions,
        "counts": normalized_counts,
        "unmapped_items": unmapped,
        "required_bytes": required_bytes,
        "available_bytes": available,
        "backup_required": _bool(obj["backup_required"], "migration_preview.backup_required"),
        "rollback_supported": _bool(obj["rollback_supported"], "migration_preview.rollback_supported"),
    }


SCHEMA_REGISTRY: dict[str, Callable[..., dict[str, Any]]] = {
    "source_ref": validate_source_ref,
    "content_part": validate_content_part,
    "unit_quality": validate_unit_quality,
    "course_node": validate_course_node,
    "material_binding": validate_material_binding,
    "material_learning_meta": validate_material_learning_meta,
    "concept": validate_concept,
    "question": validate_question,
    "relation": validate_relation,
    "generation": validate_generation,
    "pipeline_run": validate_pipeline_run,
    "subject_query": validate_subject_query,
    "query_result": validate_query_result,
    "query_page": validate_query_page,
    "command": validate_command_envelope,
    "read_query": validate_read_query_envelope,
    "usage_record": validate_usage_record,
    "budget": validate_budget,
    "budget_default": validate_budget_default,
    "budget_settings": validate_budget_settings,
    "parse_plan": validate_parse_plan,
    "work_signature": validate_work_signature,
    "rerank_request": validate_rerank_request,
    "rerank_result": validate_rerank_result,
    "rerank_diagnostics": validate_rerank_diagnostics,
    "migration_preview": validate_migration_preview,
}


def validate_contract(name: str, value: Mapping[str, Any], **kwargs: Any) -> dict[str, Any]:
    validator = SCHEMA_REGISTRY.get(name)
    if validator is None:
        _fail(ContractCode.UNKNOWN_SCHEMA, "$", "unknown schema name")
    return validator(value, **kwargs)


def canonical_json(value: Any) -> str:
    """Canonical, non-lossy serialization used for hashes and parity checks."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
