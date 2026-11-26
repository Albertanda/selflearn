"""Strict, engine-independent contracts for document recognition.

The objects here are the persistence boundary for the new recognition flow.
They are deliberately independent of FastAPI and of the legacy
:class:`~deeptutor.services.parsing.types.ParsedDocument`: callers can validate
an artifact without importing a parser, and the bridge IR keeps its historical
shape.

Only canonical JSON values are accepted.  In particular, ``bool`` is not an
integer here (Python's ``isinstance(True, int)`` trap), non-finite floats are
rejected, and an artifact digest is recomputed from the public fields rather
than trusted.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import re
from typing import Any, Mapping

SCHEMA_VERSION = 1

PARSE_REVISION_RE = re.compile(r"^dprev_[0-9a-f]{32}$")
STATE_REVISION_RE = re.compile(r"^dstate_[0-9a-f]{20}$")
MATERIAL_ID_RE = re.compile(r"^mat_[A-Za-z0-9_-]{1,100}$")
ASSET_ID_RE = re.compile(r"^asset_[0-9a-f]{16,64}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)

QUALITY_CODES = frozenset(
    {
        "replacement_character",
        "isolated_surrogate",
        "control_character",
        "private_use_character",
        "symbol_font_suspected",
        "math_syntax_error",
        "formula_text_mixed",
        "formula_symbol_conflict",
        "formula_object_unresolved",
        "formula_object_missing",
        "empty_visual_page",
        "missing_page",
        "unsupported_asset",
        "unprocessed_visual",
        "unknown_block",
        "legacy_coverage_unknown",
        "settings_outdated",
    }
)
SEVERITIES = frozenset({"info", "warning", "error"})
EVIDENCE_KINDS = frozenset({"deterministic", "heuristic", "comparison"})
BLOCK_KINDS = frozenset(
    {"text", "heading", "list", "table", "formula", "image", "chart", "unknown"}
)
FORMULA_SOURCES = frozenset({"native_omml", "parser", "vision", "none"})
REVIEW_STATES = frozenset({"unreviewed", "confirmed", "rejected"})
QUALITY_STATES = frozenset({"pass", "needs_review", "unreadable", "unknown"})
COVERAGE_STATES = frozenset(
    {
        "recognized",
        "needs_review",
        "unprocessed",
        "failed",
        "empty_confirmed",
        "unsupported",
    }
)
MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
MAX_BLOCKS = 20_000
MAX_TEXT_CODEPOINTS = 2_000_000
MAX_ASSET_BYTES = 8 * 1024 * 1024

_ENGINE_REQUEST_KEYS = {
    "engine",
    "backend_mode",
    "model_version",
    "language",
    "is_ocr",
    "enable_formula",
    "enable_table",
    "parser_signature",
    "adapter_version",
    "normalizer_version",
    "quality_version",
}
_QUALITY_ISSUE_KEYS = {
    "code",
    "severity",
    "page",
    "slide",
    "block_ids",
    "evidence_kind",
}
_RECOGNITION_BLOCK_KEYS = {
    "block_id",
    "order",
    "kind",
    "text",
    "page",
    "slide",
    "bbox",
    "source_block_ids",
    "asset_ids",
    "formula_source",
    "issues",
    "review",
}
_PARSE_REVISION_KEYS = {
    "schema_version",
    "parse_revision",
    "material_id",
    "material_revision",
    "source_sha256",
    "engine_request",
    "base_parse_revision",
    "original_pages",
    "blocks",
    "coverage",
    "quality",
    "issues",
    "review",
    "assets",
    "created_at",
    "artifact_sha256",
}
_DOCUMENT_STATE_KEYS = {"schema_version", "revision", "materials", "updated_at"}
_POINTER_KEYS = {
    "material_revision",
    "source_sha256",
    "parse_revision",
    "artifact_sha256",
    "adoption_request_id",
}
_COVERAGE_KEYS = {"total", "units", "complete"}
_COVERAGE_UNIT_KEYS = {"page", "slide", "state"}
_ASSET_KEYS = {"asset_id", "sha256", "mime_type", "bytes"}

EMPTY_STATE_REVISION = "dstate_00000000000000000000"
EMPTY_UPDATED_AT = "1970-01-01T00:00:00Z"


class RecognitionContractError(ValueError):
    """A stable, non-reflective validation failure."""

    def __init__(self, field: str, message: str) -> None:
        self.field = str(field)[:160]
        self.message = str(message)[:240]
        super().__init__(f"{self.field}: {self.message}")


def _fail(field: str, message: str) -> None:
    raise RecognitionContractError(field, message)


def _mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _fail(field, "must be an object")
    return dict(value)


def _exact_keys(value: Mapping[str, Any], expected: set[str], field: str) -> None:
    unknown = set(value) - expected
    missing = expected - set(value)
    if unknown:
        _fail(field, "contains unknown fields")
    if missing:
        _fail(field, "is missing required fields")


def _string(value: Any, field: str, *, maximum: int, minimum: int = 1) -> str:
    if not isinstance(value, str):
        _fail(field, "must be a string")
    if len(value) < minimum or len(value) > maximum:
        _fail(field, "has an invalid length")
    return value


def _bool(value: Any, field: str) -> bool:
    if type(value) is not bool:
        _fail(field, "must be a boolean")
    return value


def _integer(value: Any, field: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if type(value) is not int:
        _fail(field, "must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        _fail(field, "is out of range")
    return value


def _optional_positive_page(value: Any, field: str) -> int | None:
    if value is None:
        return None
    return _integer(value, field, minimum=1)


def _optional_sha(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        _fail(field, "must be a lowercase sha256")
    return value


def _unique_strings(
    value: Any, field: str, *, maximum: int = 160, pattern: re.Pattern[str] | None = None
) -> list[str]:
    if not isinstance(value, list):
        _fail(field, "must be an array")
    out: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        item_value = _string(item, f"{field}[{index}]", maximum=maximum)
        if pattern is not None and not pattern.fullmatch(item_value):
            _fail(f"{field}[{index}]", "has an invalid format")
        if item_value in seen:
            _fail(field, "must not contain duplicates")
        seen.add(item_value)
        out.append(item_value)
    return out


def _timestamp(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        _fail(field, "must be an ISO-8601 timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _fail(field, "must be an ISO-8601 timestamp")
    if parsed.tzinfo is None:
        _fail(field, "must include a timezone")
    return value


def _canonical_json(value: Any) -> str:
    try:
        result = json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        # Raw quality analysis may inspect lone surrogates. Persisted UTF-8
        # artifacts cannot contain them; refuse with a controlled error rather
        # than deleting/replacing source characters or leaking an encoder error.
        result.encode("utf-8")
        return result
    except (TypeError, ValueError) as exc:
        raise RecognitionContractError("value", "must be canonical JSON") from exc


def canonical_digest(scope: str, payload: Any) -> str:
    """Domain-separated sha256 over canonical JSON."""

    return hashlib.sha256(
        f"{scope}\n{_canonical_json(payload)}".encode("utf-8")
    ).hexdigest()


def artifact_digest(payload: Mapping[str, Any]) -> str:
    """Hash a parse revision without its self-hash or volatile timestamp."""

    content = {
        key: value
        for key, value in dict(payload).items()
        if key not in {"artifact_sha256", "created_at"}
    }
    return hashlib.sha256(_canonical_json(content).encode("utf-8")).hexdigest()


def document_state_revision(materials: Mapping[str, Any] | None) -> str:
    """Derive a state revision from material pointers.

    The contract only requires the ``dstate_`` shape; deriving it here keeps
    writes deterministic.  The all-zero revision is reserved for the read-only
    empty state and is never used for a non-empty pointer map.
    """

    current = dict(materials or {})
    if not current:
        return EMPTY_STATE_REVISION
    digest = canonical_digest("document-state-v1", current)
    return f"dstate_{digest[:20]}"


def empty_document_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": EMPTY_STATE_REVISION,
        "materials": {},
        "updated_at": EMPTY_UPDATED_AT,
    }


def validate_engine_request(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "engine_request")
    _exact_keys(payload, _ENGINE_REQUEST_KEYS, "engine_request")
    if payload["engine"] not in {"text_only", "mineru", "vision", "deepseek"}:
        _fail("engine_request.engine", "is not a supported recognition engine")
    if payload["backend_mode"] not in {"builtin", "cloud", "local", "model"}:
        _fail("engine_request.backend_mode", "is not a supported backend")
    model_version = payload["model_version"]
    if model_version is not None and model_version not in {"pipeline", "vlm", "text_recognition", "rich_layout_recognition"}:
        _fail("engine_request.model_version", "is not supported")
    if payload["engine"] == "mineru" and (
        payload["backend_mode"] not in {"cloud", "local"} or model_version not in {"pipeline", "vlm"}
    ):
        _fail("engine_request", "MinerU requires an explicit backend and model version")
    if payload["engine"] == "deepseek" and (
        payload["backend_mode"] != "cloud" or model_version not in {"text_recognition", "rich_layout_recognition"}
    ):
        _fail("engine_request", "DeepSeek requires the cloud backend and an explicit recognition purpose")
    if payload["engine"] == "text_only" and (
        payload["backend_mode"] != "builtin" or model_version is not None
    ):
        _fail("engine_request", "text-only requires the builtin backend")
    if payload["engine"] == "vision" and (
        payload["backend_mode"] != "model" or model_version is not None
    ):
        # The concrete provider/model is certified by the immutable visual
        # provenance sidecar; this request identifies only the engine class.
        _fail("engine_request", "vision requires the model backend")
    _string(payload["language"], "engine_request.language", maximum=40)
    for key in ("is_ocr", "enable_formula", "enable_table"):
        _bool(payload[key], f"engine_request.{key}")
    for key in (
        "parser_signature",
        "adapter_version",
        "normalizer_version",
        "quality_version",
    ):
        _string(payload[key], f"engine_request.{key}", maximum=160)
    # Rebuild explicitly so nested credential-shaped values can never ride
    # along even if a caller bypasses the key check with a custom mapping.
    return {
        "engine": payload["engine"],
        "backend_mode": payload["backend_mode"],
        "model_version": model_version,
        "language": payload["language"],
        "is_ocr": payload["is_ocr"],
        "enable_formula": payload["enable_formula"],
        "enable_table": payload["enable_table"],
        "parser_signature": payload["parser_signature"],
        "adapter_version": payload["adapter_version"],
        "normalizer_version": payload["normalizer_version"],
        "quality_version": payload["quality_version"],
    }


def validate_quality_issue(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "issue")
    _exact_keys(payload, _QUALITY_ISSUE_KEYS, "issue")
    if payload["code"] not in QUALITY_CODES:
        _fail("issue.code", "is not a controlled quality code")
    if payload["severity"] not in SEVERITIES:
        _fail("issue.severity", "is not a supported severity")
    page = _optional_positive_page(payload["page"], "issue.page")
    slide = _optional_positive_page(payload["slide"], "issue.slide")
    if page is not None and slide is not None:
        _fail("issue", "cannot carry both page and slide")
    if payload["evidence_kind"] not in EVIDENCE_KINDS:
        _fail("issue.evidence_kind", "is not supported")
    return {
        "code": payload["code"],
        "severity": payload["severity"],
        "page": page,
        "slide": slide,
        "block_ids": _unique_strings(payload["block_ids"], "issue.block_ids"),
        "evidence_kind": payload["evidence_kind"],
    }


def validate_bbox(value: Any) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        _fail("bbox", "must be null or four numbers")
    out: list[float] = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            _fail(f"bbox[{index}]", "must be numeric")
        number = float(item)
        if not math.isfinite(number) or number < 0 or number > 1:
            _fail(f"bbox[{index}]", "must be finite and in [0, 1]")
        out.append(number)
    if not (out[0] < out[2] and out[1] < out[3]):
        _fail("bbox", "must increase on x and y")
    return out


def validate_recognition_block(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "block")
    _exact_keys(payload, _RECOGNITION_BLOCK_KEYS, "block")
    block_id = _string(payload["block_id"], "block.block_id", maximum=160)
    order = _integer(payload["order"], "block.order")
    if payload["kind"] not in BLOCK_KINDS:
        _fail("block.kind", "is not a recognition block kind")
    text = _string(payload["text"], "block.text", minimum=0, maximum=MAX_TEXT_CODEPOINTS)
    page = _optional_positive_page(payload["page"], "block.page")
    slide = _optional_positive_page(payload["slide"], "block.slide")
    if page is not None and slide is not None:
        _fail("block", "cannot carry both page and slide")
    if payload["formula_source"] not in FORMULA_SOURCES:
        _fail("block.formula_source", "is not supported")
    if payload["review"] not in REVIEW_STATES:
        _fail("block.review", "is not supported")
    if not isinstance(payload["issues"], list):
        _fail("block.issues", "must be an array")
    return {
        "block_id": block_id,
        "order": order,
        "kind": payload["kind"],
        "text": text,
        "page": page,
        "slide": slide,
        "bbox": validate_bbox(payload["bbox"]),
        "source_block_ids": _unique_strings(
            payload["source_block_ids"], "block.source_block_ids"
        ),
        "asset_ids": _unique_strings(
            payload["asset_ids"], "block.asset_ids", maximum=70, pattern=ASSET_ID_RE
        ),
        "formula_source": payload["formula_source"],
        "issues": [validate_quality_issue(issue) for issue in payload["issues"]],
        "review": payload["review"],
    }


def _validate_coverage(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "coverage")
    _exact_keys(payload, _COVERAGE_KEYS, "coverage")
    total = payload["total"]
    if total is not None:
        total = _integer(total, "coverage.total")
    complete = _bool(payload["complete"], "coverage.complete")
    if not isinstance(payload["units"], list):
        _fail("coverage.units", "must be an array")
    units: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for index, item in enumerate(payload["units"]):
        row = _mapping(item, f"coverage.units[{index}]")
        _exact_keys(row, _COVERAGE_UNIT_KEYS, f"coverage.units[{index}]")
        page = _optional_positive_page(row["page"], f"coverage.units[{index}].page")
        slide = _optional_positive_page(row["slide"], f"coverage.units[{index}].slide")
        if (page is None) == (slide is None):
            _fail(f"coverage.units[{index}]", "must carry exactly one physical unit")
        if row["state"] not in COVERAGE_STATES:
            _fail(f"coverage.units[{index}].state", "is not supported")
        key = ("page", page) if page is not None else ("slide", slide)
        if key in seen:
            _fail("coverage.units", "must not repeat a physical unit")
        seen.add(key)
        units.append({"page": page, "slide": slide, "state": row["state"]})
    if len({kind for kind, _number in seen}) > 1:
        _fail("coverage.units", "cannot mix pages and slides")
    if seen and {number for _kind, number in seen} != set(range(1, len(units) + 1)) and total is not None:
        _fail("coverage.units", "must enumerate physical units from one")
    if complete and (total is None or any(row["state"] in {"unprocessed", "failed", "unsupported"} for row in units)):
        _fail("coverage.complete", "cannot claim unknown or unfinished coverage")
    if total is not None and total != len(units):
        _fail("coverage.total", "must equal the physical coverage rows")
    return {"total": total, "units": units, "complete": complete}


def validate_asset(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "asset")
    _exact_keys(payload, _ASSET_KEYS, "asset")
    asset_id = _string(payload["asset_id"], "asset.asset_id", maximum=70)
    if not ASSET_ID_RE.fullmatch(asset_id):
        _fail("asset.asset_id", "has an invalid format")
    sha = _optional_sha(payload["sha256"], "asset.sha256")
    if sha is None:
        _fail("asset.sha256", "is required")
    if payload["mime_type"] not in MIME_TYPES:
        _fail("asset.mime_type", "is not an inert image type")
    size = _integer(payload["bytes"], "asset.bytes", minimum=1, maximum=MAX_ASSET_BYTES)
    return {
        "asset_id": asset_id,
        "sha256": sha,
        "mime_type": payload["mime_type"],
        "bytes": size,
    }


def validate_parse_revision(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "parse_revision")
    _exact_keys(payload, _PARSE_REVISION_KEYS | ({"formula_objects_sha256"} & payload.keys()), "parse_revision")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != SCHEMA_VERSION:
        _fail("parse_revision.schema_version", "is not supported")
    parse_revision = _string(
        payload["parse_revision"], "parse_revision.parse_revision", maximum=38
    )
    if not PARSE_REVISION_RE.fullmatch(parse_revision):
        _fail("parse_revision.parse_revision", "has an invalid format")
    material_id = _string(payload["material_id"], "parse_revision.material_id", maximum=105)
    if not MATERIAL_ID_RE.fullmatch(material_id):
        _fail("parse_revision.material_id", "has an invalid format")
    material_revision = _string(
        payload["material_revision"], "parse_revision.material_revision", maximum=160
    )
    source_sha = _optional_sha(payload["source_sha256"], "parse_revision.source_sha256")
    if source_sha is None:
        _fail("parse_revision.source_sha256", "is required")
    engine_request = validate_engine_request(payload["engine_request"])
    base = payload["base_parse_revision"]
    if base is not None and (
        not isinstance(base, str) or not PARSE_REVISION_RE.fullmatch(base)
    ):
        _fail("parse_revision.base_parse_revision", "has an invalid format")
    if not isinstance(payload["original_pages"], list):
        _fail("parse_revision.original_pages", "must be an array")
    pages: list[int] = []
    for index, item in enumerate(payload["original_pages"]):
        page = _integer(item, f"parse_revision.original_pages[{index}]", minimum=1)
        if page in pages:
            _fail("parse_revision.original_pages", "must not contain duplicates")
        pages.append(page)
    if not isinstance(payload["blocks"], list) or len(payload["blocks"]) > MAX_BLOCKS:
        _fail("parse_revision.blocks", "is not a bounded array")
    blocks = [validate_recognition_block(block) for block in payload["blocks"]]
    if sum(len(block["text"]) for block in blocks) > MAX_TEXT_CODEPOINTS:
        _fail("parse_revision.blocks", "exceeds the total text limit")
    ids: set[str] = set()
    for index, block in enumerate(blocks):
        if block["order"] != index:
            _fail(f"parse_revision.blocks[{index}].order", "must be sequential")
        if block["block_id"] in ids:
            _fail("parse_revision.blocks", "must not repeat block ids")
        ids.add(block["block_id"])
    coverage = _validate_coverage(payload["coverage"])
    declared_units = {coverage_unit_key(row) for row in coverage["units"]}
    for block in blocks:
        unit = coverage_unit_key(block)
        if unit is not None and coverage["total"] is not None and unit not in declared_units:
            _fail("parse_revision.blocks", "references an undeclared physical unit")
    if payload["quality"] not in QUALITY_STATES:
        _fail("parse_revision.quality", "is not supported")
    if payload["review"] not in REVIEW_STATES:
        _fail("parse_revision.review", "is not supported")
    if not isinstance(payload["issues"], list):
        _fail("parse_revision.issues", "must be an array")
    issues = [validate_quality_issue(issue) for issue in payload["issues"]]
    if not isinstance(payload["assets"], list):
        _fail("parse_revision.assets", "must be an array")
    assets = [validate_asset(asset) for asset in payload["assets"]]
    if sum(asset["bytes"] for asset in assets) > 200 * 1024 * 1024:
        _fail("parse_revision.assets", "exceeds the total asset limit")
    asset_ids = [asset["asset_id"] for asset in assets]
    if len(asset_ids) != len(set(asset_ids)):
        _fail("parse_revision.assets", "must not repeat asset ids")
    declared_assets = set(asset_ids)
    for block in blocks:
        if not set(block["asset_ids"]) <= declared_assets:
            _fail("parse_revision.blocks", "references an undeclared asset")
    created_at = _timestamp(payload["created_at"], "parse_revision.created_at")
    artifact_sha = _optional_sha(payload["artifact_sha256"], "parse_revision.artifact_sha256")
    if artifact_sha is None:
        _fail("parse_revision.artifact_sha256", "is required")
    out = {
        "schema_version": SCHEMA_VERSION,
        "parse_revision": parse_revision,
        "material_id": material_id,
        "material_revision": material_revision,
        "source_sha256": source_sha,
        "engine_request": engine_request,
        "base_parse_revision": base,
        "original_pages": pages,
        "blocks": blocks,
        "coverage": coverage,
        "quality": payload["quality"],
        "issues": issues,
        "review": payload["review"],
        "assets": assets,
        "created_at": created_at,
        "artifact_sha256": artifact_sha,
    }
    if "formula_objects_sha256" in payload:
        digest = _optional_sha(payload["formula_objects_sha256"], "parse_revision.formula_objects_sha256")
        if not digest:
            _fail("parse_revision.formula_objects_sha256", "must be a digest")
        out["formula_objects_sha256"] = digest
    if len(_canonical_json(out).encode("utf-8")) > 16 * 1024 * 1024:
        _fail("parse_revision", "exceeds the serialized artifact limit")
    if artifact_digest(out) != artifact_sha:
        _fail("parse_revision.artifact_sha256", "does not match the canonical artifact")
    return out


def validate_document_state(value: Any) -> dict[str, Any]:
    payload = _mapping(value, "document_state")
    _exact_keys(payload, _DOCUMENT_STATE_KEYS, "document_state")
    if type(payload["schema_version"]) is not int or payload["schema_version"] != SCHEMA_VERSION:
        _fail("document_state.schema_version", "is not supported")
    revision = _string(payload["revision"], "document_state.revision", maximum=27)
    if not STATE_REVISION_RE.fullmatch(revision):
        _fail("document_state.revision", "has an invalid format")
    raw_materials = _mapping(payload["materials"], "document_state.materials")
    materials: dict[str, dict[str, Any]] = {}
    for material_id, pointer in raw_materials.items():
        if not isinstance(material_id, str) or not MATERIAL_ID_RE.fullmatch(material_id):
            _fail("document_state.materials", "contains an invalid material id")
        row = _mapping(pointer, f"document_state.materials.{material_id}")
        _exact_keys(row, _POINTER_KEYS, f"document_state.materials.{material_id}")
        material_revision = _string(
            row["material_revision"],
            f"document_state.materials.{material_id}.material_revision",
            maximum=160,
        )
        source_sha = _optional_sha(
            row["source_sha256"],
            f"document_state.materials.{material_id}.source_sha256",
        )
        artifact_sha = _optional_sha(
            row["artifact_sha256"],
            f"document_state.materials.{material_id}.artifact_sha256",
        )
        parse_revision = _string(
            row["parse_revision"],
            f"document_state.materials.{material_id}.parse_revision",
            maximum=38,
        )
        request_id = _string(
            row["adoption_request_id"],
            f"document_state.materials.{material_id}.adoption_request_id",
            maximum=36,
        )
        if source_sha is None or artifact_sha is None:
            _fail(f"document_state.materials.{material_id}", "has a missing digest")
        if not PARSE_REVISION_RE.fullmatch(parse_revision):
            _fail(f"document_state.materials.{material_id}.parse_revision", "has an invalid format")
        if not UUID4_RE.fullmatch(request_id):
            _fail(
                f"document_state.materials.{material_id}.adoption_request_id",
                "must be a UUID4",
            )
        materials[material_id] = {
            "material_revision": material_revision,
            "source_sha256": source_sha,
            "parse_revision": parse_revision,
            "artifact_sha256": artifact_sha,
            "adoption_request_id": request_id,
        }
    updated_at = _timestamp(payload["updated_at"], "document_state.updated_at")
    return {
        "schema_version": SCHEMA_VERSION,
        "revision": revision,
        "materials": materials,
        "updated_at": updated_at,
    }


def to_legacy_quality(value: str) -> str:
    """Project the versioned quality enum onto old consumer values."""

    if value == "pass":
        return "complete"
    if value == "needs_review":
        return "needs_review"
    if value == "unreadable":
        return "unreadable"
    return "needs_review"


def coverage_unit_key(row: Mapping[str, Any]) -> tuple[str, int] | None:
    page = row.get("page")
    slide = row.get("slide")
    if type(page) is int and page >= 1 and slide is None:
        return ("page", page)
    if type(slide) is int and slide >= 1 and page is None:
        return ("slide", slide)
    return None


__all__ = [
    "ASSET_ID_RE",
    "BLOCK_KINDS",
    "COVERAGE_STATES",
    "EMPTY_STATE_REVISION",
    "EMPTY_UPDATED_AT",
    "EVIDENCE_KINDS",
    "FORMULA_SOURCES",
    "MATERIAL_ID_RE",
    "MAX_ASSET_BYTES",
    "MAX_BLOCKS",
    "MAX_TEXT_CODEPOINTS",
    "PARSE_REVISION_RE",
    "QUALITY_CODES",
    "QUALITY_STATES",
    "REVIEW_STATES",
    "SCHEMA_VERSION",
    "SHA256_RE",
    "STATE_REVISION_RE",
    "RecognitionContractError",
    "artifact_digest",
    "canonical_digest",
    "coverage_unit_key",
    "document_state_revision",
    "empty_document_state",
    "to_legacy_quality",
    "validate_asset",
    "validate_bbox",
    "validate_document_state",
    "validate_engine_request",
    "validate_parse_revision",
    "validate_quality_issue",
    "validate_recognition_block",
]
