"""Content- and capability-based parse routing (C04).

This module only inspects local bytes and configured capabilities.  It never
starts a parser, model, OCR/VLM call or settings migration.  The returned plan
is the strict ``ParsePlan`` shape from :mod:`contracts`; the surrounding
decision record explains why an engine was selected, which configured
candidates were rejected, and why no plan exists when configuration is
insufficient.

Selection policy:
* the active configured engine wins when it supports the real content and is
  ready;
* only a *local* fallback (the built-in text reader) is considered when the
  active engine cannot handle a text/Office format;
* a cloud engine is never chosen as a fallback, and pure-image/scanned content
  never silently enables full-page visual OCR;
* a malformed file or spoofed extension is rejected rather than routed.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import stat
from typing import Any, Mapping, Sequence
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

from PIL import Image
import pymupdf

from deeptutor.services.parsing.recognition_quality import pdf_visual_facts
from deeptutor.utils.document_images import pptx_ordered_slide_names

from . import contracts

POLICY_REVISION = "parse-policy-v1"
MAX_PROBE_PAGES = 200
SAMPLE_PAGES = 3
_TEXT_MIN_CHARS = 10

_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
_OFFICE_SUFFIXES = frozenset({".docx", ".pptx", ".xlsx"})
_PDF_SUFFIX = ".pdf"
_TEXT_SUFFIXES = frozenset(
    {
        ".txt", ".text", ".log", ".md", ".markdown", ".rst", ".asciidoc",
        ".json", ".jsonc", ".json5", ".yaml", ".yml", ".toml", ".csv", ".tsv",
        ".ini", ".cfg", ".conf", ".env", ".properties", ".tex", ".latex", ".bib",
        ".js", ".jsx", ".ts", ".tsx", ".py", ".java", ".c", ".h", ".cpp", ".hpp",
        ".cs", ".go", ".rs", ".rb", ".php", ".sql", ".sh", ".bash", ".zsh",
        ".html", ".htm", ".xml", ".svg",
    }
)
_MIME = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "application/xml",
}


class ParsePlanError(ValueError):
    """A stable, non-reflective probe/routing failure."""

    def __init__(self, code: str, message: str) -> None:
        self.code = str(code)[:80]
        self.message = str(message)[:240]
        super().__init__(f"{self.code}: {self.message}")


@dataclass(frozen=True)
class Probe:
    sha256: str
    size_bytes: int
    mime_type: str
    suffix: str
    text_layer: str
    image_units: int | None
    sampled_units: int
    ocr_needed: bool
    estimated_units: int | None
    hash_reused: bool

    def signature(self) -> dict[str, Any]:
        return {
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "mime_type": self.mime_type,
            "suffix": self.suffix,
        }

    def content_probe(self) -> dict[str, Any]:
        return {
            "text_layer": self.text_layer,
            "image_units": self.image_units,
            "sampled_units": self.sampled_units,
            "ocr_needed": self.ocr_needed,
        }

    def decision_probe(self) -> dict[str, Any]:
        return {
            "source_signature": self.signature(),
            "content_probe": self.content_probe(),
            "estimated_units": self.estimated_units,
            "hash_reused": self.hash_reused,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _regular_file(path: Path) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise ParsePlanError("source_missing", "source file does not exist") from None
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise ParsePlanError("source_unreadable", "source is not a regular file")
    if info.st_size < 1:
        raise ParsePlanError("source_empty", "source file is empty")


def _decode_text(data: bytes) -> str:
    if data.startswith((b"%PDF-", b"PK\x03\x04", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"\xd0\xcf\x11\xe0", b"\x7fELF")):
        raise ParsePlanError("invalid_source", "text suffix does not match binary source bytes")
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        encodings = ("utf-32",)
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030", "latin-1")
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if any(unicodedata.category(char) == "Cc" and char not in "\r\n\t" for char in text):
            raise ParsePlanError("invalid_source", "text-like source contains binary control characters")
        return text
    raise ParsePlanError("invalid_source", "text-like source is not decodable")


def _pdf_probe(path: Path) -> dict[str, Any]:
    try:
        document = pymupdf.open(path)
    except Exception:
        raise ParsePlanError("invalid_source", "PDF header is invalid or the file is corrupt") from None
    try:
        if document.is_encrypted:
            raise ParsePlanError("invalid_source", "encrypted PDF is not supported")
        total = int(document.page_count)
        if total < 1:
            raise ParsePlanError("invalid_source", "PDF has no pages")
        # Inspect native text on every unit already visited for visual facts.
        # Three representative text pages can hide an image-only page between
        # them and falsely report that the whole source has native text.
        indexes = sorted(set(range(min(total, MAX_PROBE_PAGES))) | {0, total // 2, total - 1})
        text_pages = 0
        image_units = 0
        visual_without_text = False
        for index in indexes:
            page = document.load_page(index)
            has_image, _, has_vector, _ = pdf_visual_facts(page)
            visual = has_image or has_vector
            if visual:
                image_units += 1
            text = page.get_text("text")
            if len("".join(text.split())) >= _TEXT_MIN_CHARS:
                text_pages += 1
            elif visual:
                visual_without_text = True
        if text_pages == len(indexes) and len(indexes) == total:
            text_layer = "present"
        elif text_pages == 0:
            text_layer = "none"
        else:
            text_layer = "mixed"
        if total > MAX_PROBE_PAGES:
            image_units = None
        ocr_needed = visual_without_text or (text_layer != "present" and image_units is None)
        return {
            "text_layer": text_layer,
            "image_units": image_units,
            "sampled_units": len(indexes),
            "ocr_needed": ocr_needed,
            "estimated_units": total,
        }
    finally:
        document.close()


def _xml_text(data: bytes) -> str:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise ParsePlanError("invalid_source", "Office XML is corrupt") from None
    return "".join(root.itertext())


def _office_probe(path: Path, suffix: str) -> dict[str, Any]:
    if not zipfile.is_zipfile(path):
        raise ParsePlanError("invalid_source", "Office container is not a valid ZIP package")
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if suffix == ".docx":
                if "word/document.xml" not in names:
                    raise ParsePlanError("invalid_source", "file is not a Word document despite its suffix")
                text = _xml_text(archive.read("word/document.xml"))
                images = sum(1 for name in names if name.startswith("word/media/"))
                present = bool("".join(text.split()))
                return {
                    "text_layer": "present" if present else "none",
                    "image_units": images,
                    "sampled_units": 1,
                    "ocr_needed": False,
                    "estimated_units": None,
                }
            if suffix == ".pptx":
                slides = pptx_ordered_slide_names(archive)
                if not slides:
                    raise ParsePlanError("invalid_source", "file is not a PowerPoint deck despite its suffix")
                text_slides = 0
                for name in slides:
                    if name and "".join(_xml_text(archive.read(name)).split()):
                        text_slides += 1
                if text_slides == len(slides):
                    text_layer = "present"
                elif text_slides == 0:
                    text_layer = "none"
                else:
                    text_layer = "mixed"
                images = sum(1 for name in names if name.startswith("ppt/media/"))
                return {
                    "text_layer": text_layer,
                    "image_units": images,
                    "sampled_units": len(slides),
                    "ocr_needed": text_layer == "none" and bool(images),
                    "estimated_units": len(slides),
                }
            if "xl/workbook.xml" not in names:
                raise ParsePlanError("invalid_source", "file is not an Excel workbook despite its suffix")
            text = ""
            if "xl/sharedStrings.xml" in names:
                text = _xml_text(archive.read("xl/sharedStrings.xml"))
            for name in names:
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                    text += _xml_text(archive.read(name))
            images = sum(1 for name in names if name.startswith("xl/media/"))
            present = bool("".join(text.split()))
            return {
                "text_layer": "present" if present else "none",
                "image_units": images,
                "sampled_units": 1,
                "ocr_needed": False,
                "estimated_units": None,
            }
    except ParsePlanError:
        raise
    except (OSError, KeyError, zipfile.BadZipFile):
        raise ParsePlanError("invalid_source", "Office package is corrupt") from None
    raise ParsePlanError("unsupported_source", "unsupported Office format")


def _image_probe(path: Path) -> dict[str, Any]:
    try:
        with Image.open(path) as image:
            image.verify()
        with Image.open(path) as image:
            width, height = image.size
    except Exception:
        raise ParsePlanError("invalid_source", "image data is corrupt or unsupported") from None
    if width < 1 or height < 1:
        raise ParsePlanError("invalid_source", "image has no pixels")
    return {
        "text_layer": "none",
        "image_units": 1,
        "sampled_units": 1,
        "ocr_needed": True,
        "estimated_units": 1,
    }


def _text_probe(path: Path) -> dict[str, Any]:
    data = path.read_bytes()
    text = _decode_text(data)
    present = bool("".join(text.split()))
    return {
        "text_layer": "present" if present else "none",
        "image_units": 0,
        "sampled_units": 1,
        "ocr_needed": False,
        "estimated_units": None,
    }


def probe_source(
    source_path: str | Path,
    *,
    source_sha256: str | None = None,
) -> Probe:
    """Probe real bytes without invoking a parser, model, network or cache write."""

    path = Path(source_path)
    _regular_file(path)
    suffix = path.suffix.lower()
    if source_sha256 is not None:
        if not isinstance(source_sha256, str) or len(source_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in source_sha256
        ):
            raise ParsePlanError("invalid_input", "source sha256 must be lowercase 64-hex")
        digest = source_sha256
        reused = True
    else:
        digest = _sha256(path)
        reused = False
    mime = _MIME.get(suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if suffix == _PDF_SUFFIX:
        with open(path, "rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise ParsePlanError("invalid_source", "PDF suffix does not match PDF bytes")
        probe = _pdf_probe(path)
    elif suffix in _OFFICE_SUFFIXES:
        probe = _office_probe(path, suffix)
    elif suffix in _IMAGE_SUFFIXES:
        probe = _image_probe(path)
    elif suffix in _TEXT_SUFFIXES:
        probe = _text_probe(path)
    else:
        raise ParsePlanError("unsupported_source", "unsupported file suffix")
    return Probe(
        sha256=digest,
        size_bytes=path.stat().st_size,
        mime_type=str(mime)[:256],
        suffix=suffix[:32],
        text_layer=str(probe["text_layer"]),
        image_units=probe["image_units"],
        sampled_units=int(probe["sampled_units"]),
        ocr_needed=bool(probe["ocr_needed"]),
        estimated_units=probe["estimated_units"],
        hash_reused=reused,
    )


_REQUEST_KEYS = (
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
)


def _option_request(option: Mapping[str, Any]) -> dict[str, Any]:
    request = option.get("request")
    if not isinstance(request, Mapping):
        return {}
    # Capability probes are public, but never let a caller smuggle a credential
    # or transport field into a persisted plan/engine request.
    return {key: request[key] for key in _REQUEST_KEYS if key in request}


def _option_id(option: Mapping[str, Any], index: int) -> str:
    value = str(option.get("option_id") or "").strip()
    if value:
        return value[:128]
    request = _option_request(option)
    engine = str(request.get("engine") or "parser")
    return f"{engine}-{index}"[:128]


def _request_key(request: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(request.get("engine") or ""),
        str(request.get("backend_mode") or ""),
        str(request.get("model_version") or ""),
    )


def _desired_key(capabilities: Mapping[str, Any]) -> tuple[str, str, str] | None:
    desired = capabilities.get("desired_engine_request")
    if not isinstance(desired, Mapping):
        return None
    key = _request_key(desired)
    return key if any(key) else None


def _is_cloud(request: Mapping[str, Any]) -> bool:
    return str(request.get("backend_mode") or "") == "cloud"


def _is_ocr_request(request: Mapping[str, Any]) -> bool:
    return bool(request.get("is_ocr")) or str(request.get("model_version") or "") == "vlm"


def _visual(capabilities: Mapping[str, Any]) -> dict[str, Any]:
    raw = capabilities.get("visual_remediation")
    return dict(raw) if isinstance(raw, Mapping) else {}


def _visual_label(visual: Mapping[str, Any]) -> str | None:
    models = visual.get("models") or []
    if not isinstance(models, Sequence):
        return None
    for row in models:
        if isinstance(row, Mapping) and row.get("availability", {}).get("available"):
            name = row.get("model_name") or row.get("model") or row.get("model_id")
            if name:
                return str(name)[:128]
    return None


def _candidate_rows(
    options: Sequence[Mapping[str, Any]],
    probe: Probe,
    desired: tuple[str, str, str] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    rows: list[dict[str, Any]] = []
    desired_option = None
    for index, option in enumerate(options):
        request = _option_request(option)
        formats = {str(item).lower() for item in option.get("formats") or []}
        supported = probe.suffix in formats
        available = bool(option.get("available"))
        if desired is not None and _request_key(request) == desired:
            desired_option = option
        eligible = bool(supported and available)
        if _is_cloud(request) and desired is not None and _request_key(request) != desired:
            eligible = False
            reason = "paid_fallback_disabled"
        elif not supported:
            reason = "format_unsupported"
        elif not available:
            reason = "engine_unavailable"
        else:
            reason = "eligible"
        rows.append(
            {
                "option_id": _option_id(option, index),
                "engine": str(request.get("engine") or ""),
                "backend_mode": str(request.get("backend_mode") or ""),
                "model_version": request.get("model_version"),
                "supports_format": supported,
                "available": available,
                "eligible": eligible,
                "selected": False,
                "reason": reason,
            }
        )
    return rows, dict(desired_option) if desired_option is not None else None


def _select_local_fallback(
    options: Sequence[Mapping[str, Any]],
    rows: Sequence[dict[str, Any]],
    probe: Probe,
) -> Mapping[str, Any] | None:
    # Prefer the built-in text reader, then another ready local parser.
    ordered = sorted(
        zip(options, rows),
        key=lambda pair: (
            0 if _option_id(pair[0], 0) == "text_only" else 1,
            0 if not _is_cloud(_option_request(pair[0])) else 1,
        ),
    )
    for option, row in ordered:
        request = _option_request(option)
        if _is_cloud(request):
            continue
        if row["supports_format"] and row["available"]:
            return option
    return None


def _capability_snapshot(
    selected_id: str,
    request: Mapping[str, Any],
    visual: Mapping[str, Any],
) -> dict[str, Any]:
    engine = str(request.get("engine") or selected_id)
    mode = str(request.get("backend_mode") or "")
    parser = f"{engine}:{mode}".strip(":")[:128]
    ocr: str | None = None
    vlm: str | None = None
    if request and _is_ocr_request(request):
        ocr = f"{engine}:{mode}"[:128] or "configured"
        vlm = str(request.get("model_version") or "configured")[:128]
    elif visual.get("available"):
        ocr = "configured"
        vlm = _visual_label(visual)
    return {
        "parser": parser or "vision",
        "ocr": ocr,
        "vlm": vlm,
        "policy_revision": POLICY_REVISION,
    }


def _plan(
    probe: Probe,
    *,
    selected_id: str,
    request: Mapping[str, Any],
    fallback_policy: str,
    visual: Mapping[str, Any],
) -> dict[str, Any]:
    payload = {
        "source_signature": probe.signature(),
        "content_probe": probe.content_probe(),
        "selected_engine": selected_id,
        "capability_snapshot": _capability_snapshot(selected_id, request, visual),
        "fallback_policy": fallback_policy,
        "estimated_units": probe.estimated_units,
        "policy_revision": POLICY_REVISION,
    }
    return contracts.validate_parse_plan(payload)


def _ready_decision(
    probe: Probe,
    *,
    selected_id: str,
    request: Mapping[str, Any],
    fallback_policy: str,
    visual: Mapping[str, Any],
    candidates: list[dict[str, Any]],
    message: str,
) -> dict[str, Any]:
    for row in candidates:
        if row["option_id"] == selected_id:
            row["selected"] = True
            row["reason"] = "selected"
    return {
        "status": "ready",
        "reason": "selected",
        "message": message[:240],
        "plan": _plan(
            probe,
            selected_id=selected_id,
            request=request,
            fallback_policy=fallback_policy,
            visual=visual,
        ),
        "engine_request": dict(request) or None,
        "candidates": candidates,
        "probe": probe.decision_probe(),
    }


def _blocked_decision(
    probe: Probe,
    *,
    reason: str,
    message: str,
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "status": "blocked_configuration",
        "reason": reason,
        "message": message[:240],
        "plan": None,
        "engine_request": None,
        "candidates": candidates,
        "probe": probe.decision_probe(),
    }


def _probe_failure(exc: ParsePlanError) -> dict[str, Any]:
    status = "unsupported_source" if exc.code == "unsupported_source" else (
        "invalid_source" if exc.code in {"invalid_source", "source_empty", "source_unreadable"} else "invalid_source"
    )
    return {
        "status": status,
        "reason": exc.code,
        "message": exc.message,
        "plan": None,
        "engine_request": None,
        "candidates": [],
        "probe": None,
    }


def build_parse_plan(
    source_path: str | Path,
    *,
    capabilities: Mapping[str, Any],
    source_sha256: str | None = None,
) -> dict[str, Any]:
    """Return ``{status, reason, plan, engine_request, candidates, probe}``.

    ``capabilities`` is the public, secret-free shape returned by the existing
    recognition capability probe (options + desired request + visual
    remediation).  Tests can inject the same shape without touching settings.
    """

    try:
        probe = probe_source(source_path, source_sha256=source_sha256)
    except ParsePlanError as exc:
        return _probe_failure(exc)
    raw_options = capabilities.get("options") if isinstance(capabilities, Mapping) else None
    options = [dict(row) for row in raw_options or [] if isinstance(row, Mapping)]
    visual = _visual(capabilities)
    candidates, desired_option = _candidate_rows(options, probe, _desired_key(capabilities))

    if probe.suffix in _IMAGE_SUFFIXES:
        if not visual.get("available"):
            return _blocked_decision(
                probe,
                reason="vision_unavailable",
                message=str(visual.get("reason") or "No configured OCR/VLM capability."),
                candidates=candidates,
            )
        virtual = {
            "option_id": "configured_ocr",
            "engine": "vision",
            "backend_mode": "configured",
            "model_version": _visual_label(visual),
            "supports_format": True,
            "available": True,
            "eligible": True,
            "selected": False,
            "reason": "eligible",
        }
        candidates.append(virtual)
        return _ready_decision(
            probe,
            selected_id="configured_ocr",
            request={},
            fallback_policy="none",
            visual=visual,
            candidates=candidates,
            message="Image source routes to the configured OCR/VLM capability.",
        )

    desired = _desired_key(capabilities)
    selected_option: Mapping[str, Any] | None = None
    fallback_policy = "none"
    active_engine = str(capabilities.get("active_engine") or "")
    if active_engine and desired is None:
        return _blocked_decision(
            probe,
            reason="configured_engine_unsupported",
            message="The active parser is not one of the recognition-compatible configured engines.",
            candidates=candidates,
        )
    if desired is not None and desired_option is None:
        return _blocked_decision(
            probe,
            reason="configured_engine_unsupported",
            message="The active parser is not one of the recognition-compatible configured engines.",
            candidates=candidates,
        )
    if desired_option is not None:
        selected_id = _option_id(desired_option, 0)
        selected_row = next(row for row in candidates if row["option_id"] == selected_id)
        if selected_row["supports_format"] and selected_row["available"]:
            selected_option = desired_option
        elif selected_row["supports_format"] and not selected_row["available"]:
            return _blocked_decision(
                probe,
                reason="engine_unavailable",
                message=f"The configured parser is unavailable: {selected_row['reason']}.",
                candidates=candidates,
            )
    if selected_option is None:
        selected_option = _select_local_fallback(options, candidates, probe)
        if selected_option is not None:
            fallback_policy = "local_only"
    if selected_option is None:
        if not options:
            reason, message = "no_parser_configured", "No document parser is configured."
        elif not any(row["supports_format"] for row in candidates):
            reason, message = "unsupported_source", "No configured parser supports this format."
        else:
            reason, message = "engine_unavailable", "Configured parsers for this format are not ready."
        return _blocked_decision(probe, reason=reason, message=message, candidates=candidates)

    request = _option_request(selected_option)
    selected_id = _option_id(selected_option, list(options).index(selected_option))
    has_visual_units = probe.image_units is None or probe.image_units > 0
    if probe.suffix == ".pptx" and probe.text_layer == "none" and has_visual_units:
        # The local parser inventories physical slides without sending pixels.
        # The separate repair policy can then select proven picture targets.
        local = _select_local_fallback(options, candidates, probe)
        if local and _option_request(local).get("engine") == "text_only":
            local_id = _option_id(local, options.index(local))
            return _ready_decision(
                probe, selected_id=local_id, request=_option_request(local),
                fallback_policy=fallback_policy if local_id == selected_id else "local_only",
                visual=visual, candidates=candidates,
                message="Local slide inventory; image text requires visual review.",
            )
    if probe.text_layer == "none" and has_visual_units and probe.suffix in _OFFICE_SUFFIXES:
        return _blocked_decision(
            probe,
            reason="office_requires_ocr",
            message="This Office source has no readable native text and was not routed to full-page vision.",
            candidates=candidates,
        )
    if probe.text_layer == "none" and has_visual_units and not _is_ocr_request(request):
        return _blocked_decision(
            probe,
            reason="ocr_required",
            message=(
                "The selected parser has no OCR capability for this scanned source; "
                "no paid or full-page visual fallback was started."
            ),
            candidates=candidates,
        )
    if probe.text_layer == "mixed":
        message = (
            "Text units route to the selected parser; image-only units remain "
            "unprocessed unless a page-level OCR capability is configured."
        )
    else:
        message = "The real content matches the selected configured parser."
    return _ready_decision(
        probe,
        selected_id=selected_id,
        request=request,
        fallback_policy=fallback_policy,
        visual=visual,
        candidates=candidates,
        message=message,
    )


def _readonly_visual_capabilities() -> dict[str, Any]:
    """Read the vision catalog without creating or normalizing it.

    ``document_visual.visual_models`` is intentionally not used here: its
    catalog loader writes a default file when one is missing.  A parse plan is
    read-only, so a missing/corrupt catalog means "not configured", not a
    settings mutation.
    """

    try:
        from deeptutor.services.path_service import get_path_service

        path = get_path_service().get_settings_file("model_catalog")
        if not path.is_file():
            return {
                "available": False,
                "reason": "vision_not_configured",
                "models": [],
            }
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("catalog is not an object")
    except Exception:
        return {
            "available": False,
            "reason": "model_catalog_unavailable",
            "models": [],
        }
    try:
        from deeptutor.subjects import document_visual

        rows: list[dict[str, Any]] = []
        for profile in document_visual._catalog_services(raw, "vision"):
            for model in profile.get("models") or []:
                if not isinstance(model, Mapping):
                    continue
                try:
                    entry = document_visual._profile_entry(profile, model)
                except Exception:
                    continue
                name = entry.get("model_name") or entry.get("model") or entry.get("model_id")
                if not name:
                    continue
                availability = entry.get("availability") or {}
                rows.append(
                    {
                        "model_name": str(name)[:128],
                        "model": str(entry.get("model") or "")[:128],
                        "availability": {
                            "available": bool(availability.get("available")),
                            "reason": str(availability.get("reason") or "")[:128],
                        },
                    }
                )
    except Exception:
        return {
            "available": False,
            "reason": "model_catalog_unavailable",
            "models": [],
        }
    available = [row for row in rows if row["availability"]["available"]]
    return {
        "available": bool(available),
        "reason": "" if available else ("vision_model_unavailable" if rows else "vision_not_configured"),
        "models": rows,
    }


def configured_capabilities() -> dict[str, Any]:
    """Read existing parser/vision capabilities without any settings write.

    The parser option construction reuses the existing recognition capability
    helpers, but deliberately skips their visual-catalog loader because that
    loader can create a default catalog file on first access.
    """

    from deeptutor.subjects import document_recognition as recognition

    settings = recognition._settings_readonly()
    options: list[dict[str, Any]] = []
    text_request = recognition._text_engine_request()
    formats, ready, reason = recognition._formats_for(text_request)
    options.append(
        {
            "option_id": "text_only",
            "request": text_request,
            "formats": formats,
            "available": ready,
            "reason": reason,
            "scope": "all_or_pages",
        }
    )
    slice_ = dict((settings.get("engines") or {}).get("mineru") or {})
    for mode, mode_label in (("cloud", "MinerU cloud"), ("local", "MinerU local")):
        for model in ("pipeline", "vlm"):
            request = recognition._mineru_request(
                backend_mode=mode,
                model_version=model,
                language=str(slice_.get("language") or "auto"),
                is_ocr=bool(model == "vlm"),
                enable_formula=bool(slice_.get("enable_formula", True)),
                enable_table=bool(slice_.get("enable_table", True)),
            )
            formats, ready, reason = recognition._formats_for(request)
            options.append(
                {
                    "option_id": f"mineru_{mode}_{model}",
                    "label": f"{mode_label} · {model}" + (" · OCR" if model == "vlm" else ""),
                    "request": request,
                    "formats": formats,
                    "available": ready,
                    "reason": reason,
                    "scope": "all_or_pages",
                }
            )
    for purpose in ("text_recognition", "rich_layout_recognition"):
        request = recognition._deepseek_request(purpose)
        formats, ready, reason = recognition._formats_for(request)
        options.append({"option_id": f"deepseek_{purpose}", "request": request,
                        "formats": formats, "available": ready, "reason": reason,
                        "scope": "all_or_pages"})
    return {
        "active_engine": str(settings.get("engine") or ""),
        "options": options,
        "desired_engine_request": recognition._request_for_current_settings(),
        "visual_remediation": _readonly_visual_capabilities(),
    }


__all__ = [
    "POLICY_REVISION",
    "ParsePlanError",
    "Probe",
    "build_parse_plan",
    "configured_capabilities",
    "probe_source",
]
