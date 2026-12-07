"""Bounded visual transcription into private, reviewable parse candidates.

The module is the DOC-R3 adapter around the existing document-recognition
authority.  It never changes current text, never writes a legacy parse cache or
page-OCR overlay, and never invokes the retrieval index.  A call is accepted
only after the source bytes, base revision, target pages, model profile and
budget have been frozen; one request produces at most one wire attempt and one
usage record.  The machine transcript is sealed as an immutable candidate and
must be explicitly adopted through :func:`document_recognition.adopt_candidate`.
"""

from __future__ import annotations

import asyncio
import base64
from contextlib import suppress
from copy import deepcopy
import hashlib

from . import exam_rows
import io
import json
import logging
import math
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Mapping, Sequence

from deeptutor.services.llm import factory
from deeptutor.services.llm.capabilities import supports_vision
from deeptutor.services.llm.types import finish_was_truncated
from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.services.parsing import recognition_quality
from deeptutor.subjects import (
    document_recognition,
    document_state,
    json_store,
    repair_plan,
    store,
    subject_operations,
    visual_regions,
    workbench_jobs,
)
from deeptutor.subjects.learning import budget_ledger, study_batches
from deeptutor.subjects.workbench_contracts import (
    coverage_view,
    require_revision,
    require_uuid4,
    utc_now,
)
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
VISUAL_KIND = "document_visual"
VISUAL_ADAPTER_VERSION = "doc-visual-v1"
VISUAL_SCHEMA_VERSION = 1
PROVENANCE_NAME = document_state.VISUAL_PROVENANCE_NAME
WORK_DIR = "document_visual_work"
MAX_TARGETS = None  # historical compatibility; target count is bounded by the frozen plan
MAX_CALLS = None  # historical compatibility; Budget V2 is authoritative
MAX_OUTPUT_TOKENS_PER_CALL = 4096
MAX_RESERVED_OUTPUT_TOKENS = None  # historical compatibility
MAX_TIMEOUT_SECONDS = 120
VISUAL_TIMEOUT_SECONDS = MAX_TIMEOUT_SECONDS
MAX_LONG_EDGE = 2400
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_CONCURRENCY = 2
MAX_EDIT_CHARS = 200_000
MAX_EDIT_TARGETS = 8
_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_PARSE_REVISION_RE = re.compile(r"^dprev_[0-9a-f]{32}$")
_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_ASSET_RE = re.compile(r"^asset_[0-9a-f]{16,64}$")

_CANCELS: dict[str, threading.Event] = {}
_CANCELS_LOCK = threading.Lock()
_TASKS: set[asyncio.Task] = set()
_INFLIGHT: set[asyncio.Task] = set()


class _VisualCancelled(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Small shared helpers (document_recognition owns source/record verification)
# ---------------------------------------------------------------------------


def _event_key(subject_id: str, job_id: str) -> str:
    return f"visual:{subject_id}:{job_id}"


def cancel_event_for_tests(subject_id: str, job_id: str) -> threading.Event:
    key = _event_key(subject_id, job_id)
    with _CANCELS_LOCK:
        event = _CANCELS.get(key)
        if event is None:
            event = threading.Event()
            _CANCELS[key] = event
        return event


def _cleanup_event(subject_id: str, job_id: str) -> None:
    with _CANCELS_LOCK:
        _CANCELS.pop(_event_key(subject_id, job_id), None)


def _job_cancel_requested(subject_id: str, job_id: str) -> bool:
    event = cancel_event_for_tests(subject_id, job_id)
    if event.is_set():
        return True
    try:
        job = workbench_jobs.read_job(subject_id, job_id)
        parent_id = (job.get("metadata") or {}).get("auto_repair_parent_job_id")
        if parent_id:
            from deeptutor.subjects.document_auto_repair import _parent_cancelled

            if _parent_cancelled(subject_id, parent_id):
                return True
        return bool(job.get("cancel_requested"))
    except WorkbenchError:
        return True


def _cancel_check(subject_id: str, job_id: str) -> None:
    if _job_cancel_requested(subject_id, job_id):
        raise _VisualCancelled()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _provenance_digest(value: Mapping[str, Any]) -> str:
    return _sha_bytes(
        _canonical_json(
            {key: item for key, item in value.items() if key != "visual_artifact_sha256"}
        )
    )


def _mime_from_bytes(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _decode_image(data: bytes, *, mime: str) -> tuple[int, int]:
    from PIL import Image

    if _mime_from_bytes(data) != mime:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="image mime mismatch")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            width, height = image.size
            if width < 1 or height < 1:
                raise ValueError("empty image")
            return width, height
    except Exception as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID,
            detail="visual input image cannot be decoded",
            cause=exc,
        ) from exc


def _normalise_image(data: bytes, *, long_edge: int = MAX_LONG_EDGE) -> tuple[bytes, str, int, int]:
    """Decode a real image and re-encode it within the long-edge/size limit."""

    from PIL import Image

    mime = _mime_from_bytes(data)
    if mime is None:
        raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED, detail="unsupported image bytes")
    width, height = _decode_image(data, mime=mime)
    if max(width, height) <= long_edge and len(data) <= MAX_INPUT_BYTES and mime == "image/png":
        return data, mime, width, height
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGB")
            if max(image.size) > long_edge:
                image.thumbnail((long_edge, long_edge), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            image.save(output, format="PNG", optimize=True)
            encoded = output.getvalue()
    except Exception as exc:
        raise WorkbenchError(
            WorkbenchCode.DOC_ARTIFACT_INVALID,
            detail="visual input image cannot be normalised",
            cause=exc,
        ) from exc
    if not encoded or len(encoded) > MAX_INPUT_BYTES:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="visual input image is too large")
    out_width, out_height = _decode_image(encoded, mime="image/png")
    if max(out_width, out_height) > long_edge:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="visual input image is too large")
    return encoded, "image/png", out_width, out_height


# ---------------------------------------------------------------------------
# Frozen vision profile identity
# ---------------------------------------------------------------------------


def _load_catalog() -> dict[str, Any]:
    """Read the configured catalog without contacting a provider."""

    from deeptutor.services.config.model_catalog import get_model_catalog_service

    return get_model_catalog_service().load()


def _catalog_services(catalog: Mapping[str, Any], service_name: str) -> list[dict[str, Any]]:
    service = (catalog.get("services") or {}).get(service_name) or {}
    profiles = service.get("profiles") if isinstance(service, Mapping) else None
    return [dict(row) for row in profiles or [] if isinstance(row, Mapping)]


def _fingerprint(service_name: str, profile: Mapping[str, Any], model: Mapping[str, Any]) -> str:
    # Deliberately excludes credentials, header values and any raw URL. The
    # hash still changes when the connection/model identity changes.
    payload = {
        "service": service_name,
        "profile_id": str(profile.get("id") or ""),
        "profile_name": str(profile.get("name") or ""),
        "binding": str(profile.get("binding") or ""),
        "base_url": str(profile.get("base_url") or ""),
        "api_version": str(profile.get("api_version") or ""),
        "headers_digest": _sha_bytes(_canonical_json(profile.get("extra_headers") or {})),
        "output_limit": model.get("output_limit"),
        "model_id": str(model.get("id") or ""),
        "model_name": str(model.get("name") or ""),
        "model": str(model.get("model") or ""),
    }
    return _sha_bytes(_canonical_json(payload))


def _is_local_endpoint(value: Any) -> bool:
    text = str(value or "")
    return text.startswith("http://127.0.0.1") or text.startswith("http://localhost") or text.startswith("http://[::1]")


def _profile_entry(profile: Mapping[str, Any], model: Mapping[str, Any]) -> dict[str, Any]:
    binding = str(profile.get("binding") or "openai")
    model_name = str(model.get("model") or "")
    vision = bool(model_name) and supports_vision(binding, model_name)
    api_key = str(profile.get("api_key") or "")
    base_url = str(profile.get("base_url") or "")
    reason = ""
    if not vision:
        reason = "model_has_no_image_capability"
    elif not api_key and not _is_local_endpoint(base_url):
        reason = "profile_has_no_api_key"
    return {
        "service": "vision",
        "profile_id": str(profile.get("id") or ""),
        "profile_name": str(profile.get("name") or ""),
        "model_id": str(model.get("id") or ""),
        "model_name": str(model.get("name") or model_name),
        "model": model_name,
        "output_limit": model.get("output_limit"),
        "binding": binding,
        "availability": {
            "available": not reason,
            "reason": reason,
        },
        "vision": vision,
        "fingerprint": _fingerprint("vision", profile, model),
    }


def visual_models() -> dict[str, Any]:
    """Public, secret-free list of configured vision profiles/models."""

    try:
        catalog = _load_catalog()
    except Exception as exc:
        logger.warning("Could not read vision model catalog: %s", type(exc).__name__)
        return {
            "available": False,
            "reason": "model_catalog_unavailable",
            "models": [],
            "limits": _visual_limits(),
        }
    models: list[dict[str, Any]] = []
    for profile in _catalog_services(catalog, "vision"):
        for model in profile.get("models") or []:
            if not isinstance(model, Mapping):
                continue
            entry = _profile_entry(profile, model)
            if not entry["profile_id"] or not entry["model_id"] or not entry["model"]:
                continue
            models.append(entry)
    available = [row for row in models if row["availability"]["available"]]
    return {
        "available": bool(available),
        "reason": "" if available else ("vision_model_unavailable" if models else "vision_not_configured"),
        "models": models,
        "limits": _visual_limits(),
    }


def _visual_limits() -> dict[str, Any]:
    return {
        "max_targets": None,
        "max_calls": None,
        "max_output_tokens_per_call": 4096,
        "max_reserved_output_tokens": None,
        "max_timeout_seconds": MAX_TIMEOUT_SECONDS,
        "max_long_edge": MAX_LONG_EDGE,
        "max_input_bytes": MAX_INPUT_BYTES,
        "max_concurrency": MAX_CONCURRENCY,
    }


def _normalise_model_ref(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"profile_id", "model_id", "fingerprint"}:
        raise WorkbenchError(
            WorkbenchCode.INVALID_INPUT, detail="model_ref must bind profile_id/model_id/fingerprint"
        )
    profile_id = value.get("profile_id")
    model_id = value.get("model_id")
    fingerprint = value.get("fingerprint")
    if (
        not isinstance(profile_id, str)
        or not profile_id
        or len(profile_id) > 160
        or not isinstance(model_id, str)
        or not model_id
        or len(model_id) > 160
        or not isinstance(fingerprint, str)
        or _FINGERPRINT_RE.fullmatch(fingerprint) is None
    ):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="model_ref is invalid")
    return {"profile_id": profile_id, "model_id": model_id, "fingerprint": fingerprint}


def resolve_model_ref(value: Any) -> dict[str, Any]:
    """Resolve exactly one configured vision profile/model, never a default.

    The returned dict contains the transient credential needed for this call.
    Callers must never persist it; only the public identity is frozen in job
    metadata and the provenance sidecar.
    """

    ref = _normalise_model_ref(value)
    try:
        catalog = _load_catalog()
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.DOC_PARSER_UNAVAILABLE, cause=exc) from exc
    for profile in _catalog_services(catalog, "vision"):
        if str(profile.get("id") or "") != ref["profile_id"]:
            continue
        for model in profile.get("models") or []:
            if not isinstance(model, Mapping):
                continue
            if str(model.get("id") or "") != ref["model_id"]:
                continue
            entry = _profile_entry(profile, model)
            if ref["fingerprint"] != entry["fingerprint"]:
                raise WorkbenchError(
                    WorkbenchCode.DOC_REVISION_CONFLICT,
                    detail="vision profile/model changed after the request was prepared",
                )
            if not entry["availability"]["available"]:
                raise WorkbenchError(
                    WorkbenchCode.DOC_PARSER_UNAVAILABLE,
                    detail="the frozen vision model is not available with an image capability",
                )
            return {
                "output_limit": model.get("output_limit"),
                "public": {
                    "profile_id": entry["profile_id"],
                    "profile_name": entry["profile_name"],
                    "model_id": entry["model_id"],
                    "model_name": entry["model_name"],
                    "model": entry["model"],
                    "binding": entry["binding"],
                    "fingerprint": entry["fingerprint"],
                },
                "runtime": {
                    "model": entry["model"],
                    "api_key": str(profile.get("api_key") or ""),
                    "base_url": str(profile.get("base_url") or "") or None,
                    "api_version": str(profile.get("api_version") or "") or None,
                    "binding": entry["binding"],
                    "extra_headers": {
                        str(key): str(item)
                        for key, item in (profile.get("extra_headers") or {}).items()
                    }
                    if isinstance(profile.get("extra_headers"), Mapping)
                    else {},
                },
            }
    raise WorkbenchError(
        WorkbenchCode.DOC_PARSER_UNAVAILABLE,
        detail="the frozen vision profile/model no longer exists",
    )


# ---------------------------------------------------------------------------
# Target validation and original-image rendering
# ---------------------------------------------------------------------------


def _targets(value: Any, *, source_suffix: str) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="targets must be an array")
    if not value:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="at least one visual target is required")
    out: list[dict[str, Any]] = []
    pages: set[int] = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, Mapping):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="target must be an object")
        if set(raw) != {"page", "asset_id", "bbox"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="target has unknown fields")
        page = raw.get("page")
        asset_id = raw.get("asset_id")
        bbox = raw.get("bbox")
        if source_suffix == ".pdf":
            if type(page) is not int or page < 1:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="PDF target page must be an integer")
            if page in pages:
                raise WorkbenchError(
                    WorkbenchCode.INVALID_INPUT,
                    detail="one physical page may be requested only once",
                )
            pages.add(page)
        elif source_suffix in _IMAGE_SUFFIXES:
            if page is not None and (type(page) is not int or page != 1):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="image target page must be 1 or null")
            page = 1
            if pages:
                raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="an image has one target")
            pages.add(1)
        else:
            raise WorkbenchError(
                WorkbenchCode.DOC_UNSUPPORTED,
                detail="no reliable original-page renderer is available for this format",
            )
        if asset_id is not None and (
            not isinstance(asset_id, str) or _SAFE_ASSET_RE.fullmatch(asset_id) is None
        ):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="target asset_id is invalid")
        clean_bbox: list[float] | None = None
        if bbox is not None:
            if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="bbox needs four coordinates")
            if any(
                isinstance(item, bool)
                or not isinstance(item, (int, float))
                or not math.isfinite(float(item))
                or not 0.0 <= float(item) <= 1.0
                for item in bbox
            ):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="bbox is outside 0..1")
            x0, y0, x1, y1 = (float(item) for item in bbox)
            if not (x0 < x1 and y0 < y1):
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="bbox is not increasing")
            clean_bbox = [x0, y0, x1, y1]
        out.append(
            {
                "index": index,
                "page": int(page),
                "asset_id": str(asset_id) if asset_id else None,
                "bbox": clean_bbox,
            }
        )
    return out


def _base_document(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    record: Mapping[str, Any],
) -> dict[str, Any]:
    if not isinstance(parse_revision, str) or _PARSE_REVISION_RE.fullmatch(parse_revision) is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid base_parse_revision")
    try:
        document = document_state.read_parse_revision(subject_id, material_id, parse_revision)
    except document_state.DocumentStateError as exc:
        code = (
            WorkbenchCode.DOC_NOT_FOUND
            if exc.code == document_state.NOT_FOUND
            else WorkbenchCode.DOC_ARTIFACT_INVALID
        )
        raise WorkbenchError(code, cause=exc) from exc
    if (
        document["material_id"] != material_id
        or document["source_sha256"] != str(record.get("sha256") or "")
        or document["material_revision"] != str(record.get("revision") or "")
    ):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    return document


def _page_map_for_base(
    subject_id: str,
    material_id: str,
    document: Mapping[str, Any],
    unit: str,
) -> dict[int, str]:
    try:
        status, mapping = document_recognition._read_page_map(
            subject_id, material_id, str(document["parse_revision"]), document, unit=unit
        )
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc) from exc
    if status in {"invalid"}:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="base page map is invalid")
    return mapping


def _physical_page_count(source: Path) -> int:
    import pymupdf

    with pymupdf.open(source) as document:
        return int(document.page_count)


def _region_plan(
    document: Mapping[str, Any],
    page: int,
    bbox: Sequence[float] | None,
) -> dict[str, Any]:
    """Decide whether a region replacement is provable from base block boxes."""

    if bbox is None or (
        float(bbox[0]) == 0.0
        and float(bbox[1]) == 0.0
        and float(bbox[2]) == 1.0
        and float(bbox[3]) == 1.0
    ):
        return {"mode": "page", "replaced_block_ids": []}
    page_blocks = [
        dict(row)
        for row in document.get("blocks") or []
        if isinstance(row, Mapping) and row.get("page") == page
    ]
    if not page_blocks:
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail="the selected region has no locatable base text; request the full page",
        )
    inside: list[str] = []
    x0, y0, x1, y1 = (float(item) for item in bbox)
    for block in page_blocks:
        block_bbox = block.get("bbox")
        if (
            not isinstance(block_bbox, list)
            or len(block_bbox) != 4
            or any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in block_bbox)
        ):
            raise WorkbenchError(
                WorkbenchCode.DOC_UNSUPPORTED,
                detail="base blocks have no deterministic bbox; request the full page",
            )
        bx0, by0, bx1, by1 = (float(item) for item in block_bbox)
        intersects = not (bx1 <= x0 or bx0 >= x1 or by1 <= y0 or by0 >= y1)
        contained = bx0 >= x0 and by0 >= y0 and bx1 <= x1 and by1 <= y1
        if intersects and not contained:
            raise WorkbenchError(
                WorkbenchCode.DOC_UNSUPPORTED,
                detail="the selected region crosses a base block boundary; request the full page",
            )
        if contained:
            inside.append(str(block.get("block_id") or ""))
    if not inside:
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail="the selected region contains no base text; request the full page",
        )
    return {"mode": "region", "replaced_block_ids": [row for row in inside if row]}


def _validate_target_assets(
    subject_id: str,
    material_id: str,
    document: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]],
    *,
    unit: str,
) -> dict[int, str]:
    page_map = _page_map_for_base(subject_id, material_id, document, unit)
    for target in targets:
        asset_id = target.get("asset_id")
        if asset_id is None:
            continue
        if page_map.get(int(target["page"])) != asset_id:
            raise WorkbenchError(
                WorkbenchCode.DOC_ARTIFACT_INVALID,
                detail="target asset does not map to the requested physical page",
            )
    return page_map


def _pdf_page_png(
    source: Path,
    *,
    page: int,
    bbox: Sequence[float] | None,
    long_edge: int = MAX_LONG_EDGE,
) -> tuple[bytes, int, int]:
    import pymupdf

    with pymupdf.open(source) as document:
        if page < 1 or page > document.page_count:
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="page is outside the PDF")
        pdf_page = document.load_page(page - 1)
        rect = pdf_page.rect
        clip = None
        if bbox is not None:
            clip = pymupdf.Rect(
                rect.x0 + float(bbox[0]) * rect.width,
                rect.y0 + float(bbox[1]) * rect.height,
                rect.x0 + float(bbox[2]) * rect.width,
                rect.y0 + float(bbox[3]) * rect.height,
            )
            if clip.width < 8 or clip.height < 8:
                raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="bbox is too small")
        scale = 2.0
        longest = max((clip or rect).width, (clip or rect).height)
        if longest * scale > long_edge:
            scale = max(0.2, long_edge / longest)
        pixmap = pdf_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
        data = pixmap.tobytes("png")
    encoded, _mime, width, height = _normalise_image(data, long_edge=long_edge)
    return encoded, width, height


def _image_page_png(
    source: Path,
    *,
    bbox: Sequence[float] | None,
) -> tuple[bytes, int, int]:
    if source.is_symlink() or not source.is_file():
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    data = source.read_bytes()
    if len(data) > MAX_INPUT_BYTES:
        # Re-encode below; the source itself is allowed to be larger only when
        # it can be brought under the bounded visual-input limit.
        pass
    mime = _mime_from_bytes(data)
    if mime is None:
        raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED, detail="material image is not decodable")
    _decode_image(data, mime=mime)
    if bbox is not None:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            box = (
                int(float(bbox[0]) * width),
                int(float(bbox[1]) * height),
                int(float(bbox[2]) * width),
                int(float(bbox[3]) * height),
            )
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="bbox is too small")
            cropped = image.crop(box)
            if cropped.mode not in ("RGB", "RGBA"):
                cropped = cropped.convert("RGB")
            output = io.BytesIO()
            cropped.save(output, format="PNG", optimize=True)
            data = output.getvalue()
    encoded, _mime, width, height = _normalise_image(data)
    return encoded, width, height


def _normalised_bbox(value: Any, *, padding: float = 0.0) -> list[float]:
    if value is None:
        value = [0.0, 0.0, 1.0, 1.0]
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)) for item in value)
    ):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="区域 bbox 必须是四个有限数")
    if isinstance(padding, bool) or not isinstance(padding, (int, float)) or not math.isfinite(float(padding)) or not 0.0 <= float(padding) <= 0.25:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="padding 必须在 0..0.25 之间")
    x0, y0, x1, y1 = (float(item) for item in value)
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="区域 bbox 必须满足 0<=x0<x1<=1 且 0<=y0<y1<=1")
    pad = float(padding)
    return [max(0.0, x0 - pad), max(0.0, y0 - pad), min(1.0, x1 + pad), min(1.0, y1 + pad)]


def _image_size(data: bytes) -> tuple[int, int]:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        return int(image.width), int(image.height)


def _crop_image(data: bytes, bbox: Sequence[float]) -> tuple[bytes, tuple[int, int, int, int]]:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        width, height = image.size
        left = max(0, min(width - 1, int(round(float(bbox[0]) * width))))
        top = max(0, min(height - 1, int(round(float(bbox[1]) * height))))
        right = max(left + 1, min(width, int(round(float(bbox[2]) * width))))
        bottom = max(top + 1, min(height, int(round(float(bbox[3]) * height))))
        if right - left < 4 or bottom - top < 4:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="裁切区域小于 4x4 像素")
        cropped = image.crop((left, top, right, bottom))
        if cropped.mode not in ("RGB", "RGBA"):
            cropped = cropped.convert("RGB")
        output = io.BytesIO()
        cropped.save(output, format="PNG", optimize=True)
        encoded = output.getvalue()
    return encoded, (left, top, right, bottom)


def _evidence_source_ref(source_ref: Mapping[str, Any] | None, *, page: int | None, slide_id: str | None) -> dict:
    ref = dict(source_ref or {})
    out = {
        "material_id": str(ref.get("material_id") or ""),
        "source_sha256": str(ref.get("source_sha256") or ""),
        "material_revision": str(ref.get("material_revision") or ""),
        "physical_number": page,
        "unit_kind": "slide" if slide_id else "page",
    }
    if ref.get("unit_id"):
        out["unit_id"] = str(ref["unit_id"])
    if type(ref.get("slide_order")) is int:
        out["slide_order"] = ref["slide_order"]
    if slide_id:
        out["slide_id"] = str(slide_id)
    return out


def render_region_evidence(
    source: Path,
    *,
    source_ref: Mapping[str, Any] | None = None,
    page: int | None = None,
    slide_id: str | None = None,
    bbox: Sequence[float] | None = None,
    padding: float = 0.0,
    role: str = "region",
    include_full_context: bool = False,
) -> dict[str, Any]:
    """Render a real PDF/PPTX region and return auditable pixel evidence.

    PDF uses a native page clip. PPTX uses the existing sandboxed whole-slide
    render and crops the returned bitmap; it never labels a whole slide as a
    local crop. The returned dict contains private image bytes for the caller;
    ``public_region_evidence`` removes them before API projection.
    """
    source = Path(source)
    if source.is_symlink() or not source.is_file():
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    suffix = source.suffix.lower()
    source_sha = _sha_bytes(source.read_bytes())
    declared_sha = str((source_ref or {}).get("source_sha256") or "")
    if declared_sha and declared_sha != source_sha:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    declared_page = (source_ref or {}).get("physical_number")
    if declared_page is not None and page is not None and declared_page != page:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="原件页码与裁切请求不一致")
    requested = _normalised_bbox(bbox, padding=0.0)
    actual = _normalised_bbox(bbox, padding=padding)
    if suffix == ".pdf":
        import pymupdf
        with pymupdf.open(source) as document:
            if page is None or type(page) is not int or page < 1 or page > document.page_count:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="PDF 页码无效")
            pdf_page = document.load_page(page - 1)
            rect = pdf_page.rect
            rotation = int(pdf_page.rotation)
            full_scale = min(2.0, MAX_LONG_EDGE / max(1.0, rect.width, rect.height))
            full_pix = pdf_page.get_pixmap(matrix=pymupdf.Matrix(full_scale, full_scale), alpha=False)
            full_bytes = full_pix.tobytes("png")
            clip = pymupdf.Rect(
                rect.x0 + actual[0] * rect.width,
                rect.y0 + actual[1] * rect.height,
                rect.x0 + actual[2] * rect.width,
                rect.y0 + actual[3] * rect.height,
            )
            longest = max(clip.width, clip.height)
            scale = min(4.0, MAX_LONG_EDGE / max(1.0, longest))
            pix = pdf_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
            crop_bytes = pix.tobytes("png")
            crop_width, crop_height = pix.width, pix.height
            if crop_width < 4 or crop_height < 4:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="裁切区域小于 4x4 像素")
            full_width, full_height = full_pix.width, full_pix.height
            actual = [
                max(0.0, (pix.x / scale - rect.x0) / rect.width),
                max(0.0, (pix.y / scale - rect.y0) / rect.height),
                min(1.0, ((pix.x + pix.width) / scale - rect.x0) / rect.width),
                min(1.0, ((pix.y + pix.height) / scale - rect.y0) / rect.height),
            ]
            transform = {
                "kind": "pdf_page_clip",
                "page_rotation": rotation,
                "page_rect": [rect.x0, rect.y0, rect.x1, rect.y1],
                "cropbox": list(pdf_page.cropbox),
                "rotation_matrix": list(pdf_page.rotation_matrix),
                "coordinate_frame": "displayed_page_normalized",
                "raster_origin": [pix.x, pix.y],
                "crop_scale": scale,
                "crop_pixels": [0, 0, crop_width, crop_height],
                "full_scale": full_scale,
                "full_pixels": [full_width, full_height],
            }
            renderer = f"pymupdf-{getattr(pymupdf, '__version__', 'unknown')}"
    elif suffix == ".pptx":
        from deeptutor.services.parsing import pptx_page_preview
        from deeptutor.subjects.document_pair_sources import pptx_slide_structure
        source_sha = _sha_bytes(source.read_bytes())
        try:
            with tempfile.TemporaryDirectory(prefix="dq02-crop-") as temp:
                result = pptx_page_preview.render_slides(
                    source, expected_sha256=source_sha, output_root=Path(temp),
                )
        except pptx_page_preview.PptxPreviewError as exc:
            raise WorkbenchError(
                WorkbenchCode.DOC_PARSER_UNAVAILABLE if exc.code == "sandbox_unavailable"
                else WorkbenchCode.DOC_ARTIFACT_INVALID,
                detail=f"PPTX 区域渲染不可用：{exc.code}", cause=exc,
            ) from exc
        slides = list(result.get("slides") or [])
        slide_ids = list(result.get("slide_ids") or [])
        structure = pptx_slide_structure(source)
        if slide_id is None:
            if page is None or type(page) is not int or page < 1 or page > len(slides):
                raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="PPTX 页码无效")
            index = page - 1
        else:
            if slide_id not in slide_ids:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="PPTX slide_id 不存在")
            index = slide_ids.index(slide_id)
            if page is not None and page != index + 1:
                raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="幻灯片身份与顺序不一致")
            page = index + 1
        if index < 0 or index >= len(slides) or not slides[index]:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="PPTX 页没有可信渲染像素")
        full_bytes = slides[index]
        full_width, full_height = _image_size(full_bytes)
        crop_bytes, pixels = _crop_image(full_bytes, actual)
        left, top, right, bottom = pixels
        actual = [left / full_width, top / full_height, right / full_width, bottom / full_height]
        hidden = bool((structure[index] if index < len(structure) else {}).get("hidden"))
        transform = {
            "kind": "pptx_full_slide_crop",
            "slide_order": index + 1,
            "slide_hidden": hidden,
            "crop_pixels": [left, top, right, bottom],
            "full_pixels": [full_width, full_height],
            "scale": 1.0,
            "renderer": str(result.get("renderer") or "libreoffice-sandboxed-v2"),
            "order_verified": bool(result.get("order_verified")),
        }
        renderer = str(result.get("renderer") or "libreoffice-sandboxed-v2")
        slide_id = slide_ids[index]
    elif suffix in _IMAGE_SUFFIXES:
        if page != 1 or slide_id:
            raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="图片仅有一页")
        from PIL import __version__ as pillow_version
        full_bytes, full_width, full_height = _image_page_png(source, bbox=None)
        crop_bytes, (left, top, right, bottom) = _crop_image(full_bytes, actual)
        actual = [left / full_width, top / full_height, right / full_width, bottom / full_height]
        renderer = f"pillow-{pillow_version}"
        transform = {"kind": "image_crop", "crop_pixels": [left, top, right, bottom],
                     "full_pixels": [full_width, full_height]}
    else:
        raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED, detail="该格式没有可验证的区域裁切器")
    if len(crop_bytes) > MAX_INPUT_BYTES or len(full_bytes) > MAX_INPUT_BYTES:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="区域图像超过允许大小")
    if _sha_bytes(source.read_bytes()) != source_sha:
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    if role not in {"region", "full_page", "suggested_region"}:
        raise WorkbenchError(WorkbenchCode.DOCUMENT_QUALITY_PLAN_INVALID, detail="区域图像 role 无效")
    evidence = {
        "schema_version": 1,
        "image_id": "img_" + _sha_bytes(
            _canonical_json({
                "source_ref": source_ref or {}, "page": page, "slide_id": slide_id,
                "requested": requested, "actual": actual, "crop_hash": _sha_bytes(crop_bytes),
                "role": role,
            })
        )[:24],
        "role": "full_page" if role == "full_page" or (requested == [0.0, 0.0, 1.0, 1.0]) else role,
        "source_ref": _evidence_source_ref({**dict(source_ref or {}), "source_sha256": source_sha}, page=page, slide_id=slide_id),
        "source_sha256": str((source_ref or {}).get("source_sha256") or source_sha),
        "render_tool_version": renderer,
        "original_page": page,
        "slide_id": slide_id,
        "full_image_hash": _sha_bytes(full_bytes),
        "requested_bbox": requested,
        "actual_bbox": actual,
        "padding": float(padding),
        "pixel_dimensions": {"width": _image_size(crop_bytes)[0], "height": _image_size(crop_bytes)[1]},
        "transform": transform,
        "crop_hash": _sha_bytes(crop_bytes),
        "image_bytes": crop_bytes,
        "full_image_bytes": full_bytes if include_full_context else None,
    }
    return evidence


def public_region_evidence(evidence: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in evidence.items() if key not in {"image_bytes", "full_image_bytes"}}


def _render_targets(
    source: Path,
    targets: Sequence[Mapping[str, Any]],
    *,
    source_suffix: str,
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for target in targets:
        evidence = None
        if source_suffix == ".pdf":
            data, width, height = _pdf_page_png(
                source, page=int(target["page"]), bbox=target.get("bbox")
            )
        elif source_suffix == ".pptx":
            pixels = visual_regions.render(source, target)
            if not pixels:
                prepared.append({**target, "diagnostic_code": "no_trusted_pixels"})
                continue
            data, _, width, height = _normalise_image(pixels)
        elif source_suffix in _IMAGE_SUFFIXES:
            data, width, height = _image_page_png(source, bbox=target.get("bbox"))
        else:
            raise WorkbenchError(
                WorkbenchCode.DOC_UNSUPPORTED,
                detail="no reliable original-page renderer is available for this format",
            )
        prepared.append(
            {
                **dict(target),
                "image_bytes": data,
                "mime_type": "image/png",
                "width": width,
                "height": height,
                "input_sha256": _sha_bytes(data),
            }
        )
    return prepared


# ---------------------------------------------------------------------------
def _render_automatic_target(source, target):
    # A verified embedded picture identifies its own rectangle, not the slide margins.
    if (target.get("render_source") == "embedded_slide_picture" and target.get("reason") == "image_only"
            and target.get("bbox") != [0, 0, 1, 1]):
        try:
            evidence = render_region_evidence(source, source_ref={"source_sha256": target["source_sha256"]},
                                              page=target["page"], role="full_page")
        except WorkbenchError as exc:
            target = {**target, "render_detail": str(exc.detail or exc.code.value)[:240]}
        else:
            data, _, width, height = _normalise_image(evidence["image_bytes"])
            return [{**target, "bbox": None, "render_source": "original_slide", "image_bytes": data,
                     "mime_type": "image/png", "width": width, "height": height, "input_sha256": _sha_bytes(data)}]
    if target.get("render_source") == "original_slide":
        evidence = render_region_evidence(source, source_ref={"source_sha256": target["source_sha256"]},
                                          page=target["page"], role="full_page")
        data, _, width, height = _normalise_image(evidence["image_bytes"])
        return [{**target, "image_bytes": data, "mime_type": "image/png", "width": width,
                 "height": height, "input_sha256": _sha_bytes(data)}]
    return _render_targets(source, [target], source_suffix=source.suffix.lower())


# One bounded wire attempt and its usage ledger
# ---------------------------------------------------------------------------


VISUAL_SYSTEM_PROMPT = (
    "You are a strict document-transcription engine. Transcribe only the visible "
    "content of the supplied page or region in natural reading order. Do not solve "
    "problems, explain, summarize, complete missing conditions, or infer content "
    "from general knowledge. Preserve mathematical symbols and LaTeX exactly as "
    "visible; never replace a symbol with a more familiar or fluent one. Preserve "
    "lists, tables and formulas as Markdown. If something cannot be read, write "
    "[UNREADABLE] for that part rather than guessing. Output only the transcript, "
    "with no preamble and no code fence."
)


def _visual_prompt(page: int, bbox: Sequence[float] | None) -> str:
    region = (
        "full page"
        if bbox is None
        else "normalized region [x0,y0,x1,y1]=[" + ",".join(f"{float(v):.6f}" for v in bbox) + "]"
    )
    return (
        f"DOC-VISUAL-TRANSCRIPT page={page} region={region}\n"
        "Transcribe the supplied original image. Output only the page/region content."
    )


def _int_token(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _nested_int(value: Any, *keys: str) -> int | None:
    current = value
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return _int_token(current)


def _usage_from_response(response: Any) -> dict[str, Any]:
    raw = getattr(response, "raw_response", None)
    raw_usage = raw.get("usage") if isinstance(raw, Mapping) else None
    if not isinstance(raw_usage, Mapping):
        # The OpenAI-compatible provider returns its normalized usage dict
        # without retaining the full SDK payload. Treat the model's default
        # all-zero placeholder as "unknown", never as a reported zero charge.
        candidate_usage = getattr(response, "usage", None)
        if isinstance(candidate_usage, Mapping) and any(
            _int_token(candidate_usage.get(key)) not in {None, 0}
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens")
        ):
            raw_usage = candidate_usage
    if not isinstance(raw_usage, Mapping):
        return {
            "actual_input_tokens": None,
            "actual_output_tokens": None,
            "actual_reasoning_tokens": None,
            "actual_cached_input_tokens": None,
            "usage_source": "unavailable",
            "usage_complete": False,
            "reasoning_included_in_output": True,
            "cache_hit": False,
        }
    prompt = _int_token(raw_usage.get("prompt_tokens", raw_usage.get("input_tokens")))
    completion = _int_token(
        raw_usage.get("completion_tokens", raw_usage.get("output_tokens"))
    )
    reasoning = _nested_int(raw_usage, "completion_tokens_details", "reasoning_tokens")
    if reasoning is None:
        reasoning = _int_token(raw_usage.get("reasoning_tokens"))
    cached = _nested_int(raw_usage, "prompt_tokens_details", "cached_tokens")
    if cached is None:
        cached = _int_token(raw_usage.get("prompt_cache_hit_tokens"))
    if cached is None:
        cached = _int_token(raw_usage.get("cache_read_input_tokens"))
    cache_hit = bool(cached is not None and cached > 0)
    known = prompt is not None or completion is not None or reasoning is not None or cached is not None
    return {
        "actual_input_tokens": prompt,
        "actual_output_tokens": completion,
        "actual_reasoning_tokens": reasoning,
        "actual_cached_input_tokens": cached,
        "usage_source": "provider_reported" if known else "unavailable",
        "usage_complete": prompt is not None and completion is not None,
        "reasoning_included_in_output": True,
        "cache_hit": cache_hit,
    }


def _clean_transcript(text: Any) -> str:
    value = str(text or "").strip()
    if value.startswith("```") and value.endswith("```"):
        first_newline = value.find("\n")
        if first_newline != -1:
            value = value[first_newline + 1 : -3].strip()
    if value == "[UNREADABLE]":
        return ""
    return value


def _usage_summary(attempts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    started = [row for row in attempts if isinstance(row, Mapping) and row.get("request_started")]
    known_input = 0
    known_output = 0
    known_reasoning = 0
    known_cached = 0
    input_known = 0
    output_known = 0
    missing = 0
    reasoning_known = 0
    cached_known = 0
    cache_hits = 0
    for row in started:
        input_value = _int_token(row.get("actual_input_tokens"))
        output_value = _int_token(row.get("actual_output_tokens"))
        reasoning_value = _int_token(row.get("actual_reasoning_tokens"))
        cached_value = _int_token(row.get("actual_cached_input_tokens"))
        if input_value is None or output_value is None:
            missing += 1
        if input_value is not None:
            known_input += input_value
            input_known += 1
        if output_value is not None:
            known_output += output_value
            output_known += 1
        if reasoning_value is not None:
            known_reasoning += reasoning_value
            reasoning_known += 1
        if cached_value is not None:
            known_cached += cached_value
            cached_known += 1
        if row.get("cache_hit") is True:
            cache_hits += 1
    complete = missing == 0
    sources = {str(row.get("usage_source") or "unavailable") for row in started}
    usage_source = (next(iter(sources)) if len(sources) == 1
                    else "unavailable" if "unavailable" in sources else "provider_reported")
    return {
        "usage_source": usage_source,
        "model_calls": len(started),
        "cache_hits": cache_hits,
        "actual_input_tokens": known_input if input_known else None,
        "actual_output_tokens": known_output if output_known else None,
        "actual_total_tokens": (known_input + known_output) if complete else None,
        "actual_reasoning_tokens": known_reasoning if reasoning_known else None,
        "actual_cached_input_tokens": known_cached if cached_known else None,
        "known_input_tokens": known_input,
        "known_output_tokens": known_output,
        "missing_usage_calls": missing,
        "usage_complete": complete,
        "reserved_output_tokens": sum(
            int(row.get("reserved_output_tokens") or 0) for row in started
        ),
    }


def _attempt_id(job_id: str, index: int) -> str:
    return "att_" + _sha_bytes(f"visual-attempt\0{job_id}\0{index}".encode())[:24]


def _persist_attempt(
    subject_id: str,
    job_id: str,
    attempt: Mapping[str, Any],
) -> dict[str, Any]:
    def _mutate(row: dict[str, Any]) -> dict[str, Any]:
        meta = dict(row.get("metadata") or {})
        attempts = [dict(item) for item in meta.get("attempts") or [] if isinstance(item, Mapping)]
        while len(attempts) <= int(attempt["target_index"]):
            attempts.append({})
        attempts[int(attempt["target_index"])] = dict(attempt)
        meta["attempts"] = attempts
        meta["usage"] = _usage_summary(attempts)
        return {**row, "metadata": meta}

    return workbench_jobs.update_job(subject_id, job_id, mutate=_mutate)


async def _call_vision(
    *,
    runtime: Mapping[str, Any],
    image_bytes: bytes,
    page: int,
    bbox: Sequence[float] | None,
    max_tokens: int,
    prompt_override: str | None = None,
    system_prompt_override: str | None = None,
    preserve_raw: bool = False,
    on_wire_send=None,
) -> dict[str, Any]:
    """One request means one wire attempt; the caller records the attempt."""

    kwargs: dict[str, Any] = {
        "prompt": prompt_override if prompt_override is not None else _visual_prompt(page, bbox),
        "system_prompt": system_prompt_override if system_prompt_override is not None else VISUAL_SYSTEM_PROMPT,
        "model": runtime["model"],
        # Empty is a valid key for a local endpoint. None asks the factory to
        # resolve the global default, which could select another connection.
        "api_key": str(runtime.get("api_key") or ""),
        "base_url": runtime.get("base_url"),
        "api_version": runtime.get("api_version"),
        "binding": runtime.get("binding"),
        "messages": None,
        "max_retries": 0,
        "strict_image_attempt": True,
        "reasoning_effort": "none",
        "max_tokens": int(max_tokens),
        "image_data": base64.b64encode(image_bytes).decode("ascii"),
        "image_mime_type": "image/png",
        "image_filename": f"page-{page:04d}.png",
    }
    if on_wire_send is not None:
        kwargs["on_wire_send"] = on_wire_send
    if runtime.get("extra_headers"):
        kwargs["extra_headers"] = dict(runtime["extra_headers"])
    response = await asyncio.wait_for(
        factory.complete_response(**kwargs), timeout=VISUAL_TIMEOUT_SECONDS
    )
    usage = _usage_from_response(response)
    return {
        "text": (getattr(response, "content", "") if preserve_raw
                 else _clean_transcript(getattr(response, "content", ""))),
        "finish_reason": (
            str(getattr(response, "finish_reason", "") or "")[:100] or None
        ),
        "truncated": finish_was_truncated(str(getattr(response, "finish_reason", "") or "")),
        **usage,
    }


# ---------------------------------------------------------------------------
# Job creation and worker lifecycle
# ---------------------------------------------------------------------------


def _validate_budget(
    *,
    target_count: int,
    max_calls: Any,
    max_output_tokens_per_call: Any,
    max_reserved_output_tokens: Any,
) -> dict[str, int]:
    if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="max_calls must be positive")
    if (
        isinstance(max_output_tokens_per_call, bool)
        or not isinstance(max_output_tokens_per_call, int)
        or not 1 <= max_output_tokens_per_call <= 4096
    ):
        raise WorkbenchError(
            WorkbenchCode.DOC_LIMIT_EXCEEDED,
            detail="max_output_tokens_per_call is outside 1..4096",
        )
    if (
        isinstance(max_reserved_output_tokens, bool)
        or not isinstance(max_reserved_output_tokens, int)
        or max_reserved_output_tokens < 1
    ):
        raise WorkbenchError(
            WorkbenchCode.DOC_LIMIT_EXCEEDED,
            detail="max_reserved_output_tokens must be positive",
        )
    return {
        "max_calls": max_calls,
        "max_output_tokens_per_call": max_output_tokens_per_call,
        "max_reserved_output_tokens": max_reserved_output_tokens,
        "timeout_seconds": VISUAL_TIMEOUT_SECONDS,
        "max_concurrency": 1,
    }


def _visual_batches_root(subject_id: str, job_id: str) -> Path:
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / WORK_DIR / str(job_id) / "batches")


def _read_visual_targets(subject_id: str, job_id: str, metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    descriptor = metadata.get("target_batches")
    if not descriptor:
        ref = _visual_batches_root(subject_id, job_id) / "targets.ref.json"
        text = json_store._read_text(ref)
        if text is not None:
            descriptor = json_store._strict_loads(text, source=ref)
    if isinstance(descriptor, Mapping):
        return [
            dict(row)
            for row in study_batches.read_rows(_visual_batches_root(subject_id, job_id), descriptor)
        ]
    return [dict(row) for row in metadata.get("target_plan") or [] if isinstance(row, Mapping)]


def _read_visual_results(subject_id: str, job_id: str, metadata: Mapping[str, Any]) -> list[dict[str, Any]]:
    metadata = _checkpoint_meta(subject_id, job_id, metadata)
    descriptor = metadata.get("results_batches")
    if isinstance(descriptor, Mapping):
        return [
            dict(row)
            for row in study_batches.read_rows(_visual_batches_root(subject_id, job_id), descriptor)
        ]
    return [dict(row) for row in metadata.get("results") or [] if isinstance(row, Mapping)]


def _freeze_visual_targets(
    subject_id: str, job_id: str, target_plan: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    descriptor = study_batches.write_rows(
        _visual_batches_root(subject_id, job_id),
        [{**dict(row)} for row in target_plan],
    )
    json_store.atomic_write_object(_visual_batches_root(subject_id, job_id) / "targets.ref.json", descriptor)
    return descriptor


def _checkpoint_meta(subject_id, job_id, metadata):
    path = _visual_batches_root(subject_id, job_id) / "state.pending"
    text = json_store._read_text(path)
    if text is None:
        return metadata
    value = json_store._strict_loads(text, source=path)
    if not isinstance(value, dict):
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    return {**metadata, **value}


def _visual_history(subject_id, metadata):
    """Read successful ancestors in order, without starting any new work."""
    chain, seen = [], set()
    prior_id = (metadata.get("selection") or {}).get("prior_job_id")
    while prior_id:
        if prior_id in seen:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="cyclic repair history")
        seen.add(prior_id)
        prior = workbench_jobs.read_job(subject_id, prior_id)
        meta = _checkpoint_meta(subject_id, prior_id, prior.get("metadata") or {})
        if prior.get("kind") != VISUAL_KIND or any(meta.get(key) != metadata.get(key) for key in (
            "material_id", "expected_source_sha256", "expected_material_revision",
            "expected_effective_text_signature", "base_parse_revision", "model_ref",
        )):
            raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED, detail="repair history identity changed")
        if prior.get("status") in {"queued", "running"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原任务仍在处理")
        chain.append((prior_id, meta))
        prior_id = (meta.get("selection") or {}).get("prior_job_id")
    plans, results, attempts = {}, {}, []
    for prior_id, meta in reversed(chain):
        for row in _read_visual_targets(subject_id, prior_id, meta):
            plans[int(row["page"])] = row
        for row in _read_visual_results(subject_id, prior_id, meta):
            if row.get("status") == "success":
                results[int(row["page"])] = row
        descriptor = meta.get("attempt_batches")
        attempts.extend(list(study_batches.read_rows(_visual_batches_root(subject_id, prior_id), descriptor))
                        if descriptor else meta.get("attempts") or [])
    return plans, results, attempts


def _selection_targets(
    subject_id: str,
    material_id: str,
    *,
    selection: Mapping[str, Any],
    base: Mapping[str, Any],
    source_suffix: str,
) -> tuple[list[dict[str, Any]], str]:
    mode = str(selection["mode"])
    if mode == "all_problems":
        quality_targets = []
        if source_suffix.lower() == ".pdf":
            try:
                from deeptutor.subjects import document_quality_routing, material_catalog
                record = material_catalog.find_material(subject_id, material_id)[0]
                quality_targets, _unresolved = document_quality_routing.single_file_repair_targets(
                    subject_id, material_id, base, record, source_suffix=source_suffix,
                )
            except Exception:
                quality_targets = []
        import inspect
        function = repair_plan.all_problem_targets
        if "quality_targets" in inspect.signature(function).parameters:
            targets = function(base, source_suffix=source_suffix, quality_targets=quality_targets)
        else:
            targets = function(base, source_suffix=source_suffix)
        targets = [{key: row.get(key) for key in ("page", "asset_id", "bbox")}
                   for row in targets if isinstance(row, Mapping)]
        quality_sig = repair_plan.quality_signature(
            (base.get("coverage") or {}).get("units") or []
        )
        if not targets:
            raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES)
        return targets, quality_sig
    if mode == "failed":
        prior_id = str(selection["prior_job_id"])
        prior = workbench_jobs.read_job(subject_id, prior_id)
        prior_meta = prior.get("metadata") if isinstance(prior.get("metadata"), dict) else {}
        if prior.get("kind") != VISUAL_KIND or str(prior_meta.get("material_id") or "") != material_id:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="prior_job_id 不是该材料的视觉任务")
        if prior.get("status") in {"queued", "running"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="原任务仍在处理")
        if (
            str(prior_meta.get("base_parse_revision") or "") != str(base.get("parse_revision") or "")
            or str(prior_meta.get("expected_source_sha256") or "")
            != str(base.get("source_sha256") or "")
            or str(prior_meta.get("expected_material_revision") or "")
            != str(base.get("material_revision") or "")
        ):
            raise WorkbenchError(
                WorkbenchCode.DOC_SOURCE_CHANGED,
                detail="原任务来源或基准文本已变化，不能把失败页扩大到新来源。",
            )
        prior_targets = _read_visual_targets(subject_id, prior_id, prior_meta)
        prior_results = _read_visual_results(subject_id, prior_id, prior_meta)
        if prior_meta.get("regional_review"):
            attempts = ledger_attempts(subject_id, prior_id, prior_meta)
            by_id = {r["target_id"]: r for r in prior_results}
            targets = []
            for i, row in enumerate(prior_targets):
                result = by_id.get(row["target_id"], {})
                if result.get("status") in {"success", "partial", "unsupported", "unknown"}:
                    continue
                if any(k.startswith(_attempt_id(prior_id, i) + "-") and a["status"] in {"sent", "unknown", "succeeded"}
                       for k, a in attempts.items()):
                    continue
                targets.append({"page": row["page"], "asset_id": None, "bbox": None if source_suffix == ".pptx" else row["bbox"],
                                **({"occurrence_id": row["occurrence_id"]} if source_suffix == ".pptx" else {"region_only": True})})
            if not targets:
                raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="没有可以安全重试的区域。已发送但结果未知的请求不会自动重发。")
            return targets, prior_meta["quality_signature"]
        targets = repair_plan.failed_targets(prior_meta, prior_results, targets=prior_targets)
        if not targets:
            # A job interrupted before any target was attempted still has all
            # frozen targets explicitly unprocessed.
            targets = [
                dict(row)
                for row in prior_targets
                if not prior_results or row.get("page") not in {
                    int(item["page"]) for item in prior_results if isinstance(item, Mapping)
                }
            ]
        targets = [
            {"page": int(row["page"]), "asset_id": row.get("asset_id"), "bbox": row.get("bbox")}
            for row in targets
        ]
        if not targets:
            raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES, detail="原任务没有失败或未处理页。")
        quality_sig = repair_plan.quality_signature(
            (base.get("coverage") or {}).get("units") or []
        )
        return targets, quality_sig
    quality_sig = repair_plan.quality_signature((base.get("coverage") or {}).get("units") or [])
    return [dict(row) for row in selection["targets"]], quality_sig


def _legacy_visual_budget(
    *,
    max_calls: int | None,
    max_output_tokens_per_call: int | None,
    max_reserved_output_tokens: int | None,
) -> dict[str, Any] | None:
    if max_calls is None and max_output_tokens_per_call is None and max_reserved_output_tokens is None:
        return None
    calls = 8 if max_calls is None else max_calls
    single = 3072 if max_output_tokens_per_call is None else max_output_tokens_per_call
    reserved = calls * single if max_reserved_output_tokens is None else max_reserved_output_tokens
    _validate_budget(target_count=0, max_calls=calls, max_output_tokens_per_call=single, max_reserved_output_tokens=reserved)
    return {
        "version": 2,
        "mode": "limited",
        "max_wire_calls": calls,
        "max_input_tokens": calls * 4096,
        "max_output_tokens": reserved,
        "max_single_output": single,
        "max_concurrency": 1,
        "deadline_at": None,
    }


def create_visual_job(
    subject_id: str,
    material_id: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_effective_text_signature: str,
    base_parse_revision: str,
    model_ref: Mapping[str, Any],
    targets: Sequence[Mapping[str, Any]] | None = None,
    selection: Mapping[str, Any] | None = None,
    force: bool = False,
    budget: Mapping[str, Any] | None = None,
    budget_ledger_id: str | None = None,
    auto_repair_parent_job_id: str | None = None,
    request_digest_override: str | None = None,
    max_calls: int | None = None,
    max_output_tokens_per_call: int | None = None,
    max_reserved_output_tokens: int | None = None,
    background_tasks: Any = None,
    retry_of: str | None = None,
    attempt: int = 1,
) -> dict:
    """Create a visual repair job without asserting every target fits one call."""

    request_id = require_uuid4(request_id)
    expected_material_revision = require_revision(
        expected_material_revision, what="expected_material_revision"
    )
    expected_effective_text_signature = require_revision(
        expected_effective_text_signature, what="expected_effective_text_signature"
    )
    if base_parse_revision != "material" and (not isinstance(base_parse_revision, str) or _PARSE_REVISION_RE.fullmatch(
        base_parse_revision
    ) is None):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid base_parse_revision")
    clean_force = repair_plan.force_value(force)
    clean_selection = repair_plan.normalize_selection(selection, legacy_targets=targets)
    # Idempotency lookup is intentionally before any default/config re-read.
    clean_ref = _normalise_model_ref(model_ref)
    digest = document_recognition._request_digest("document_visual_request_v3", {
        "material_id": material_id, "material_revision": expected_material_revision,
        "effective_text_signature": expected_effective_text_signature,
        "base_parse_revision": base_parse_revision, "model_ref": clean_ref,
        "selection": clean_selection, "force": clean_force, "budget": budget,
        "legacy_budget": [max_calls, max_output_tokens_per_call, max_reserved_output_tokens],
        "retry_of": retry_of,
    })
    digest = request_digest_override or digest
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True}
    record = document_recognition._record(subject_id, material_id)
    suffix = Path(str(record.get("filename") or "")).suffix.lower()
    if suffix not in {".pdf", ".pptx", *_IMAGE_SUFFIXES}:
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail="此文件格式不支持视觉补读。请选择 PDF、PPTX 或受支持的图片。",
        )
    if str(record.get("revision") or "") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    source = document_recognition._verify_source(subject_id, record)
    if base_parse_revision == "material":
        from deeptutor.subjects import material_reader
        work_root = store.subject_dir(subject_id) / WORK_DIR
        json_store.make_directory(work_root)
        with tempfile.TemporaryDirectory(dir=work_root) as temp:
            base = document_state.pinned_revision(subject_id, record) or document_recognition._legacy_baseline_document(
                subject_id, record, material_reader.source_blocks(subject_id, material_id), Path(temp),
                allow_local_pptx=suffix == ".pptx")
        base_parse_revision = base["parse_revision"]
    else:
        if suffix == ".pptx" and not visual_regions.catalog_for(subject_id, record, base_parse_revision):
            if not visual_regions.inventory(subject_id, record, {}, source, base_parse_revision):
                raise WorkbenchError(WorkbenchCode.DOC_UNSUPPORTED, detail="此版本没有可定位的公式或图片页。")
        base = _base_document(subject_id, material_id, base_parse_revision, record)
    quality_sig = repair_plan.quality_signature((base.get("coverage") or {}).get("units") or [])
    regional = suffix == ".pptx"
    target_plan = []
    base_page_map = {}
    if regional:
        plan = visual_regions.inventory(subject_id, record, base, source, base_parse_revision)
        if clean_selection["mode"] == "failed":
            raw_targets, quality_sig = _selection_targets(subject_id, material_id, selection=clean_selection, base=base, source_suffix=suffix)
            target_plan = visual_regions.select(plan, {"mode": "selected", "targets": raw_targets})
        else:
            if clean_selection["mode"] == "selected":
                visual_regions.add_requested_slides(plan, source, record["sha256"], clean_selection["targets"])
            target_plan = visual_regions.select(plan, clean_selection)
    else:
        raw_targets, quality_sig = _selection_targets(
            subject_id, material_id, selection=clean_selection, base=base, source_suffix=suffix)
        pages = [t.get("page") for t in raw_targets]
        regional = suffix == ".pdf" and any(t.get("bbox") for t in raw_targets) and (
            any(t.get("region_only") for t in raw_targets) or len(set(pages)) < len(pages))
        if regional and any(not t.get("bbox") for t in raw_targets):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="请选择独立区域，整页请另行核对。")
        if regional:
            clean_targets = [_targets([{k:v for k,v in row.items() if k != "region_only"}], source_suffix=suffix)[0]
                             for row in raw_targets]
        else:
            clean_targets = _targets(raw_targets, source_suffix=suffix)
        if suffix == ".pdf" and max(t["page"] for t in clean_targets) > _physical_page_count(source):
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="page outside PDF")
        base_page_map = _validate_target_assets(subject_id, material_id, base, clean_targets, unit="page")
        for target in clean_targets:
            try:
                region = _region_plan(base, target["page"], target.get("bbox"))
            except WorkbenchError:
                if not regional:
                    raise
                region = {"mode": "region", "replaced_block_ids": []}
            target_plan.append({**target, **region, "target_id": repair_plan.target_id(
                target["page"], target.get("asset_id"), target.get("bbox")),
                **({"locator": {"page": target["page"]}, "render_source": "pdf_crop"} if regional else {})})
        if regional and len({r["target_id"] for r in target_plan}) != len(target_plan):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="所选区域重复。")
    if not target_plan:
        raise WorkbenchError(WorkbenchCode.DOC_NO_PROBLEM_PAGES)
    identity = document_recognition._current_identity(subject_id, material_id, record)
    if str(identity["effective_text_signature"]) != expected_effective_text_signature:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    old_budget = _legacy_visual_budget(
        max_calls=max_calls,
        max_output_tokens_per_call=max_output_tokens_per_call,
        max_reserved_output_tokens=max_reserved_output_tokens,
    )
    legacy_wire = bool(budget is None and old_budget is not None)
    if budget is None:
        budget = old_budget
    resolved = resolve_model_ref(clean_ref)
    clean_budget = repair_plan.default_budget(
        len(target_plan),
        model_output_limit=resolved.get("output_limit"),
        explicit=budget,
    )
    model_cap = resolved.get("output_limit")
    if clean_budget["max_single_output"] > 4096 or (type(model_cap) is int and clean_budget["max_single_output"] > model_cap):
        raise WorkbenchError(
            WorkbenchCode.DOC_LIMIT_EXCEEDED,
            detail="单次输出超过视觉适配器支持范围",
        )
    if clean_selection["mode"] == "failed" and regional:
        old_meta = workbench_jobs.read_job(subject_id, clean_selection["prior_job_id"])["metadata"]
        if (old_meta.get("base_artifact_sha256") != base["artifact_sha256"]
                or old_meta.get("expected_effective_text_signature") != expected_effective_text_signature
                or old_meta.get("model_ref") != clean_ref):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    if clean_selection["mode"] == "failed" and not regional:
        _visual_history(subject_id, {
            "selection": clean_selection, "material_id": material_id,
            "expected_source_sha256": str(record.get("sha256") or ""),
            "expected_material_revision": expected_material_revision,
            "expected_effective_text_signature": expected_effective_text_signature,
            "base_parse_revision": base_parse_revision, "model_ref": clean_ref,
        })
    from deeptutor.subjects import material_pages, material_reader
    projection_id = material_pages._parse_identity(material_reader.source_blocks(subject_id, material_id)) if regional else None
    selection_desc = repair_plan.selection_descriptor(
        selection=clean_selection,
        force=clean_force,
        targets=target_plan,
        quality_sig=quality_sig,
    )
    metadata = {
        "material_id": material_id,
        "expected_material_revision": expected_material_revision,
        "expected_source_sha256": str(record.get("sha256") or ""),
        "expected_effective_text_signature": expected_effective_text_signature,
        "base_parse_revision": base_parse_revision,
        "base_artifact_sha256": str(base["artifact_sha256"]),
        "selection": selection_desc,
        "target_count": len(target_plan),
        "targets_sha256": repair_plan.target_signature(target_plan),
        "quality_signature": quality_sig,
        "model_ref": clean_ref,
        "model": resolved["public"],
        "budget": clean_budget,
        "budget_ledger_id": str(budget_ledger_id or ""),
        "auto_repair_parent_job_id": str(auto_repair_parent_job_id or ""),
        "auto_repair_round": 1 if auto_repair_parent_job_id else 0,
        "budget_explicit": budget is not None,
        "force": clean_force,
        "regional_review": regional,
        "exam_row_protocol": exam_rows.VERSION if exam_rows.eligible(record) else None,
        "projection_identity": projection_id,
        "target_attempt_limit": 1 if regional or legacy_wire or exam_rows.eligible(record) else repair_plan.DEFAULT_MAX_ATTEMPTS_PER_TARGET,
        "batch_size": repair_plan.DEFAULT_BATCH_TARGETS,
        "attempts": [],
        "results": [],
        "target_summary": {
            "total": len(target_plan),
            "pending": len(target_plan),
            "running": 0,
            "succeeded": 0,
            "failed": 0,
            "unsupported": 0,
            "cancelled": 0,
            "cache_reused": 0,
        },
        "usage": _usage_summary([]),
        "candidate_parse_revision": None,
        "candidate_artifact_sha256": None,
        "candidate_quality": None,
        "candidate_coverage": None,
        "visual_partial": False,
        "renderer": (
            "pdf"
            if suffix == ".pdf" and base_page_map
            else "image"
            if suffix in _IMAGE_SUFFIXES
            else "pptx_objects" if suffix == ".pptx" else "unavailable"
        ),
        "page_count": len({r["page"] for r in target_plan}) if regional else len(base_page_map),
    }
    created = workbench_jobs.create_job(
        subject_id,
        kind=VISUAL_KIND,
        kb_name="",
        source_revision=document_recognition._catalog_revision(subject_id),
        source_set=[
            {
                "material_id": material_id,
                "material_revision": expected_material_revision,
                "sha256": str(record.get("sha256") or ""),
            }
        ],
        task_id="",
        materials_dir="",
        expected_source_fingerprint=str(record.get("sha256") or ""),
        request_id=request_id,
        request_digest=digest,
        attempt=attempt,
        retry_of=retry_of,
        phase="queued",
        progress_total=len(target_plan),
        progress_unit="files",
        coverage=coverage_view(total=len(target_plan), state="not_started", scope="pages"),
        metadata=metadata,
        exclusive_key=f"document_visual:{material_id}",
    )
    if created.get("duplicate"):
        return {"job": created["job"], "duplicate": True}
    job_id = str(created["job"]["job_id"])
    try:
        target_batches = _freeze_visual_targets(subject_id, job_id, target_plan)
        workbench_jobs.update_job(
            subject_id,
            job_id,
            mutate=lambda row: {
                **row,
                "metadata": {**(row.get("metadata") or {}), "target_batches": target_batches},
            },
        )
        if background_tasks is not None and hasattr(background_tasks, "add_task"):
            background_tasks.add_task(run_document_visual_job, subject_id, job_id)
        else:
            _start_worker(subject_id, job_id)
    except BaseException as exc:
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="failed",
            phase="scheduler_failed",
            error_code="workbench_doc_parser_unavailable",
            error_message="视觉核对任务未能启动，请重试。",
        )
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    return {
        "job": document_recognition.public_document_job(
            workbench_jobs.read_job(subject_id, job_id)
        ),
        "duplicate": False,
    }

def _start_worker(subject_id: str, job_id: str) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(run_document_visual_job(subject_id, job_id))
    _TASKS.add(task)

    def _done(done: asyncio.Task) -> None:
        _TASKS.discard(done)
        with suppress(asyncio.CancelledError, Exception):
            done.result()

    task.add_done_callback(_done)


async def _drain(operation: asyncio.Task) -> None:
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            continue
        except BaseException:
            break
    if not operation.cancelled():
        with suppress(BaseException):
            operation.exception()


def _finish_job(
    subject_id: str,
    job_id: str,
    *,
    status: str,
    phase: str,
    error_code: str | None = None,
    error_message: str | None = None,
    coverage: Mapping[str, Any] | None = None,
    processed: int | None = None,
) -> None:
    with suppress(Exception):
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status=status,
            phase=phase,
            error_code=error_code,
            error_message=error_message,
            coverage=coverage,
            processed=processed,
        )
    with suppress(Exception):
        from deeptutor.subjects import document_auto_repair

        document_auto_repair.on_child_finished(subject_id, job_id)


def _progress(
    subject_id: str,
    job_id: str,
    *,
    processed: int,
    phase: str = "calling",
) -> None:
    def _mutate(row: dict[str, Any]) -> dict[str, Any]:
        return {
            **row,
            "phase": phase,
            "progress": {
                **(row.get("progress") or {}),
                "processed": processed,
                "unit": "files",
            },
        }

    with suppress(Exception):
        workbench_jobs.update_job(subject_id, job_id, mutate=_mutate)


VISUAL_CACHE_VERSION = "visual-cache-v2"
VISUAL_PROMPT_VERSION = "visual-prompt-v1"


def _cache_identity(subject_id: str, material_id: str, *, meta, target) -> str:
    payload = {
        "version": VISUAL_CACHE_VERSION,
        "prompt": VISUAL_PROMPT_VERSION,
        "adapter": VISUAL_ADAPTER_VERSION,
        "quality": recognition_quality.QUALITY_VERSION,
        "source_sha256": str(meta.get("expected_source_sha256") or ""),
        "material_id": material_id,
        "target": {
            "page": int(target.get("page") or 0),
            "asset_id": target.get("asset_id"),
            "bbox": list(target["bbox"]) if target.get("bbox") else None,
        },
        "model": {
            "profile_id": str((meta.get("model") or {}).get("profile_id") or ""),
            "model_id": str((meta.get("model") or {}).get("model_id") or ""),
            "fingerprint": str((meta.get("model") or {}).get("fingerprint") or ""),
        },
    }
    if meta.get("exam_row_protocol"):
        payload["exam_row_protocol"] = meta["exam_row_protocol"]
        payload["input_sha256"] = target.get("input_sha256")
    if meta.get("regional_review"):
        payload.update(target_id=target["target_id"], input_sha256=target["input_sha256"],
                       baseline=meta["base_artifact_sha256"], revision=meta["base_parse_revision"],
                       render_source=target["render_source"], output_limit=meta["budget"]["max_single_output"])
    return _sha_bytes(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _visual_cache_root(subject_id: str) -> Path:
    root = store.subject_dir(subject_id) / WORK_DIR / "cache-v2"
    json_store.make_directory(root)
    return root


def _delivery_unresolved(subject_id, marker):
    saved = json_store._read_text(marker)
    if saved is None:
        return False
    try:
        pointer = json_store._strict_loads(saved, source=marker)
        ledger = budget_ledger.BudgetLedger(subject_id, pointer["ledger_id"])
        return any(a["attempt_id"] == pointer["attempt_id"] and a["status"] in {"sent", "unknown", "succeeded"}
                   for a in ledger.read()["attempts"])
    except (KeyError, ValueError, budget_ledger.BudgetError):
        # The previous send cannot be disproved. An explicit force request may supersede it.
        return True


def _visual_cache_lookup(subject_id: str, identity: str) -> dict | None:
    root = _visual_cache_root(subject_id) / identity
    if not root.is_dir():
        return None
    rows = sorted(root.glob("*.json"), key=lambda path: path.stat().st_mtime_ns, reverse=True)
    for path in rows:
        try:
            value = json_store._strict_loads(json_store._read_text(path) or "", source=path)
            if (
                isinstance(value, Mapping)
                and value.get("identity") == identity
                and value.get("status") == "success"
                and isinstance(value.get("text"), str)
                and value["text"].strip()
                and value.get("text_sha256") == _sha_bytes(value["text"].encode("utf-8"))
            ):
                return dict(value)
        except Exception:
            continue
    return None


def _visual_cache_store(subject_id: str, identity: str, *, target, text: str, attempt_id: str) -> None:
    root = _visual_cache_root(subject_id) / identity
    json_store.make_directory(root)
    value = {
        "schema_version": 2,
        "identity": identity,
        "target": {
            "page": int(target.get("page") or 0),
            "asset_id": target.get("asset_id"),
            "bbox": list(target["bbox"]) if target.get("bbox") else None,
        },
        "status": "success",
        "text": text,
        "text_sha256": _sha_bytes(text.encode("utf-8")),
        "attempt_id": attempt_id,
        "created_at": utc_now(),
    }
    json_store.atomic_write_object(root / (str(attempt_id) + ".json"), value)


def _result_image(subject_id, job_id, result):
    if "image_bytes" in result:
        return result["image_bytes"]
    origin = str(result.get("origin_job_id") or job_id)
    workbench_jobs.read_job(subject_id, origin)  # Validate the opaque job id.
    root = _visual_batches_root(subject_id, origin) / "images"
    digest = str(result.get("input_sha256") or "")
    if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    path = json_store.confined(root, root / (digest + ".png"))
    if not path.is_file() or path.stat().st_size > MAX_INPUT_BYTES:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    data = path.read_bytes()
    if len(data) > MAX_INPUT_BYTES or _sha_bytes(data) != digest:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="repair input image changed")
    return data


def _persist_visual_state(subject_id: str, job_id: str, *, results, attempts, meta, phase="calling"):
    descriptor = study_batches.write_rows(
        _visual_batches_root(subject_id, job_id),
        [
            {key: value for key, value in dict(row).items() if key != "image_bytes"}
            for row in results
        ],
    )
    attempt_batches = study_batches.write_rows(_visual_batches_root(subject_id, job_id), attempts)
    summary = {
        "total": int(meta.get("target_count") or len(results)),
        "pending": sum(1 for row in results if row.get("status") == "pending"),
        "running": sum(1 for row in results if row.get("status") == "running"),
        "succeeded": sum(1 for row in results if row.get("status") == "success"),
        "failed": sum(1 for row in results if row.get("status") == "failed"),
        "unsupported": sum(1 for row in results if row.get("status") == "unsupported"),
        "cancelled": sum(1 for row in results if row.get("status") == "cancelled"),
        "cache_reused": sum(1 for row in results if row.get("cache_reused") is True),
        "attempts": len(attempts),
    }
    usage = _usage_summary(attempts)
    if meta.get("regional_review"):
        usage["local_cache_reused"] = summary["cache_reused"]
    pending = _visual_batches_root(subject_id, job_id) / "state.pending"
    json_store.atomic_write_object(pending, {
        "results_batches": descriptor, "attempt_batches": attempt_batches,
        "target_summary": summary, "usage": usage,
    })

    def _mutate(row):
        current = dict(row.get("metadata") or {})
        return {
            **row,
            "phase": phase,
            "progress": {
                **(row.get("progress") or {}),
                "processed": len(results),
                "total": int(current.get("target_count") or len(results)),
                "unit": "files",
            },
            "metadata": {
                **current,
                "results_batches": descriptor,
                "attempt_batches": attempt_batches,
                "target_summary": summary,
                "attempts": [dict(item) for item in attempts[-20:]],
                "usage": usage,
            },
        }

    updated = workbench_jobs.update_job(subject_id, job_id, mutate=_mutate)
    pending.unlink(missing_ok=True)
    return updated


def _budget_stop(ledger, code: str | None = None) -> dict:
    try:
        summary = ledger.summary()
    except Exception:
        summary = {}
    stopped = summary.get("stop_reason") or {}
    return {
        "code": str(stopped.get("code") or code or "budget_exhausted"),
        "message": str(stopped.get("message") or "本次视觉预算已耗尽，可追加预算后继续。"),
        "action": str(stopped.get("action") or "extend_budget"),
        "remaining": summary.get("remaining") or {},
    }


async def run_document_visual_job(subject_id: str, job_id: str) -> None:
    event = cancel_event_for_tests(subject_id, job_id)
    owned = asyncio.current_task()
    if owned is not None:
        _TASKS.add(owned)
    lease = None
    work_dir = None
    results = []
    attempts = []
    job = None
    ledger = None
    try:
        try:
            job = workbench_jobs.claim_job(subject_id, job_id)
        except WorkbenchError:
            return
        if job.get("status") == "cancelled":
            return
        meta = dict(job.get("metadata") or {})
        material_id = str(meta.get("material_id") or "")
        if not material_id:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
        record = document_recognition._record(subject_id, material_id)
        document_recognition._verify_source(
            subject_id, record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        lease = subject_operations.acquire_activity(subject_id, kind="document-visual")
        _cancel_check(subject_id, job_id)
        base = _base_document(subject_id, material_id, str(meta.get("base_parse_revision") or ""), record)
        if str(base["artifact_sha256"]) != str(meta.get("base_artifact_sha256") or ""):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
        identity = document_recognition._current_identity(subject_id, material_id, record)
        if str(identity["effective_text_signature"]) != str(meta.get("expected_effective_text_signature") or ""):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
        resolved = resolve_model_ref(meta.get("model_ref") or {})
        if resolved["public"]["fingerprint"] != str((meta.get("model") or {}).get("fingerprint") or ""):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT, detail="vision model changed while queued")
        source = document_recognition._verify_source(
            subject_id, record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        targets = _read_visual_targets(subject_id, job_id, meta)
        inherited_plans, inherited_results, inherited_attempts = ({}, {}, []) if meta.get("regional_review") else _visual_history(subject_id, meta)
        if not targets:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="视觉任务没有冻结目标")
        work_root = store.subject_dir(subject_id) / WORK_DIR
        json_store.make_directory(work_root)
        work_dir = Path(tempfile.mkdtemp(prefix=f"{job_id}-", dir=work_root))
        try:
            ledger = budget_ledger.open_for_job(
                subject_id, str(meta.get("budget_ledger_id") or job_id),
                budget=meta.get("budget") if isinstance(meta.get("budget"), Mapping) else None,
                metadata={"kind": "document_visual", "material_id": material_id},
            )
        except budget_ledger.BudgetError as exc:
            raise WorkbenchError(WorkbenchCode.DOC_BUDGET_EXHAUSTED, detail=exc.message) from exc
        max_tokens = int((meta.get("budget") or {}).get("max_single_output") or repair_plan.DEFAULT_OUTPUT_PER_CALL)
        clean_force = bool(meta.get("force"))
        attempt_limit = int(meta.get("target_attempt_limit") or 2)
        stop_reason = None
        batch_size = max(1, int(meta.get("batch_size") or repair_plan.DEFAULT_BATCH_TARGETS))
        for batch_start in range(0, len(targets), batch_size):
            if stop_reason is not None:
                break
            batch = targets[batch_start:batch_start + batch_size]
            if meta.get("auto_repair_parent_job_id"):
                prepared = []
                for target in batch:
                    try:
                        prepared.extend(_render_automatic_target(source, target))
                    except (WorkbenchError, OSError, ValueError) as exc:
                        prepared.append({**target, "diagnostic_code": "no_trusted_pixels",
                                         "render_detail": str(getattr(exc, "detail", "") or type(exc).__name__)[:240]})
            else:
                prepared = _render_targets(source, batch, source_suffix=source.suffix.lower())
            document_recognition._verify_source(
                subject_id, record,
                expected_revision=str(meta.get("expected_material_revision") or ""),
                expected_sha=str(meta.get("expected_source_sha256") or ""),
            )
            _cancel_check(subject_id, job_id)
            for local_index, target in enumerate(prepared):
                index = batch_start + local_index
                if stop_reason is not None:
                    break
                _cancel_check(subject_id, job_id)
                if target.get("diagnostic_code") == "no_trusted_pixels":
                    results.append({**target, "status": "unsupported", "attempt_count": 0})
                    continue
                target_identity = _cache_identity(subject_id, material_id, meta=meta, target=target)
                cached = None if clean_force else _visual_cache_lookup(subject_id, target_identity)
                base_result = {
                    **{key: value for key, value in target.items() if key != "image_bytes"},
                    "origin_job_id": job_id,
                    "target_id": str(target.get("target_id") or repair_plan.target_id(int(target["page"]), target.get("asset_id"), target.get("bbox"))),
                    "status": "pending",
                    "attempt_count": 0,
                    "cache_reused": False,
                    "cache_identity": target_identity,
                    "diagnostic_code": None,
                    "actual_input_tokens": None,
                    "actual_output_tokens": None,
                    "actual_reasoning_tokens": None,
                    "usage_complete": False,
                    "usage_source": "unavailable",
                }
                image_dir = _visual_batches_root(subject_id, job_id) / "images"
                json_store.make_directory(image_dir)
                image_path = json_store.confined(image_dir, image_dir / (str(target["input_sha256"]) + ".png"))
                if not image_path.exists():
                    document_recognition._atomic_bytes(image_path, target["image_bytes"])
                if cached is not None:
                    base_result.update({"status": "success", "text": cached["text"], "cache_reused": True, "finished_at": utc_now()})
                    results.append(base_result)
                    _progress(subject_id, job_id, processed=len(results))
                    _persist_visual_state(subject_id, job_id, results=results, attempts=attempts, meta=meta)
                    continue
                marker = None
                if meta.get("regional_review"):
                    marker = _visual_cache_root(subject_id) / target_identity / "delivery.pending"
                    if not clean_force and _delivery_unresolved(subject_id, marker):
                        results.append({**base_result, "status": "unknown", "diagnostic_code": "prior_delivery_unknown"})
                        continue
                for target_attempt in range(1, attempt_limit + 1):
                    attempt_id = _attempt_id(job_id, index) + f"-a{target_attempt}"
                    attempt = {
                        "attempt_id": attempt_id, "target_index": index, "target_id": base_result["target_id"],
                        "page": int(target["page"]), "bbox": target.get("bbox"), "attempt_no": target_attempt,
                        "reserved_output_tokens": max_tokens, "request_started": False,
                        "actual_input_tokens": None, "actual_output_tokens": None,
                        "actual_reasoning_tokens": None, "actual_cached_input_tokens": None,
                        "usage_complete": False, "usage_source": "unavailable",
                        "finish_reason": None, "cache_hit": False, "error_code": None,
                    }
                    try:
                        ledger.reserve(
                            input_tokens=repair_plan.DEFAULT_INPUT_PER_TARGET,
                            output_tokens=max_tokens,
                            model_id=str((meta.get("model") or {}).get("model") or ""),
                            provider_profile_id=str((meta.get("model") or {}).get("profile_id") or ""),
                            units=1, attempt_id=attempt_id,
                        )
                    except budget_ledger.BudgetError as exc:
                        stop_reason = _budget_stop(ledger, exc.code)
                        base_result.update({"status": "unprocessed", "diagnostic_code": exc.code})
                        break
                    if marker is not None:
                        json_store.make_directory(marker.parent)
                        json_store.atomic_write_object(marker, {"ledger_id": meta.get("budget_ledger_id") or job_id,
                                                               "attempt_id": attempt_id})
                    try:
                        ledger.mark_sent(attempt_id)
                    except budget_ledger.BudgetError as exc:
                        stop_reason = _budget_stop(ledger, exc.code)
                        base_result.update({"status": "unprocessed", "diagnostic_code": exc.code})
                        break
                    attempt["request_started"] = True
                    operation = asyncio.create_task(_call_vision(
                        runtime=resolved["runtime"], image_bytes=target["image_bytes"],
                        page=int(target["page"]), bbox=target.get("bbox"), max_tokens=max_tokens,
                        **({"system_prompt_override": exam_rows.prompt(), "prompt_override": "Transcribe these rows.",
                            "preserve_raw": True} if meta.get("exam_row_protocol") else {}),
                    ))
                    _INFLIGHT.add(operation)
                    operation.add_done_callback(lambda done: _INFLIGHT.discard(done))
                    try:
                        call_result = await asyncio.shield(operation)
                    except asyncio.CancelledError:
                        event.set()
                        attempt["target_status"] = "cancelled"
                        attempt["error_code"] = "cancelled"
                        attempts.append(attempt)
                        await _drain(operation)
                        raise
                    except asyncio.TimeoutError:
                        call_result = {"error_code": "timeout", "text": "", "truncated": False}
                    except Exception:
                        call_result = {"error_code": "provider_error", "text": "", "truncated": False}
                    attempt.update({
                        "actual_input_tokens": call_result.get("actual_input_tokens"),
                        "actual_output_tokens": call_result.get("actual_output_tokens"),
                        "actual_reasoning_tokens": call_result.get("actual_reasoning_tokens"),
                        "actual_cached_input_tokens": call_result.get("actual_cached_input_tokens"),
                        "usage_complete": bool(call_result.get("usage_complete")),
                        "usage_source": str(call_result.get("usage_source") or "unavailable"),
                        "finish_reason": call_result.get("finish_reason"),
                        "cache_hit": bool(call_result.get("cache_hit")),
                        "error_code": call_result.get("error_code"),
                    })
                    text = str(call_result.get("text") or "")
                    if meta.get("exam_row_protocol") and not call_result.get("error_code"):
                        if call_result.get("truncated"):
                            text = ""
                            call_result["error_code"] = "truncated"
                        else:
                            try:
                                rows = exam_rows.record_reply(subject_id, source_sha256=meta["expected_source_sha256"],
                                    page=int(target["page"]), raw=text, image_sha256=hashlib.sha256(target["image_bytes"]).hexdigest(),
                                    model_identity=meta["model"]["fingerprint"], crop_bbox=target.get("bbox"))
                                text = "\n\n".join(exam_rows.labelled(row) for row in rows)
                            except (ValueError, OSError):
                                text = ""
                                call_result["error_code"] = "exam_rows_unreadable"
                    if call_result.get("error_code"):
                        status = "unknown" if (meta.get("regional_review") or meta.get("exam_row_protocol")) and call_result["error_code"] in {"timeout", "provider_error"} else "failed"
                        error_code = str(call_result["error_code"])
                    elif not text:
                        status, error_code = "failed", "empty_response"
                    elif call_result.get("truncated"):
                        status, error_code = "partial", "truncated"
                    else:
                        status, error_code = "success", None
                    try:
                        if status == "unknown":
                            ledger.mark_unknown(attempt_id, reason=error_code)
                        else:
                            ledger.settle(
                                attempt_id,
                                usage={
                                    "actual_input_tokens": call_result.get("actual_input_tokens"),
                                    "actual_output_tokens": call_result.get("actual_output_tokens"),
                                    "actual_reasoning_tokens": call_result.get("actual_reasoning_tokens"),
                                    "usage_source": str(call_result.get("usage_source") or "unavailable"),
                                    "usage_complete": bool(call_result.get("usage_complete")),
                                    "actual_cached_input_tokens": call_result.get("actual_cached_input_tokens"),
                                },
                                status="succeeded" if status == "success" else "failed",
                                diagnostic_code=error_code,
                            )
                    except budget_ledger.BudgetError:
                        pass
                    attempt["target_status"] = status
                    attempt["error_code"] = error_code
                    attempts.append(attempt)
                    base_result["attempt_count"] = target_attempt
                    base_result["attempt_id"] = attempt_id
                    base_result.update({
                        "actual_input_tokens": attempt.get("actual_input_tokens"),
                        "actual_output_tokens": attempt.get("actual_output_tokens"),
                        "actual_reasoning_tokens": attempt.get("actual_reasoning_tokens"),
                        "usage_complete": attempt.get("usage_complete"),
                        "usage_source": attempt.get("usage_source"),
                    })
                    if marker is not None and status in {"failed", "partial"}:
                        marker.unlink(missing_ok=True)
                    if status in {"success", "partial"}:
                        base_result.update({"status": status, "text": text, "truncated": status == "partial", "diagnostic_code": error_code, "finished_at": utc_now()})
                        if status == "success":
                            _visual_cache_store(subject_id, target_identity, target=target, text=text, attempt_id=attempt_id)
                            if marker is not None:
                                marker.unlink(missing_ok=True)
                        break
                    base_result.update({"status": status, "text": text, "diagnostic_code": error_code, "finished_at": utc_now()})
                if base_result.get("status") == "pending":
                    base_result.update({"status": "failed", "diagnostic_code": "attempt_limit", "finished_at": utc_now()})
                results.append(base_result)
                _progress(subject_id, job_id, processed=len(results))
                _persist_visual_state(subject_id, job_id, results=results, attempts=attempts, meta=meta)
            _persist_visual_state(subject_id, job_id, results=results, attempts=attempts, meta=meta)
        if _job_cancel_requested(subject_id, job_id):
            _persist_visual_state(subject_id, job_id, results=results, attempts=attempts, meta=meta, phase="cancelled")
            _finish_job(subject_id, job_id, status="cancelled", phase="cancelled")
            return
        persisted = _persist_visual_state(subject_id, job_id, results=results, attempts=attempts, meta=meta,
                              phase="completed_partial" if stop_reason else "calling")
        if meta.get("regional_review"):
            document_recognition._verify_source(subject_id, record,
                expected_revision=meta["expected_material_revision"], expected_sha=meta["expected_source_sha256"])
            good = sum(row["status"] == "success" for row in results)
            partial = good < len(targets)
            summary = {**persisted["metadata"]["target_summary"], "unknown": sum(row["status"] == "unknown" for row in results),
                       "unprocessed": len(targets)-len(results)+sum(row["status"] == "unprocessed" for row in results),
                       "partial": sum(row["status"] == "partial" for row in results),
                       "physical_units": len({row["page"] for row in targets})}
            workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {**row, "metadata": {
                **row["metadata"], "target_summary": summary, "visual_partial": partial, "stop_reason": stop_reason}})
            _finish_job(subject_id, job_id, status="completed", phase="completed_partial" if partial else "completed",
                        coverage=coverage_view(total=len(targets), successful=good, failed=summary["failed"] + summary["unknown"] + summary["partial"], unsupported=summary["unsupported"],
                                               state="partial" if partial else "complete", scope="pages"), processed=len(results))
            return
        candidate_targets = {**inherited_plans, **{int(row["page"]): row for row in targets}}
        candidate_results = {**inherited_results, **{int(row["page"]): row for row in results}}
        candidate_meta = {
            **meta,
            "target_plan": [candidate_targets[p] for p in sorted(candidate_results)],
            "targets": [{"page": p, "asset_id": candidate_targets[p].get("asset_id"), "bbox": candidate_targets[p].get("bbox")} for p in sorted(candidate_results)],
        }
        successful = sum(1 for row in results if row.get("status") in {"success", "partial"})
        failed = sum(1 for row in results if row.get("status") == "failed")
        unprocessed = sum(1 for row in results if row.get("status") == "unprocessed")
        if stop_reason is not None and successful == 0:
            stopped = {
                **(persisted.get("metadata") or meta),
                "stop_reason": stop_reason,
                "target_summary": {
                    "total": len(targets), "succeeded": 0, "failed": failed,
                    "unprocessed": unprocessed + (len(targets) - len(results)),
                    "cancelled": 0, "unsupported": 0,
                    "cache_reused": 0,
                },
                "finished_at": utc_now(),
                "attempts": [dict(row) for row in attempts[-20:]],
                "usage": _usage_summary(attempts),
                "results_batches": (persisted.get("metadata") or {}).get("results_batches"),
            }
            workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {**row, "metadata": stopped})
            _finish_job(subject_id, job_id, status="failed", phase="page_ocr_failed",
                        error_code="workbench_vision_unavailable",
                        error_message="所选问题页均未得到可发布 OCR，原文与质量状态未伪装完成。",
                        coverage=coverage_view(total=len(targets), successful=0,
                                               failed=failed + unprocessed, state="failed", scope="pages"),
                        processed=len(results))
            return
        if stop_reason is not None:
            stopped = {
                **(persisted.get("metadata") or meta),
                "stop_reason": stop_reason,
                "target_summary": {
                    "total": len(targets), "succeeded": successful, "failed": failed,
                    "unprocessed": unprocessed + (len(targets) - len(results)),
                    "cancelled": 0, "unsupported": 0,
                    "cache_reused": sum(1 for row in results if row.get("cache_reused")),
                },
                "finished_at": utc_now(),
                "results_batches": (persisted.get("metadata") or {}).get("results_batches"),
            }
            workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {**row, "metadata": stopped})
            _finish_job(subject_id, job_id, status="completed", phase="completed_partial",
                        coverage=coverage_view(total=len(targets), successful=successful,
                                               failed=failed + unprocessed, state="partial", scope="pages"),
                        processed=len(results))
            return
        if not any(row.get("status") in {"success", "partial"} and row.get("text") for row in results):
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="visual transcription produced no readable text")
        document_recognition._verify_source(
            subject_id, record,
            expected_revision=str(meta.get("expected_material_revision") or ""),
            expected_sha=str(meta.get("expected_source_sha256") or ""),
        )
        current_identity = document_recognition._current_identity(subject_id, material_id, record)
        if str(current_identity["effective_text_signature"]) != str(meta.get("expected_effective_text_signature") or ""):
            raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
        _cancel_check(subject_id, job_id)
        candidate = _build_visual_candidate(
            subject_id=subject_id, job_id=job_id, meta=candidate_meta, record=record,
            source=source, base=base, results=[candidate_results[p] for p in sorted(candidate_results)], resolved=resolved,
            work_dir=work_dir, attempts=inherited_attempts + attempts,
        )
        _cancel_check(subject_id, job_id)
        document_recognition._publish_candidate(
            subject_id, material_id, candidate["parse_revision"], candidate["candidate_dir"],
            candidate["document"], candidate["page_sidecar"],
            extra_files={PROVENANCE_NAME: candidate["provenance"]},
        )
        _cancel_check(subject_id, job_id)
        usage = candidate["provenance"]["usage"]
        pure_success = sum(1 for row in results if row.get("status") == "success")
        coverage_state = "complete" if failed == 0 and pure_success == len(targets) else "partial"
        updated_metadata = {
            **meta,
            "candidate_parse_revision": candidate["parse_revision"],
            "candidate_artifact_sha256": candidate["document"]["artifact_sha256"],
            "candidate_quality": candidate["document"]["quality"],
            "candidate_coverage": {"total": len(targets), "complete": coverage_state == "complete",
                                   "recognized": successful, "unprocessed": 0, "failed": failed, "unsupported": 0},
            "visual_partial": coverage_state != "complete",
            "usage": usage,
            "attempts": [dict(row) for row in attempts[-20:]],
            "target_summary": {"total": len(targets), "succeeded": successful, "failed": failed,
                               "unprocessed": 0, "cancelled": 0, "unsupported": 0,
                               "cache_reused": sum(1 for row in results if row.get("cache_reused"))},
            "renderer": candidate["renderer"], "page_count": candidate["page_count"], "finished_at": utc_now(),
            "results_batches": (persisted.get("metadata") or {}).get("results_batches"),
        }
        workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
            **row, "phase": "candidate_ready",
            "progress": {**(row.get("progress") or {}), "processed": len(results)},
            "metadata": {**(row.get("metadata") or {}), **updated_metadata},
        })
        _finish_job(subject_id, job_id, status="completed",
                    phase="completed_partial" if coverage_state == "partial" else "completed",
                    coverage=coverage_view(total=len(targets), successful=successful,
                                           failed=failed, state=coverage_state, scope="pages"),
                    processed=len(results))
    except _VisualCancelled:
        if job is not None:
            with suppress(Exception):
                _persist_visual_state(subject_id, job_id, results=results, attempts=attempts,
                                      meta=dict(job.get("metadata") or {}), phase="cancelled")
        _finish_job(subject_id, job_id, status="cancelled", phase="cancelled")
    except asyncio.CancelledError:
        event.set()
        if job is not None:
            with suppress(Exception):
                _persist_visual_state(subject_id, job_id, results=results, attempts=attempts,
                                      meta=dict(job.get("metadata") or {}), phase="interrupted")
        _finish_job(subject_id, job_id, status="interrupted", phase="interrupted",
                    error_code="workbench_dependency_unavailable",
                    error_message="服务关闭，视觉核对任务已中断，请显式重试。")
        raise
    except WorkbenchError as exc:
        logger.warning("Document visual job failed: %s", exc.code.value, exc_info=exc.cause)
        if job is not None:
            with suppress(Exception):
                _persist_visual_state(subject_id, job_id, results=results, attempts=attempts,
                                      meta=dict(job.get("metadata") or {}), phase="failed")
        _finish_job(subject_id, job_id, status="failed", phase="failed",
                    error_code=f"workbench_{exc.code.value}", error_message=exc.spec.message)
    except BaseException:
        logger.warning("Document visual job crashed", exc_info=True)
        _finish_job(subject_id, job_id, status="failed", phase="failed",
                    error_code="workbench_doc_artifact_invalid",
                    error_message="视觉核对任务失败，原文未改变，请检查诊断后重试。")
    finally:
        if ledger is not None and not meta.get("budget_ledger_id"):
            terminal = workbench_jobs.read_job(subject_id, job_id)
            if terminal.get("status") in {"cancelled", "interrupted"}:
                ledger.cancel_active()
            elif terminal.get("phase") == "completed_partial":
                ledger.close(code="processing_stopped", message="本轮部分完成，历史用量已保留。")
            elif terminal.get("status") == "completed":
                ledger.complete()
            else:
                ledger.cancel_active()
        if lease is not None:
            with suppress(Exception):
                lease.release()
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)
        if owned is not None:
            _TASKS.discard(owned)
        _cleanup_event(subject_id, job_id)

async def shutdown_visual_workers() -> int:
    tasks = [
        task
        for task in list(_TASKS)
        if not task.done() and task is not asyncio.current_task()
    ]
    inflight = [task for task in list(_INFLIGHT) if not task.done()]
    for task in tasks:
        task.cancel()
    for task in inflight:
        task.cancel()
    pending = tasks + [task for task in inflight if task not in tasks]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    return len(tasks)


# ---------------------------------------------------------------------------
# Candidate construction
# ---------------------------------------------------------------------------


def _text_blocks(
    text: str,
    *,
    page: int,
    parse_revision: str,
    prefix: str = "vision",
) -> list[dict[str, Any]]:
    chunks = [chunk.strip() for chunk in re.split(r"\n\s*\n", text.strip()) if chunk.strip()]
    if not chunks and text.strip():
        chunks = [text.strip()]
    out: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        stripped = chunk.lstrip()
        if stripped.startswith("#"):
            kind = "heading"
        elif all(re.match(r"^\s*(?:[-*+]|\d+[.)])\s+", line) for line in chunk.splitlines()):
            kind = "list"
        elif stripped.startswith("$$") or stripped.startswith(r"\[") or r"\begin{" in chunk:
            kind = "formula"
        else:
            kind = "text"
        out.append(
            {
                "block_id": "doc_"
                + _sha_bytes(f"{prefix}\0{parse_revision}\0{page}\0{index}".encode())[:24],
                "order": index,
                "kind": kind,
                "text": chunk,
                "page": page,
                "slide": None,
                "bbox": None,
                "source_block_ids": [f"vision:p{page}:{index}"],
                "asset_ids": [],
                "formula_source": "vision",
                "issues": [],
                "review": "unreviewed",
            }
        )
    return out


def _page_text(blocks: Sequence[Mapping[str, Any]], page: int) -> str:
    return "\n".join(
        str(row.get("text") or "")
        for row in blocks
        if isinstance(row, Mapping) and row.get("page") == page and str(row.get("text") or "").strip()
    )


def _dedupe_issues(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for raw in rows:
        if not isinstance(raw, Mapping):
            continue
        row = {
            "code": str(raw.get("code") or ""),
            "severity": str(raw.get("severity") or "warning"),
            "page": raw.get("page") if type(raw.get("page")) is int else None,
            "slide": raw.get("slide") if type(raw.get("slide")) is int else None,
            "block_ids": [str(item) for item in raw.get("block_ids") or []],
            "evidence_kind": str(raw.get("evidence_kind") or "deterministic"),
        }
        key = (
            row["code"], row["severity"], row["page"], row["slide"],
            tuple(row["block_ids"]), row["evidence_kind"],
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
    return out


def _retained_issues(
    rows: Sequence[Mapping[str, Any]], removed_ids: set[str], whole_pages: set[int],
) -> list[dict[str, Any]]:
    """A region replacement cannot clear warnings about untouched content."""
    retained = []
    for row in rows:
        if row.get("page") in whole_pages:
            continue
        item = deepcopy(dict(row))
        ids = list(item.get("block_ids") or [])
        remaining = [value for value in ids if value not in removed_ids]
        if ids and not remaining:
            continue
        if ids:
            item["block_ids"] = remaining
        retained.append(item)
    return retained


def _vision_engine_request(model: Mapping[str, Any]) -> dict[str, Any]:
    fingerprint = str(model.get("fingerprint") or "")
    return contracts.validate_engine_request(
        {
            "engine": "vision",
            "backend_mode": "model",
            "model_version": None,
            "language": "auto",
            "is_ocr": True,
            "enable_formula": True,
            "enable_table": True,
            "parser_signature": f"{VISUAL_ADAPTER_VERSION}:{fingerprint[:32]}",
            "adapter_version": VISUAL_ADAPTER_VERSION,
            "normalizer_version": document_recognition.PARSE_NORMALIZER_VERSION,
            "quality_version": recognition_quality.QUALITY_VERSION,
        }
    )


def _copy_base_assets(
    subject_id: str,
    material_id: str,
    base: Mapping[str, Any],
    destination: Path,
    assets: list[dict[str, Any]],
    seen: set[str],
) -> None:
    old_dir = document_state.assets_dir(
        subject_id, material_id, str(base["parse_revision"])
    )
    for declared in base.get("assets") or []:
        if not isinstance(declared, Mapping):
            continue
        asset_id = str(declared["asset_id"])
        path = json_store.confined(old_dir, old_dir / asset_id)
        data = document_recognition._read_asset_file(
            path,
            mime=str(declared["mime_type"]),
            expected_sha=str(declared["sha256"]),
        )
        document_recognition._add_asset(
            assets,
            seen,
            asset_id=asset_id,
            data=data,
            mime=str(declared["mime_type"]),
        )
        document_recognition._write_asset(destination, asset_id, data)


def _ensure_target_page_assets(
    subject_id: str,
    material_id: str,
    base: Mapping[str, Any],
    source: Path,
    page_map: dict[int, str],
    target_pages: Sequence[int],
    destination: Path,
    assets: list[dict[str, Any]],
    seen: set[str],
) -> None:
    missing = [page for page in target_pages if page not in page_map]
    if not missing:
        return
    if source.suffix.lower() == ".pdf":
        rendered, _bytes = document_recognition._render_pdf_pages(
            source, missing, destination.parent, assets, seen
        )
        page_map.update(rendered)
    elif source.suffix.lower() in _IMAGE_SUFFIXES:
        data = source.read_bytes()
        mime = _mime_from_bytes(data)
        if mime is not None:
            asset_id = f"asset_{_sha_bytes(data)}"
            document_recognition._add_asset(
                assets, seen, asset_id=asset_id, data=data, mime=mime
            )
            document_recognition._write_asset(destination, asset_id, data)
            page_map[1] = asset_id


def _build_visual_candidate(
    *,
    subject_id: str,
    job_id: str,
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
    source: Path,
    base: Mapping[str, Any],
    results: Sequence[Mapping[str, Any]],
    resolved: Mapping[str, Any],
    work_dir: Path,
    attempts: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    material_id = str(record["material_id"])
    parse_revision = "dprev_" + _sha_bytes(
        (
            f"visual-candidate-v1\0{material_id}\0{job_id}\0"
            f"{meta.get('base_parse_revision')}\0{meta.get('model_ref')}\0"
            f"{meta.get('targets')}"
        ).encode("utf-8")
    )[:32]
    candidate_dir = work_dir / "candidate"
    json_store.make_directory(candidate_dir)
    asset_dir = candidate_dir / document_state.ASSETS_DIR
    json_store.make_directory(asset_dir)
    assets: list[dict[str, Any]] = []
    seen: set[str] = set()
    _copy_base_assets(subject_id, material_id, base, asset_dir, assets, seen)

    page_map: dict[int, str] = {}
    try:
        _renderer, old_map = document_recognition._read_page_map(
            subject_id, material_id, str(base["parse_revision"]), base, unit="page"
        )
        page_map.update(old_map)
    except Exception:
        page_map = {}
    target_pages = [int(row["page"]) for row in results]
    _ensure_target_page_assets(
        subject_id,
        material_id,
        base,
        source,
        page_map,
        target_pages,
        asset_dir,
        assets,
        seen,
    )
    for result in results:
        image_bytes = _result_image(subject_id, job_id, result)
        asset_id = f"asset_{result['input_sha256']}"
        document_recognition._add_asset(
            assets,
            seen,
            asset_id=asset_id,
            data=image_bytes,
            mime=str(result["mime_type"]),
        )
        document_recognition._write_asset(asset_dir, asset_id, image_bytes)

    base_blocks = [dict(row) for row in base.get("blocks") or [] if isinstance(row, Mapping)]
    removed: set[str] = set()
    visual_by_anchor: dict[str, list[dict[str, Any]]] = {}
    visual_blocks_all: dict[int, list[dict[str, Any]]] = {}
    target_records: list[dict[str, Any]] = []
    result_by_page = {int(row["page"]): row for row in results}
    replaced_pages = {
        page
        for page, row in result_by_page.items()
        if row.get("status") in {"success", "partial"} and str(row.get("text") or "")
    }
    comparisons: list[dict[str, Any]] = []
    plan_by_page = {
        int(row["page"]): dict(row)
        for row in meta.get("target_plan") or []
        if isinstance(row, Mapping)
    }
    whole_pages = {page for page in replaced_pages if plan_by_page.get(page, {}).get("mode", "page") != "region"}
    region_ids = {block_id for page in replaced_pages - whole_pages
                  for block_id in plan_by_page.get(page, {}).get("replaced_block_ids") or []}
    issues = _retained_issues(base.get("issues") or [], region_ids, whole_pages)
    for page in sorted(result_by_page):
        result = result_by_page[page]
        plan = plan_by_page.get(page, {"mode": "page", "replaced_block_ids": []})
        replaced_ids = set(str(item) for item in plan.get("replaced_block_ids") or [])
        if plan.get("mode") == "page":
            replaced_ids |= {
                str(row.get("block_id"))
                for row in base_blocks
                if row.get("page") == page
            }
        before = _page_text(base_blocks, page)
        if replaced_ids:
            base_text = "\n".join(
                str(row.get("text") or "")
                for row in base_blocks
                if str(row.get("block_id")) in replaced_ids
            )
        else:
            base_text = before
        text = str(result.get("text") or "")
        visual_blocks = (
            _text_blocks(text, page=page, parse_revision=parse_revision)
            if text and result.get("status") in {"success", "partial"}
            else []
        )
        visual_blocks_all[page] = visual_blocks
        if visual_blocks:
            removed |= {row for row in replaced_ids if row}
            anchor = next(
                (
                    str(row.get("block_id"))
                    for row in base_blocks
                    if str(row.get("block_id")) in replaced_ids
                ),
                "",
            )
            visual_by_anchor[anchor] = visual_by_anchor.get(anchor, []) + visual_blocks
        conflicts = recognition_quality.formula_symbol_conflicts(base_text, text) if text else []
        # Failed targets retain their base blocks. They still need a complete
        # editor prefill scoped to that target, rather than a client fallback
        # to the (possibly paginated) text of the entire physical page.
        comparisons.append(
            {
                "page": page,
                "base": base_text,
                "candidate": text if visual_blocks else base_text,
                "mode": str(plan.get("mode") or "page"),
                "conflicts": conflicts,
            }
        )
        if conflicts:
            issues.append(
                {
                    "code": "formula_symbol_conflict",
                    "severity": "warning",
                    "page": page,
                    "slide": None,
                    "block_ids": [row["block_id"] for row in visual_blocks],
                    "evidence_kind": "comparison",
                }
            )
        if result.get("status") in {"failed", "partial"} or result.get("truncated"):
            issues.append(
                {
                    "code": "unprocessed_visual",
                    "severity": "error" if result.get("status") == "failed" else "warning",
                    "page": page,
                    "slide": None,
                    "block_ids": [row["block_id"] for row in visual_blocks],
                    "evidence_kind": "deterministic",
                }
            )
        target_records.append(
            {
                "page": page,
                "bbox": result.get("bbox"),
                "requested_asset_id": result.get("asset_id"),
                "mode": str(plan.get("mode") or "page"),
                "input_asset_id": f"asset_{result['input_sha256']}",
                "input_sha256": str(result["input_sha256"]),
                "width": int(result["width"]),
                "height": int(result["height"]),
                "status": str(result.get("status") or "failed"),
                "error_code": result.get("error_code"),
                "truncated": bool(result.get("truncated")),
                "attempt_id": str(result.get("attempt_id") or ""),
                "text_sha256": _sha_bytes(text.encode("utf-8")) if text else None,
                "replaced_block_ids": sorted(
                    removed
                    & {
                        str(row.get("block_id"))
                        for row in base_blocks
                        if row.get("page") == page
                    }
                )
                if visual_blocks
                else [],
                "visual_block_ids": [row["block_id"] for row in visual_blocks],
            }
        )

    combined: list[tuple[tuple[Any, ...], int, dict[str, Any]]] = []
    serial = 0
    for index, block in enumerate(base_blocks):
        block_id = str(block.get("block_id"))
        page = block.get("page")
        page_number = int(page) if type(page) is int else -1
        if block_id in visual_by_anchor:
            rows = visual_by_anchor[block_id]
            for offset, visual in enumerate(rows):
                combined.append(
                    (
                        (page_number, float(index) + (offset + 1.0) / (len(rows) + 1.0)),
                        serial,
                        visual,
                    )
                )
                serial += 1
        if block_id in removed:
            continue
        combined.append(((page_number, float(index)), serial, dict(block)))
        serial += 1
    for anchor, rows in visual_by_anchor.items():
        if anchor:
            continue
        for visual in rows:
            page_number = int(visual["page"])
            combined.append(((page_number, 0.5), serial, visual))
            serial += 1
    combined.sort(key=lambda item: (item[0], item[1]))
    merged = []
    for order, (_key, _serial, block) in enumerate(combined):
        block["order"] = order
        merged.append(block)
    if not merged:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="no blocks after visual merge")
    block_ids = [str(row["block_id"]) for row in merged]
    if len(block_ids) != len(set(block_ids)):
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="duplicate block ids after visual merge")

    report = recognition_quality.analyze_document(source, merged, comparisons=comparisons)
    target_page_set = set(target_pages)
    for issue in report.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        page = issue.get("page")
        code = str(issue.get("code") or "")
        if page not in target_page_set:
            continue
        if code in {
            "unprocessed_visual",
            "empty_visual_page",
            "missing_page",
            "formula_symbol_conflict",
        }:
            continue
        issues.append(dict(issue))
    issues = _dedupe_issues(issues)

    coverage = deepcopy(dict(base.get("coverage") or {}))
    units = [dict(row) for row in coverage.get("units") or [] if isinstance(row, Mapping)]
    by_page = {int(row["page"]): row for row in units if type(row.get("page")) is int}
    failed_or_partial = False
    for page in target_pages:
        row = by_page.get(page)
        if row is None:
            row = {"page": page, "slide": None, "state": "needs_review"}
            units.append(row)
            by_page[page] = row
        row["state"] = "needs_review"
        result = result_by_page[page]
        if result.get("status") in {"failed", "partial"} or result.get("truncated"):
            failed_or_partial = True
    units.sort(key=lambda row: (row.get("page") is None, int(row.get("page") or 0)))
    for row in units:
        if row.get("slide") is not None:
            row["page"] = None
    coverage["units"] = units
    coverage["complete"] = bool(coverage.get("complete")) and not failed_or_partial
    if coverage.get("total") is None:
        coverage["complete"] = False

    page_sidecar = {
        "schema_version": SCHEMA_VERSION,
        "material_id": material_id,
        "parse_revision": parse_revision,
        "source_sha256": str(record.get("sha256") or ""),
        "renderer": "pdf" if source.suffix.lower() == ".pdf" and page_map else (
            "image" if source.suffix.lower() in _IMAGE_SUFFIXES else "unavailable"
        ),
        "pages": [
            {"page": number, "asset_id": asset_id}
            for number, asset_id in sorted(page_map.items())
        ],
    }
    assets.sort(key=lambda row: str(row["asset_id"]))
    if sum(int(row["bytes"]) for row in assets) > 200 * 1024 * 1024:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="visual candidate assets exceed limit")
    document = {
        "schema_version": contracts.SCHEMA_VERSION,
        "parse_revision": parse_revision,
        "material_id": material_id,
        "material_revision": str(record.get("revision") or ""),
        "source_sha256": str(record.get("sha256") or ""),
        "engine_request": _vision_engine_request(resolved["public"]),
        "base_parse_revision": str(base["parse_revision"]),
        "original_pages": [int(row["page"]) for row in results],
        "blocks": merged,
        "coverage": coverage,
        "quality": "needs_review",
        "issues": issues,
        "review": "unreviewed",
        "assets": assets,
        "created_at": utc_now(),
        "artifact_sha256": "0" * 64,
    }
    document["artifact_sha256"] = contracts.artifact_digest(document)
    try:
        document = contracts.validate_parse_revision(document)
    except contracts.RecognitionContractError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail=str(exc)) from exc

    provenance = {
        "schema_version": VISUAL_SCHEMA_VERSION,
        "kind": "document_visual",
        "material_id": material_id,
        "parse_revision": parse_revision,
        "source_sha256": str(record.get("sha256") or ""),
        "document_artifact_sha256": document["artifact_sha256"],
        "base_parse_revision": str(base["parse_revision"]),
        "base_artifact_sha256": str(base["artifact_sha256"]),
        "parent_parse_revision": str(base["parse_revision"]),
        "parent_visual_artifact_sha256": None,
        "model": dict(resolved["public"]),
        "budget": dict(meta.get("budget") or {}),
        "targets": target_records,
        "comparisons": comparisons,
        "attempts": [dict(row) for row in attempts],
        "usage": _usage_summary(attempts),
        "visual_partial": failed_or_partial,
        "edited_pages": [],
        "edit": None,
        "created_at": utc_now(),
        "visual_artifact_sha256": "0" * 64,
    }
    provenance["visual_artifact_sha256"] = _provenance_digest(provenance)
    return {
        "parse_revision": parse_revision,
        "candidate_dir": candidate_dir,
        "document": document,
        "page_sidecar": page_sidecar,
        "provenance": provenance,
        "renderer": page_sidecar["renderer"],
        "page_count": len(page_map),
    }


def _copy_revision_assets(
    subject_id: str,
    material_id: str,
    source_revision: str,
    source_document: Mapping[str, Any],
    destination: Path,
    assets: list[dict[str, Any]],
    seen: set[str],
) -> None:
    source_dir = document_state.assets_dir(subject_id, material_id, source_revision)
    for declared in source_document.get("assets") or []:
        if not isinstance(declared, Mapping):
            continue
        asset_id = str(declared["asset_id"])
        path = json_store.confined(source_dir, source_dir / asset_id)
        data = document_recognition._read_asset_file(
            path,
            mime=str(declared["mime_type"]),
            expected_sha=str(declared["sha256"]),
        )
        document_recognition._add_asset(
            assets,
            seen,
            asset_id=asset_id,
            data=data,
            mime=str(declared["mime_type"]),
        )
        document_recognition._write_asset(destination, asset_id, data)


def _edits(value: Any, target_pages: set[int]) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="edits must be an array")
    if not 1 <= len(value) <= MAX_EDIT_TARGETS:
        raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="edits must be 1..8")
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw in value:
        if not isinstance(raw, Mapping) or set(raw) != {"page", "text"}:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="each edit needs page and text")
        page = raw.get("page")
        text = raw.get("text")
        if type(page) is not int or page not in target_pages or page in seen:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="edit page is outside the visual targets")
        if not isinstance(text, str):
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="edit text must be a string")
        value_text = text.strip()
        if not value_text or len(value_text) > MAX_EDIT_CHARS:
            raise WorkbenchError(WorkbenchCode.DOC_LIMIT_EXCEEDED, detail="edit text is empty or too long")
        if "\x00" in value_text:
            raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="edit text contains NUL")
        seen.add(page)
        out.append({"page": page, "text": value_text})
    return out


def create_visual_edit(
    subject_id: str,
    material_id: str,
    source_parse_revision: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_effective_text_signature: str,
    edits: Sequence[Mapping[str, Any]],
) -> dict:
    """Keep deletion, adoption and effective-text writes out of this snapshot."""
    with subject_operations.acquire_activity(subject_id, kind="document-visual-edit"):
        return _create_visual_edit(
            subject_id, material_id, source_parse_revision,
            request_id=request_id,
            expected_material_revision=expected_material_revision,
            expected_effective_text_signature=expected_effective_text_signature,
            edits=edits,
        )


def _create_visual_edit(
    subject_id: str,
    material_id: str,
    source_parse_revision: str,
    *,
    request_id: str,
    expected_material_revision: str,
    expected_effective_text_signature: str,
    edits: Sequence[Mapping[str, Any]],
) -> dict:
    """Save human edits as a *new* candidate; the machine draft is never changed."""

    request_id = require_uuid4(request_id)
    expected_material_revision = require_revision(
        expected_material_revision, what="expected_material_revision"
    )
    expected_effective_text_signature = require_revision(
        expected_effective_text_signature, what="expected_effective_text_signature"
    )
    if not isinstance(source_parse_revision, str) or _PARSE_REVISION_RE.fullmatch(
        source_parse_revision
    ) is None:
        raise WorkbenchError(WorkbenchCode.INVALID_INPUT, detail="invalid source parse revision")
    record = document_recognition._record(subject_id, material_id)
    if str(record.get("revision") or "") != expected_material_revision:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    digest = document_recognition._request_digest(
        "document_visual_edit",
        {
            "material_id": material_id,
            "material_revision": expected_material_revision,
            "source_parse_revision": source_parse_revision,
            "expected_effective_text_signature": expected_effective_text_signature,
            "edits": list(edits),
        },
    )
    prior = workbench_jobs.lookup_result(subject_id, request_id, digest)
    if prior is not None:
        return {"job": prior, "duplicate": True}
    source = document_recognition._verify_source(subject_id, record)
    try:
        source_document = document_state.read_parse_revision(
            subject_id, material_id, source_parse_revision
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND, cause=exc) from exc
    if source_document["material_id"] != material_id:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
    if source_document["source_sha256"] != str(record.get("sha256") or ""):
        raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
    try:
        source_provenance = document_state.read_visual_provenance(
            subject_id, material_id, source_parse_revision, source_document
        )
    except document_state.DocumentStateError as exc:
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, cause=exc) from exc
    if source_provenance is None:
        raise WorkbenchError(
            WorkbenchCode.DOC_UNSUPPORTED,
            detail="only a visual candidate can be edited into a new candidate",
        )
    target_pages = {int(row["page"]) for row in source_provenance["targets"]}
    clean_edits = _edits(edits, target_pages)
    identity = document_recognition._current_identity(subject_id, material_id, record)
    if str(identity["effective_text_signature"]) != expected_effective_text_signature:
        raise WorkbenchError(WorkbenchCode.DOC_REVISION_CONFLICT)
    base = _base_document(
        subject_id,
        material_id,
        str(source_provenance.get("base_parse_revision") or ""),
        record,
    )
    if str(base["artifact_sha256"]) != str(source_provenance.get("base_artifact_sha256") or ""):
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
    parse_revision = "dprev_" + _sha_bytes(
        (
            f"visual-edit-v1\0{material_id}\0{source_parse_revision}\0"
            f"{request_id}\0{json.dumps(clean_edits, ensure_ascii=False, sort_keys=True)}"
        ).encode("utf-8")
    )[:32]
    work_root = store.subject_dir(subject_id) / WORK_DIR
    json_store.make_directory(work_root)
    work_dir = Path(tempfile.mkdtemp(prefix=f"visual-edit-{request_id}-", dir=work_root))
    job_id: str | None = None
    candidate_dir = work_dir / "candidate"
    asset_dir = candidate_dir / document_state.ASSETS_DIR
    json_store.make_directory(asset_dir)
    assets: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        _copy_revision_assets(
            subject_id, material_id, source_parse_revision, source_document,
            asset_dir, assets, seen,
        )
        page_map: dict[int, str] = {}
        try:
            _renderer, page_map = document_recognition._read_page_map(
                subject_id,
                material_id,
                source_parse_revision,
                source_document,
                unit="page",
            )
        except Exception:
            page_map = {}
        source_blocks = [
            dict(row) for row in source_document.get("blocks") or [] if isinstance(row, Mapping)
        ]
        edited_by_page = {int(row["page"]): row["text"] for row in clean_edits}
        edited_pages = set(edited_by_page)
        source_targets = {int(row["page"]): row for row in source_provenance["targets"]}
        removed_by_page: dict[int, set[str]] = {}
        for page in edited_pages:
            target = source_targets[page]
            if target.get("mode") == "region":
                ids = set(target.get("visual_block_ids") or [])
                if not ids:
                    ids = set(_region_plan(source_document, page, target.get("bbox"))["replaced_block_ids"])
                present = {row["block_id"] for row in source_blocks if row.get("page") == page}
                if not ids or not ids <= present:
                    raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="region edit cannot locate its blocks")
                removed_by_page[page] = ids
            else:
                removed_by_page[page] = {row["block_id"] for row in source_blocks if row.get("page") == page}
        removed = set().union(*removed_by_page.values())
        replacements: dict[str, list[dict[str, Any]]] = {}
        new_blocks_by_page: dict[int, list[dict[str, Any]]] = {}
        for page in sorted(edited_pages):
            anchor = next(
                (
                    str(row.get("block_id"))
                    for row in source_blocks
                    if row.get("block_id") in removed_by_page[page]
                ),
                "",
            )
            new_blocks_by_page[page] = _text_blocks(
                edited_by_page[page], page=page, parse_revision=parse_revision, prefix="edit",
            )
            replacements.setdefault(anchor, []).extend(new_blocks_by_page[page])
        combined: list[tuple[tuple[Any, ...], int, dict[str, Any]]] = []
        serial = 0
        for index, block in enumerate(source_blocks):
            block_id = str(block.get("block_id"))
            page = block.get("page")
            page_number = int(page) if type(page) is int else -1
            if block_id in replacements:
                rows = replacements[block_id]
                for offset, visual in enumerate(rows):
                    combined.append(
                        (
                            (page_number, float(index) + (offset + 1.0) / (len(rows) + 1.0)),
                            serial,
                            visual,
                        )
                    )
                    serial += 1
            if block_id in removed:
                continue
            combined.append(((page_number, float(index)), serial, dict(block)))
            serial += 1
        for anchor, rows in replacements.items():
            if anchor:
                continue
            for row in rows:
                combined.append(((int(row["page"]), 0.5), serial, row))
                serial += 1
        combined.sort(key=lambda item: (item[0], item[1]))
        merged = []
        for order, (_key, _serial, block) in enumerate(combined):
            block["order"] = order
            merged.append(block)
        if not merged:
            raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="edited candidate has no blocks")

        comparisons: list[dict[str, Any]] = []
        whole_pages = {page for page in edited_pages if source_targets[page].get("mode") != "region"}
        issues = _retained_issues(source_document.get("issues") or [], removed, whole_pages)
        # Human edits can introduce malformed math or replacement characters.
        # Recheck their text as well as comparing symbols with the base. Ignore
        # physical-coverage findings here: this check is only of new blocks.
        new_blocks = [block for rows in new_blocks_by_page.values() for block in rows]
        new_ids = {block["block_id"] for block in new_blocks}
        edit_report = recognition_quality.analyze_document(None, new_blocks)
        issues.extend(
            dict(issue) for issue in edit_report["issues"]
            if new_ids.intersection(issue.get("block_ids") or [])
        )
        for page in sorted(target_pages):
            target = source_targets[page]
            if target.get("mode") == "region":
                base_ids = set(target.get("replaced_block_ids") or [])
                if not base_ids:
                    base_ids = set(_region_plan(base, page, target.get("bbox"))["replaced_block_ids"])
                current_ids = ({b["block_id"] for b in new_blocks_by_page[page]}
                               if page in edited_pages else set(target.get("visual_block_ids") or []))
                if not current_ids and target.get("status") == "failed":
                    current_ids = set(_region_plan(source_document, page, target.get("bbox"))["replaced_block_ids"])
                base_text = "\n".join(str(b.get("text") or "") for b in base["blocks"] if b["block_id"] in base_ids)
                candidate_text = "\n".join(str(b.get("text") or "") for b in merged if b["block_id"] in current_ids)
            else:
                base_text = _page_text(base.get("blocks") or [], page)
                candidate_text = _page_text(merged, page)
            conflicts = recognition_quality.formula_symbol_conflicts(
                base_text, candidate_text
            )
            comparisons.append(
                {
                    "page": page,
                    "base": base_text,
                    "candidate": candidate_text,
                    "mode": str(target.get("mode") or "page"),
                    "conflicts": conflicts,
                }
            )
            if conflicts:
                issues.append(
                    {
                        "code": "formula_symbol_conflict",
                        "severity": "warning",
                        "page": page,
                        "slide": None,
                        "block_ids": [
                            row["block_id"] for row in merged if row.get("page") == page
                        ],
                        "evidence_kind": "comparison",
                    }
                )
        issues = _dedupe_issues(issues)
        targets = []
        for row in source_provenance["targets"]:
            item = deepcopy(row)
            page = int(item["page"])
            if page in edited_pages:
                item.update({
                    "status": "edited",
                    "text_sha256": _sha_bytes(edited_by_page[page].encode("utf-8")),
                    "visual_block_ids": [block["block_id"] for block in new_blocks_by_page[page]],
                    "truncated": False, "error_code": None,
                })
            targets.append(item)
        still_partial = any(row.get("status") in {"failed", "partial"} or row.get("truncated")
                            for row in targets)
        coverage = deepcopy(dict(source_document.get("coverage") or {}))
        coverage["complete"] = bool(base.get("coverage", {}).get("complete")) and not still_partial
        page_sidecar = {
            "schema_version": SCHEMA_VERSION,
            "material_id": material_id,
            "parse_revision": parse_revision,
            "source_sha256": str(record.get("sha256") or ""),
            "renderer": (
                "pdf"
                if source.suffix.lower() == ".pdf" and page_map
                else "image"
                if source.suffix.lower() in _IMAGE_SUFFIXES
                else "unavailable"
            ),
            "pages": [
                {"page": number, "asset_id": asset_id}
                for number, asset_id in sorted(page_map.items())
            ],
        }
        assets.sort(key=lambda row: str(row["asset_id"]))
        document = {
            "schema_version": contracts.SCHEMA_VERSION,
            "parse_revision": parse_revision,
            "material_id": material_id,
            "material_revision": str(record.get("revision") or ""),
            "source_sha256": str(record.get("sha256") or ""),
            "engine_request": dict(source_document["engine_request"]),
            "base_parse_revision": str(base["parse_revision"]),
            "original_pages": [int(row["page"]) for row in source_provenance["targets"]],
            "blocks": merged,
            "coverage": coverage,
            "quality": "needs_review",
            "issues": issues,
            "review": "unreviewed",
            "assets": assets,
            "created_at": utc_now(),
            "artifact_sha256": "0" * 64,
        }
        document["artifact_sha256"] = contracts.artifact_digest(document)
        document = contracts.validate_parse_revision(document)
        provenance = deepcopy(source_provenance)
        provenance.update(
            {
                "parse_revision": parse_revision,
                "document_artifact_sha256": document["artifact_sha256"],
                "parent_parse_revision": source_parse_revision,
                "parent_visual_artifact_sha256": str(
                    source_provenance["visual_artifact_sha256"]
                ),
                "comparisons": comparisons,
                "visual_partial": still_partial,
                "edited_pages": sorted(edited_pages),
                "edit": {
                    "actor_id": _actor_id(),
                    "request_id": request_id,
                    "created_at": utc_now(),
                },
                "created_at": utc_now(),
                "visual_artifact_sha256": "0" * 64,
            }
        )
        usage = dict(source_provenance.get("usage") or {})
        usage.update({"new_model_calls": 0, "derived_edit": True})
        provenance["usage"] = usage
        provenance["targets"] = targets
        provenance["visual_artifact_sha256"] = _provenance_digest(provenance)

        created = workbench_jobs.create_job(
            subject_id,
            kind=VISUAL_KIND,
            kb_name="",
            source_revision=document_recognition._catalog_revision(subject_id),
            source_set=[
                {
                    "material_id": material_id,
                    "material_revision": expected_material_revision,
                    "sha256": str(record.get("sha256") or ""),
                }
            ],
            task_id="",
            materials_dir="",
            expected_source_fingerprint=str(record.get("sha256") or ""),
            request_id=request_id,
            request_digest=digest,
            phase="editing",
            progress_total=1,
            progress_unit="files",
            coverage=coverage_view(total=1, state="not_started", scope="pages"),
            metadata={
                "material_id": material_id,
                "expected_material_revision": expected_material_revision,
                "expected_source_sha256": str(record.get("sha256") or ""),
                "expected_effective_text_signature": expected_effective_text_signature,
                "base_parse_revision": source_parse_revision,
                "base_artifact_sha256": source_document["artifact_sha256"],
                "targets": [dict(row) for row in provenance["targets"]],
                "model": dict(provenance.get("model") or {}),
                "usage": usage,
                "attempts": list(provenance.get("attempts") or []),
                "candidate_parse_revision": parse_revision,
                "candidate_artifact_sha256": document["artifact_sha256"],
                "candidate_quality": document["quality"],
                "candidate_coverage": {
                    "total": len(provenance["targets"]),
                    "complete": not still_partial,
                    "recognized": sum(row.get("status") != "failed" for row in targets),
                    "unprocessed": 0,
                    "failed": sum(row.get("status") == "failed" for row in targets),
                    "unsupported": 0,
                },
                "visual_partial": still_partial,
                "edited": True,
                "source_parse_revision": source_parse_revision,
                "renderer": page_sidecar["renderer"],
                "page_count": len(page_map),
                "finished_at": utc_now(),
            },
            exclusive_key=f"document_visual_edit:{material_id}",
        )
        if created.get("duplicate"):
            return {"job": created["job"], "duplicate": True}
        job_id = str(created["job"]["job_id"])
        document_recognition._verify_source(
            subject_id,
            record,
            expected_revision=expected_material_revision,
            expected_sha=str(record.get("sha256") or ""),
        )
        document_recognition._publish_candidate(
            subject_id,
            material_id,
            parse_revision,
            candidate_dir,
            document,
            page_sidecar,
            extra_files={PROVENANCE_NAME: provenance},
        )

        def _mutate(row: dict[str, Any]) -> dict[str, Any]:
            meta = dict(row.get("metadata") or {})
            meta["finished_at"] = utc_now()
            return {
                **row,
                "phase": "candidate_ready",
                "progress": {"processed": 1, "total": 1, "unit": "files"},
                "metadata": meta,
            }

        updated = workbench_jobs.update_job(subject_id, job_id, mutate=_mutate)
        workbench_jobs.complete_job(
            subject_id,
            job_id,
            status="completed",
            phase="completed",
            coverage=coverage_view(total=1, successful=1, state="complete", scope="pages"),
            processed=1,
        )
        final = document_recognition.public_document_job(
            workbench_jobs.read_job(subject_id, job_id)
        )
        workbench_jobs.remember_result(subject_id, request_id, digest, final)
        _ = updated
        return {"job": final, "duplicate": False}
    except WorkbenchError:
        if job_id is not None:
            with suppress(Exception):
                workbench_jobs.complete_job(
                    subject_id,
                    job_id,
                    status="failed",
                    phase="failed",
                    error_code="workbench_doc_artifact_invalid",
                    error_message="修订候选未保存，原候选保持不变。",
                )
        raise
    except Exception as exc:
        if job_id is not None:
            with suppress(Exception):
                workbench_jobs.complete_job(
                    subject_id,
                    job_id,
                    status="failed",
                    phase="failed",
                    error_code="workbench_storage_error",
                    error_message="修订候选未保存，原候选保持不变。",
                )
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    finally:
        import shutil

        shutil.rmtree(work_dir, ignore_errors=True)


def _actor_id() -> str:
    try:
        from deeptutor.multi_user.context import get_current_user

        return get_current_user().id
    except Exception:
        return "unknown"


def visual_suggestions(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read-only target suggestions from deterministic issues; no model call."""

    by_page: dict[int, set[str]] = {}
    for issue in document.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        page = issue.get("page")
        code = str(issue.get("code") or "")
        if type(page) is not int or page < 1:
            continue
        if code in {
            "formula_symbol_conflict",
            "formula_text_mixed",
            "unprocessed_visual",
            "empty_visual_page",
            "replacement_character",
            "isolated_surrogate",
        }:
            by_page.setdefault(page, set()).add(code)
    return [
        {"page": page, "reasons": sorted(reasons)}
        for page, reasons in sorted(by_page.items())
    ]


# ---------------------------------------------------------------------------
# Public projections (never provider URLs, credentials or raw responses)
# ---------------------------------------------------------------------------


def _comparison_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "page": int(row["page"]),
        "mode": str(row.get("mode") or "page"),
        # This is also the editor's prefill: clipping it silently loses text.
        "base": str(row.get("base") or ""),
        "candidate": str(row.get("candidate") or ""),
        "conflicts": [
            {"kind": str(item.get("kind") or "")}
            for item in row.get("conflicts") or []
            if isinstance(item, Mapping)
        ],
    }


def public_visual_metadata(
    value: Mapping[str, Any] | None, *, document: Mapping[str, Any],
) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    model = value.get("model") if isinstance(value.get("model"), Mapping) else {}
    comparisons = [
        _comparison_view(row) for row in value.get("comparisons") or []
        if isinstance(row, Mapping) and type(row.get("page")) is int
    ]
    compared_pages = {row["page"] for row in comparisons}
    # Earlier candidates omitted comparisons for failed targets. Reconstruct
    # their retained text from the full sealed artifact (never its paginated
    # API block list); the on-disk provenance and hash remain unchanged.
    for target in value.get("targets") or []:
        page = int(target["page"])
        if page in compared_pages or target.get("status") != "failed":
            continue
        if target.get("mode") == "region":
            ids = set(_region_plan(document, page, target.get("bbox"))["replaced_block_ids"])
            text = "\n".join(str(block.get("text") or "") for block in document["blocks"]
                             if block["block_id"] in ids)
        else:
            text = _page_text(document.get("blocks") or [], page)
        comparisons.append({"page": page, "mode": str(target.get("mode") or "page"),
                            "base": text, "candidate": text, "conflicts": []})
    comparisons.sort(key=lambda row: row["page"])
    return {
        "profile_id": str(model.get("profile_id") or ""),
        "profile_name": str(model.get("profile_name") or ""),
        "model_id": str(model.get("model_id") or ""),
        "model_name": str(model.get("model_name") or ""),
        "model": str(model.get("model") or ""),
        "binding": str(model.get("binding") or ""),
        "fingerprint": str(model.get("fingerprint") or ""),
        "visual_artifact_sha256": str(value.get("visual_artifact_sha256") or ""),
        "base_parse_revision": str(value.get("base_parse_revision") or ""),
        "base_artifact_sha256": str(value.get("base_artifact_sha256") or ""),
        "parent_parse_revision": str(value.get("parent_parse_revision") or ""),
        "parent_visual_artifact_sha256": value.get("parent_visual_artifact_sha256"),
        "partial": bool(value.get("visual_partial")),
        "edited_pages": [int(item) for item in value.get("edited_pages") or []],
        "edit": dict(value.get("edit") or {}) if isinstance(value.get("edit"), Mapping) else None,
        "targets": [
            {
                "page": int(row["page"]),
                "bbox": row.get("bbox"),
                "mode": str(row.get("mode") or "page"),
                "requested_asset_id": row.get("requested_asset_id"),
                "input_asset_id": str(row.get("input_asset_id") or ""),
                "input_sha256": str(row.get("input_sha256") or ""),
                "width": int(row.get("width") or 0),
                "height": int(row.get("height") or 0),
                "status": str(row.get("status") or ""),
                "error_code": row.get("error_code"),
                "truncated": bool(row.get("truncated")),
            }
            for row in value.get("targets") or []
            if isinstance(row, Mapping) and type(row.get("page")) is int
        ],
        "comparisons": comparisons,
        "usage": dict(value.get("usage") or {}),
        "attempts": [
            {
                "attempt_id": str(row.get("attempt_id") or ""),
                "page": int(row.get("page") or 0),
                "reserved_output_tokens": int(row.get("reserved_output_tokens") or 0),
                "request_started": bool(row.get("request_started")),
                "actual_input_tokens": row.get("actual_input_tokens"),
                "actual_output_tokens": row.get("actual_output_tokens"),
                "actual_reasoning_tokens": row.get("actual_reasoning_tokens"),
                "actual_cached_input_tokens": row.get("actual_cached_input_tokens"),
                "usage_complete": bool(row.get("usage_complete")),
                "usage_source": str(row.get("usage_source") or "unavailable"),
                "finish_reason": row.get("finish_reason"),
                "cache_hit": bool(row.get("cache_hit")),
                "error_code": row.get("error_code"),
                "target_status": row.get("target_status"),
            }
            for row in value.get("attempts") or []
            if isinstance(row, Mapping)
        ],
        "budget": dict(value.get("budget") or {}) if isinstance(value.get("budget"), Mapping) else {},
    }


def public_visual_job(
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    targets: Sequence[Mapping[str, Any]] | None = None,
    results: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    model = meta.get("model") if isinstance(meta.get("model"), Mapping) else {}
    if targets is None:
        targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
    result_rows = [dict(row) for row in results or [] if isinstance(row, Mapping)]
    target_summary = meta.get("target_summary") if isinstance(meta.get("target_summary"), Mapping) else {}
    result_by_id = {row.get("target_id") or row["page"]: row for row in result_rows}
    result_by_id.update({row["page"]: row for row in result_rows if not meta.get("regional_review")})
    attempts = meta.get("attempts") if isinstance(meta.get("attempts"), list) else []
    usage = meta.get("usage") if isinstance(meta.get("usage"), Mapping) else _usage_summary(attempts)
    return {
        "kind": "document_visual",
        "material_id": str(meta.get("material_id") or ""),
        "scope": "visual",
        "pages": [int(row.get("page") or 0) for row in targets if isinstance(row, Mapping)],
        "engine": "vision",
        "backend_mode": "model",
        "model_version": str(model.get("model") or "") or None,
        "force": bool(meta.get("force")),
        "selection": dict(meta.get("selection") or {}),
        "target_summary": dict(target_summary),
        "stop_reason": dict(meta.get("stop_reason") or {}) if isinstance(meta.get("stop_reason"), Mapping) else None,
        "allow_fallback": False,
        "base_parse_revision": str(meta.get("base_parse_revision") or ""),
        "base_artifact_sha256": str(meta.get("base_artifact_sha256") or ""),
        "model": {
            "profile_id": str(model.get("profile_id") or ""),
            "profile_name": str(model.get("profile_name") or ""),
            "model_id": str(model.get("model_id") or ""),
            "model_name": str(model.get("model_name") or ""),
            "model": str(model.get("model") or ""),
            "binding": str(model.get("binding") or ""),
            "fingerprint": str(model.get("fingerprint") or ""),
        },
        "targets": [
            {
                "page": int(row.get("page") or 0),
                "bbox": row.get("bbox"),
                "asset_id": row.get("asset_id"),
                "mode": str(row.get("mode") or "page"),
                "target_id": row.get("target_id"),
                "locator": row.get("locator"),
                "occurrence_id": row.get("occurrence_id"),
                "status": str(result_by_id.get(row.get("target_id") or row["page"], {}).get("status") or "pending"),
                "cache_reused": bool(result_by_id.get(row.get("target_id") or row["page"], {}).get("cache_reused")),
                "diagnostic_code": result_by_id.get(row.get("target_id") or row["page"], {}).get("diagnostic_code"),
            }
            for row in targets
            if isinstance(row, Mapping)
        ],
        "budget": dict(meta.get("budget") or {}),
        "attempts": [
            {
                "attempt_id": str(row.get("attempt_id") or ""),
                "page": int(row.get("page") or 0),
                "reserved_output_tokens": int(row.get("reserved_output_tokens") or 0),
                "request_started": bool(row.get("request_started")),
                "actual_input_tokens": row.get("actual_input_tokens"),
                "actual_output_tokens": row.get("actual_output_tokens"),
                "usage_complete": bool(row.get("usage_complete")),
                "usage_source": str(row.get("usage_source") or "unavailable"),
                "finish_reason": row.get("finish_reason"),
                "cache_hit": bool(row.get("cache_hit")),
                "error_code": row.get("error_code"),
                "target_status": row.get("target_status"),
            }
            for row in attempts
            if isinstance(row, Mapping)
        ],
        "usage": dict(usage),
        "candidate_parse_revision": meta.get("candidate_parse_revision"),
        "candidate_artifact_sha256": meta.get("candidate_artifact_sha256"),
        "candidate_quality": meta.get("candidate_quality"),
        "candidate_coverage": meta.get("candidate_coverage"),
        "visual_partial": bool(meta.get("visual_partial")),
        "edited": bool(meta.get("edited")),
        "cache_hit": False,
        "fallback_used": False,
        "renderer": meta.get("renderer"),
        "page_count": int(meta.get("page_count") or 0),
        "source_suffix": Path(str(record.get("filename") or "")).suffix.lower(),
    }


__all__ = [
    "MAX_CALLS",
    "MAX_INPUT_BYTES",
    "MAX_LONG_EDGE",
    "MAX_OUTPUT_TOKENS_PER_CALL",
    "MAX_RESERVED_OUTPUT_TOKENS",
    "PROVENANCE_NAME",
    "VISUAL_KIND",
    "VISUAL_TIMEOUT_SECONDS",
    "cancel_event_for_tests",
    "create_visual_edit",
    "create_visual_job",
    "public_visual_job",
    "public_visual_metadata",
    "resolve_model_ref",
    "run_document_visual_job",
    "shutdown_visual_workers",
    "visual_models",
    "visual_suggestions",
]


def ledger_attempts(subject_id, job_id, meta):
    ledger = budget_ledger.BudgetLedger(subject_id, meta.get("budget_ledger_id") or job_id)
    try:
        return {a["attempt_id"]: a for a in ledger.read()["attempts"]}
    except budget_ledger.BudgetError as exc:
        if exc.code == "missing_ledger" and not meta.get("attempts") and not meta.get("results_batches"):
            # Interrupted before the worker opened its ledger. No send was possible.
            return {}
        raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID) from exc


def regional_results(subject_id, record, projection, *, job_id=None):
    """Expose only frozen, source-bound target results of this material and parse."""
    from deeptutor.subjects import material_pages

    rows = {}
    jobs = ([workbench_jobs.read_job(subject_id, job_id)] if job_id else
            workbench_jobs.list_job_records(subject_id, kind=VISUAL_KIND))
    for job in jobs:
        meta = job.get("metadata") or {}
        if (not meta.get("regional_review") or job["status"] not in {"completed", "interrupted", "cancelled", "failed"}
                or meta["material_id"] != record["material_id"]
                or projection.get("source_file_sha256") not in (None, "", record["sha256"])
                or meta["expected_source_sha256"] != record["sha256"]
                or meta["expected_material_revision"] != record["revision"]
                or meta.get("projection_identity") != material_pages._parse_identity(projection)):
            continue
        for result in _read_visual_results(subject_id, job["job_id"], meta):
            target = result["target_id"]
            if target in rows:
                continue
            candidate_id = _provenance_digest({"job": job["job_id"], "target": target,
                                               "input": result.get("input_sha256"), "text": result.get("text"),
                                               "base": meta["base_artifact_sha256"]})
            rows[target] = {k: result.get(k) for k in ("target_id", "locator", "occurrence_id", "bbox",
                            "render_source", "status", "input_sha256", "width", "height", "text",
                            "cache_reused", "diagnostic_code", "replaced_block_ids")}
            rows[target].update(job_id=job["job_id"], candidate_id=candidate_id,
                                base_parse_revision=meta["base_parse_revision"], base_artifact_sha256=meta["base_artifact_sha256"])
    return list(rows.values())


def region_image(subject_id, material_id, job_id, target_id):
    from deeptutor.subjects import material_reader
    record = document_recognition._record(subject_id, material_id)
    rows = regional_results(subject_id, record, material_reader.source_blocks(subject_id, material_id), job_id=job_id)
    for row in rows:
        if row["target_id"] == target_id and row["input_sha256"]:
            return _result_image(subject_id, job_id, row)
    raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
