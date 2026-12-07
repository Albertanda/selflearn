"""Versioned, derived OCR source for assignment images (SUB-FIX1-E).

An image description is a *retrieval aid*: it is bounded to ~180 words and must
never be presented as the complete question. This module owns a separate,
explicitly derived transcription artifact:

* one full-image transcription per source SHA + OCR strategy version;
* a manifest published last (so a crash never looks complete);
* stable blocks with exact code-point text and an explicit whole-image region;
* ``needs_review``/``partial``/``unsupported`` states instead of inventing a
  complete result.

The artifact is stored in the same user-scoped parse cache layout as other
public IR, so retrieval and the learning index can consume the *same bytes*.
It is keyed by the image's content SHA and contains no host path in its public
projection. A GET never creates this artifact.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import base64
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from deeptutor.services.parsing import cache as parse_cache
from . import exam_rows

_EXAM_PROTOCOL = ContextVar("subject_exam_protocol", default=False)

logger = logging.getLogger(__name__)

OCR_STRATEGY = "source_ocr_v2"
OCR_SIGNATURE = "ocr_v2"
OCR_MAX_TOKENS = 2048
OCR_TIMEOUT_SECONDS = 180.0
PDF_PAGE_OCR_SIGNATURE = "pdf_page_ocr_v1"
PDF_PAGE_OCR_STRATEGY = "pdf-page-ocr-v1"
PDF_PAGE_MAX_TOKENS = 4096
MAX_REPROCESS_PAGES = None  # historical compatibility; no cumulative page cap
PDF_PAGE_TOTAL_BUDGET = None  # historical compatibility; per-run budget is frozen
MAX_OCR_CHARS = 60_000
UNCERTAINTY_MARKERS = ("[[UNREADABLE]]", "【无法辨认】", "无法辨认", "字迹不清")

OCR_SYSTEM_PROMPT = (
    "You are a faithful academic document transcriber for any subject. Transcribe all visible "
    "text and mathematical notation from the image exactly as written. Preserve "
    "line order, question numbering, conditions, negation, choices, fractions, "
    "superscripts, subscripts, radicals, tables, code and matrix layout using readable LaTeX "
    "where needed. Do not solve the problem, do not add an answer, do not "
    "summarize, and do not rewrite the wording. Mark any genuinely unreadable "
    "span as [[UNREADABLE]]."
)
OCR_PROMPT = (
    "Transcribe this course document image in full. Preserve every visible line and "
    "formula, including text that may be small or handwritten. Output only the "
    "transcription."
)


@dataclass(frozen=True)
class OcrResult:
    status: str
    text: str = ""
    reason: str = ""
    quality: str = "unavailable"
    usage: dict | None = None
    model: str | None = None
    image_sha256: str | None = None
    exam_evidence: dict | None = None


def _cache_root() -> Path:
    from deeptutor.subjects import store

    return store.current_subject_paths().get_parse_cache_root()


def _signature() -> str:
    return OCR_SIGNATURE


def _artifact_dir(source_hash: str) -> Path:
    from deeptutor.subjects import json_store

    root = _cache_root()
    return json_store.confined(root, root / source_hash[:2] / source_hash / OCR_SIGNATURE)


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_hash(path: Path) -> str:
    return parse_cache.source_hash_from_path(path)


def _read_json(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _blocks(text: str, *, source_sha256: str, source_file: str) -> list[dict[str, Any]]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    paragraphs = [part.strip() for part in re.split(r"\n[ \t]*\n", normalized) if part.strip()]
    if not paragraphs:
        paragraphs = [normalized]
    out: list[dict[str, Any]] = []
    index = 0
    for paragraph in paragraphs:
        for offset in range(0, len(paragraph), 4000):
            chunk = paragraph[offset : offset + 4000]
            if not chunk:
                continue
            out.append(
                {
                    "type": "text",
                    "id": f"ocr_{len(out) + 1:05d}",
                    "text": chunk,
                    "page": None,
                    "slide": None,
                    "section": None,
                    "derived_from": {
                        "kind": "image_ocr",
                        "strategy": OCR_STRATEGY,
                        "source_sha256": source_sha256,
                        "source_file": source_file,
                        "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                        "exact_pixels": False,
                    },
                }
            )
            index += 1
    return out


def load_ocr_artifact_for_path(path: str | Path) -> dict | None:
    """Read an existing exact-SHA OCR artifact; never writes or calls a model."""
    source = Path(path)
    try:
        source_hash = _source_hash(source)
        full_sha = _sha(source)
    except OSError:
        return None
    parent = _artifact_dir(source_hash).parent
    if not parent.is_dir():
        return None
    candidates = [
        p
        for p in parent.iterdir()
        if p.name.startswith(OCR_SIGNATURE) and p.is_dir() and not p.is_symlink()
    ]
    candidates.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    for directory in candidates:
        artifact = load_ocr_artifact_directory(source, directory, full_sha=full_sha)
        if artifact is not None:
            return artifact
    return None


def load_ocr_artifact_directory(
    source: Path, directory: Path, *, full_sha: str | None = None
) -> dict | None:
    """Validate a single immutable OCR generation, including both IR files."""
    from deeptutor.subjects import json_store

    try:
        directory = json_store.confined(_cache_root(), directory)
        full_sha = full_sha or _sha(source)
        for name in (parse_cache.MANIFEST_FILENAME, "ocr.md", "ocr_content_list.json"):
            json_store.confined(_cache_root(), directory / name)
    except Exception:
        return None
    manifest = _read_json(directory / parse_cache.MANIFEST_FILENAME)
    if (
        manifest.get("engine") != "source_ocr"
        or manifest.get("signature") != OCR_SIGNATURE
        or manifest.get("source_sha256") != full_sha
        or manifest.get("status") not in ("complete", "needs_review", "partial")
    ):
        return None
    try:
        if _sha(directory / "ocr.md") != manifest.get("text_sha256") or _sha(
            directory / "ocr_content_list.json"
        ) != manifest.get("blocks_sha256"):
            return None
        markdown, blocks, _assets = parse_cache.load_ir(directory)
    except Exception:
        return None
    if not markdown or not blocks:
        return None
    return {
        "status": str(manifest["status"]),
        "quality": str(manifest.get("quality") or "needs_review"),
        "text": markdown,
        "_exam_evidence": manifest.get("exam_evidence"),
        "retrieval_text": markdown,
        "blocks": blocks,
        "source_sha256": full_sha,
        "source_file": str(manifest.get("source_name") or source.name),
        "parser_signature": OCR_SIGNATURE,
        "artifact_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        "blocks_sha256": manifest["blocks_sha256"],
        "material_id": manifest.get("material_id"),
        "derived": True,
        "exact_pixels": False,
        "uncertain": bool(manifest.get("uncertain")),
    }



def _pdf_page_blocks(text: str, *, page_index: int, source_sha256: str, source_file: str) -> list[dict[str, Any]]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    out: list[dict[str, Any]] = []
    for offset in range(0, len(normalized), 4000):
        chunk = normalized[offset : offset + 4000]
        if not chunk:
            continue
        out.append(
            {
                "type": "text",
                "id": f"pdfocr_p{page_index + 1:04d}_{len(out) + 1:04d}",
                "text": chunk,
                "page_idx": page_index,
                "derived_from": {
                    "kind": "pdf_page_ocr",
                    "strategy": PDF_PAGE_OCR_STRATEGY,
                    "source_sha256": source_sha256,
                    "source_file": source_file,
                    "page": page_index + 1,
                    "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
                    "exact_pixels": False,
                },
            }
        )
    return out


def _pdf_page_artifact_dirs(source_hash: str, page_index: int) -> Path:
    root = _cache_root()
    parent = root / source_hash[:2] / source_hash
    return parent


def load_pdf_page_artifacts(path: str | Path) -> list[dict]:
    """Read existing page OCR generations; never render, call a model or write."""
    source = Path(path)
    try:
        source_hash = _source_hash(source)
        full_sha = _sha(source)
    except OSError:
        return []
    parent = _pdf_page_artifact_dirs(source_hash, 0)
    if not parent.is_dir():
        return []
    by_page: dict[int, dict] = {}
    directories = [
        row
        for row in parent.iterdir()
        if row.is_dir()
        and not row.is_symlink()
        and row.name.startswith(PDF_PAGE_OCR_SIGNATURE + "-p")
    ]
    directories.sort(key=lambda row: row.stat().st_mtime_ns, reverse=True)
    for directory in directories:
        artifact = _load_pdf_page_artifact(source, directory, full_sha=full_sha)
        if artifact is None:
            continue
        page = int(artifact["page_idx"])
        by_page.setdefault(page, artifact)
    return [by_page[page] for page in sorted(by_page)]


def load_pdf_page_artifact_versions(source: Path, *, full_sha: str, page_index: int | None = None) -> list[dict]:
    """Read each candidate directory once, after the caller checks the original SHA."""
    parent = _pdf_page_artifact_dirs(_source_hash(source), 0)
    if not parent.is_dir():
        return []
    versions = []
    prefix = PDF_PAGE_OCR_SIGNATURE + "-p" + (f"{page_index:04d}-" if page_index is not None else "")
    for directory in sorted(parent.iterdir()):
        if not directory.name.startswith(prefix):
            continue
        if (directory.is_symlink() or not directory.is_dir()
                or not directory.name.startswith(PDF_PAGE_OCR_SIGNATURE + "-p")):
            continue
        artifact = _load_pdf_page_artifact(source, directory, full_sha=full_sha)
        if artifact is not None:
            versions.append(artifact)
    return versions


def _load_pdf_page_artifact(source: Path, directory: Path, *, full_sha: str) -> dict | None:
    from deeptutor.subjects import json_store

    try:
        directory = json_store.confined(_cache_root(), directory)
        for name in (parse_cache.MANIFEST_FILENAME, "page.md", "page_content_list.json"):
            json_store.confined(_cache_root(), directory / name)
    except Exception:
        return None
    manifest = _read_json(directory / parse_cache.MANIFEST_FILENAME)
    if (
        manifest.get("engine") != "pdf_page_ocr"
        or manifest.get("signature") != PDF_PAGE_OCR_SIGNATURE
        or manifest.get("source_sha256") != full_sha
        or type(manifest.get("page_idx")) is not int or manifest["page_idx"] < 0
        or manifest.get("status") not in ("complete", "needs_review", "partial")
    ):
        return None
    try:
        if _sha(directory / "page.md") != manifest.get("text_sha256") or _sha(
            directory / "page_content_list.json"
        ) != manifest.get("blocks_sha256"):
            return None
        markdown, blocks, _assets = parse_cache.load_ir(directory)
    except Exception:
        return None
    if (not markdown or not blocks
        or not directory.name.startswith(f"{PDF_PAGE_OCR_SIGNATURE}-p{manifest['page_idx']:04d}-")
        or any(not isinstance(b, dict) or b.get("page_idx") != manifest["page_idx"] for b in blocks)):
        return None
    return {
        "status": str(manifest["status"]),
        "quality": str(manifest.get("quality") or "needs_review"),
        "text": markdown,
        "blocks": blocks,
        "source_sha256": full_sha,
        "page_idx": int(manifest["page_idx"]),
        "page": int(manifest["page_idx"]) + 1,
        "artifact_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        "blocks_sha256": manifest["blocks_sha256"],
        "parser_signature": PDF_PAGE_OCR_SIGNATURE,
        "derived": True,
        "exact_pixels": False,
        "reason": str(manifest.get("reason") or "") or None,
        "material_id": manifest.get("material_id"),
        "cache_identity": str(manifest.get("cache_identity") or ""),
        "_exam_evidence": manifest.get("exam_evidence"),
        "model": str(manifest.get("model") or "") or None,
        "cache_reused": False,
        "usage": manifest.get("usage"),
    }


def _render_pdf_page(source: Path, page_index: int, output: Path) -> None:
    import pymupdf

    with pymupdf.open(source) as document:
        if page_index < 0 or page_index >= len(document):
            raise ValueError("page index outside PDF")
        page = document[page_index]
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
        pixmap.save(output)


def _write_page_artifact(
    *,
    directory: Path,
    source_path: Path,
    full_sha: str,
    source_file: str,
    page_index: int,
    material_id: str | None,
    result: OcrResult,
    cancel=None,
    cache_identity: str | None = None,
) -> dict | None:
    blocks = _pdf_page_blocks(
        result.text,
        page_index=page_index,
        source_sha256=full_sha,
        source_file=source_file,
    )
    if not blocks:
        return None
    header = f"【PDF第{page_index + 1}页派生OCR，需人工核对】"
    markdown = f"{header}\n{result.text}"
    if (cancel is not None and cancel()) or _sha(source_path) != full_sha:
        return None
    directory.parent.mkdir(parents=True, exist_ok=True)
    target_parent = directory.parent
    staged = Path(tempfile.mkdtemp(prefix=".pdf-page-ocr-", dir=target_parent))
    try:
        (staged / "page.md").write_text(markdown, encoding="utf-8")
        (staged / "page_content_list.json").write_text(
            json.dumps(blocks, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        manifest = {
            "engine": "pdf_page_ocr",
            **({"exam_evidence": result.exam_evidence} if result.exam_evidence else {}),
            "signature": PDF_PAGE_OCR_SIGNATURE,
            "strategy": PDF_PAGE_OCR_STRATEGY,
            "source_hash": parse_cache.source_hash_from_path(source_path),
            "source_sha256": full_sha,
            "source_name": source_file,
            "material_id": material_id,
            "cache_identity": str(cache_identity or ""),
            "model": result.model,
            "usage": result.usage,
            "page_idx": page_index,
            "page": page_index + 1,
            "status": result.status,
            "quality": "needs_review",
            "reason": result.reason,
            "derived": True,
            "exact_pixels": False,
            "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
            "block_count": len(blocks),
            "text_sha256": _sha(staged / "page.md"),
            "blocks_sha256": _sha(staged / "page_content_list.json"),
        }
        parse_cache.write_manifest(staged, manifest)
        if (cancel is not None and cancel()) or _sha(source_path) != full_sha:
            return None
        target = target_parent / (
            f"{PDF_PAGE_OCR_SIGNATURE}-p{page_index:04d}-{staged.name.removeprefix('.pdf-page-ocr-')}"
        )
        os.replace(staged, target)
    finally:
        if staged.exists():
            shutil.rmtree(staged)
    return _load_pdf_page_artifact(source_path, target, full_sha=full_sha)


def page_cache_identity(ocr_identity: str, source_sha: str, page: int) -> str:
    return hashlib.sha256(f"{ocr_identity}:{source_sha}:{page}:{PDF_PAGE_OCR_SIGNATURE}".encode()).hexdigest()


def current_ocr_identity() -> str:
    """Best-effort, secret-free identity for the active vision strategy."""
    try:
        from deeptutor.services.rag.pipelines.llamaindex.image_description import _candidate_configs

        candidates = _candidate_configs()
    except Exception:
        candidates = []
    if not candidates:
        return ""
    _label, config = candidates[0]
    payload = {
        "model": str(getattr(config, "model", "") or ""),
        "binding": str(getattr(config, "binding", "") or ""),
        "base_url": str(getattr(config, "base_url", "") or ""),
        "api_version": str(getattr(config, "api_version", "") or ""),
        "headers_digest": hashlib.sha256(json.dumps(getattr(config, "extra_headers", None) or {}, sort_keys=True).encode()).hexdigest(),
        "prompt": [PDF_PAGE_OCR_SIGNATURE, OCR_SYSTEM_PROMPT, OCR_PROMPT],
        "renderer": "pymupdf-2x-v1",
        "reasoning_effort": "none",
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


async def ensure_pdf_page_ocr(
    path: str | Path,
    page_index: int,
    *,
    source_file: str,
    material_id: str | None = None,
    cancel=None,
    force: bool = False,
    cache_identity: str | None = None,
    max_tokens: int | None = None,
    exam_subject: str | None = None,
) -> dict | None:
    """One bounded page render + vision OCR; output always stays needs_review."""
    source = Path(path)
    if source.suffix.lower() != ".pdf":
        return None
    if isinstance(page_index, bool) or not isinstance(page_index, int) or page_index < 0:
        return None
    try:
        full_sha = await asyncio.to_thread(_sha, source)
    except OSError:
        return None
    if not force:
        versions = load_pdf_page_artifact_versions(source, full_sha=full_sha, page_index=page_index)
        for existing in versions:
            if existing["page_idx"] == page_index and existing["status"] != "partial" and (
                not cache_identity or existing["cache_identity"] == cache_identity
            ):
                existing["cache_reused"] = True
                if exam_subject:
                    restore_exam_rows(exam_subject, full_sha, page_index + 1, existing)
                return existing
    temp_root = _cache_root() / ".page-render"
    temp_root.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".render-", dir=temp_root))
    image_path = temp_dir / f"page-{page_index + 1:04d}.png"
    try:
        await asyncio.to_thread(_render_pdf_page, source, page_index, image_path)
        result = await _transcribe_for_subject(exam_subject,
            image_path, source_file=f"{source_file} page {page_index + 1}",
            **({"max_tokens": max_tokens} if max_tokens is not None else {}),
        )
    except asyncio.CancelledError:
        raise
    except Exception:
        return {
            "status": "unsupported",
            "reason": "page_render_failed",
            "quality": "unavailable",
            "text": "",
            "blocks": [],
            "page_idx": page_index,
            "page": page_index + 1,
            "derived": True,
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
    if (cancel is not None and cancel()) or await asyncio.to_thread(_sha, source) != full_sha:
        return None
    if exam_subject:
        result = _exam_transcript(exam_subject, full_sha, page_index + 1, result)
    if result.status not in ("complete", "needs_review", "partial") or not result.text.strip():
        return {
            "status": "unsupported",
            "reason": result.reason or "no_text",
            "usage": result.usage,
            "quality": "unavailable",
            "text": "",
            "blocks": [],
            "page_idx": page_index,
            "page": page_index + 1,
            "derived": True,
        }
    # Even a model-declared complete transcription is machine OCR, not a
    # verified answer transcript.
    result = OcrResult(
        "partial" if result.status == "partial" else "needs_review",
        result.text,
        result.reason,
        "partial" if result.status == "partial" else "needs_review",
        usage=result.usage, model=result.model, exam_evidence=result.exam_evidence,
    )
    source_hash = await asyncio.to_thread(_source_hash, source)
    parent = _pdf_page_artifact_dirs(source_hash, page_index)
    directory = parent / f"{PDF_PAGE_OCR_SIGNATURE}-p{page_index:04d}"
    return _write_page_artifact(
        directory=directory,
        source_path=source,
        full_sha=full_sha,
        source_file=source_file,
        page_index=page_index,
        material_id=material_id,
        result=result,
        cancel=cancel,
        cache_identity=cache_identity,
    )



def _exam_transcript(subject_id, source_sha, page, result):
    if not result.image_sha256 and not result.text.lstrip().startswith(("{", chr(96) * 3, "~~~")):
        # Legacy OCR adapters return ordinary text, without a structured or attributable row receipt.
        return result
    if result.status not in {"complete", "needs_review"} or not result.text:
        return OcrResult("unsupported", reason=result.reason or "incomplete_exam_response", usage=result.usage)
    try:
        rows = exam_rows.record_reply(subject_id, source_sha256=source_sha, page=page, raw=result.text,
                                     image_sha256=result.image_sha256, model_identity=result.model)
    except (ValueError, OSError):
        return OcrResult("unsupported", reason="exam_rows_unreadable", usage=result.usage)
    text = "\n\n".join(exam_rows.labelled(row) for row in rows)
    evidence = {"raw": result.text, "source_sha256": source_sha, "image_sha256": result.image_sha256,
                "model_identity": result.model, "page": page}
    return OcrResult("needs_review", text, quality="needs_review", usage=result.usage, model=result.model,
                     exam_evidence=evidence)


def restore_exam_rows(subject_id, source_sha, page, artifact):
    """Reattach a verified cache entry when an identical file is uploaded to another subject."""
    evidence = (artifact or {}).get("_exam_evidence")
    if (not isinstance(evidence, dict) or evidence.get("source_sha256") != source_sha or evidence.get("page") != page
            or artifact.get("source_sha256") != source_sha):
        return
    try:
        rows = exam_rows.decode_reply(evidence["raw"], source_sha256=source_sha, page=page)
        text = "\n\n".join(exam_rows.labelled(row) for row in rows)
        header = f"【PDF第{page}页派生OCR，需人工核对】" if "page_idx" in artifact else "【派生OCR，需人工核对】"
        if text and artifact.get("text", "").strip() == (header + "\n" + text).strip():
            exam_rows.record_reply(subject_id, **evidence)
    except (ValueError, KeyError, TypeError):
        return


async def _transcribe_for_subject(exam_subject, path, **kwargs):
    token = _EXAM_PROTOCOL.set(bool(exam_subject))
    try:
        return await transcribe_image(path, **kwargs)
    finally:
        _EXAM_PROTOCOL.reset(token)


async def transcribe_image(path: str | Path, *, source_file: str, max_tokens: int | None = None) -> OcrResult:
    """One bounded vision call yielding a faithful transcription or a named skip.

    The call uses the existing vision-strategy candidates and the same strict
    image attempt as C09. It never retries with a different provider and never
    degrades to a description-only answer.
    """
    from contextlib import nullcontext

    from deeptutor.services.embedding.metering import current_request_meter
    from deeptutor.services.llm import factory
    from deeptutor.services.rag.pipelines.llamaindex.image_description import (
        DESCRIBE_TIMEOUT_SECONDS,
        FAILURE_PROVIDER,
        _candidate_configs,
        failure_kind,
        image_payload,
        inspect_image_file,
    )
    from deeptutor.subjects.generation import validate_subject_response
    from deeptutor.subjects.learning import budget_ledger

    output_limit = OCR_MAX_TOKENS if max_tokens is None else max_tokens
    if type(output_limit) is not int or not 1 <= output_limit <= PDF_PAGE_MAX_TOKENS:
        raise ValueError("invalid OCR output limit")

    inspection = await asyncio.to_thread(inspect_image_file, path)
    if inspection.skip_reason is not None:
        return OcrResult(status="unsupported", reason=inspection.skip_reason)
    candidates = _candidate_configs()
    if not candidates:
        return OcrResult(status="unsupported", reason="vision_unavailable")
    payload = image_payload(inspection)
    exam = _EXAM_PROTOCOL.get()
    instruction = "Transcribe these rows." if exam else OCR_PROMPT
    system = exam_rows.prompt() if exam else OCR_SYSTEM_PROMPT
    usage = None
    last_reason = FAILURE_PROVIDER
    for _label, config in candidates[:1]:
        try:
            meter = current_request_meter()
            accounting = meter.attempt(
                {"model": getattr(config, "model", ""), "prompt": instruction,
                 "system": system, "image": payload["base64"]},
                kind="ocr", output_tokens=output_limit
            ) if meter is not None else nullcontext()
            with accounting as attempt:
                response = await asyncio.wait_for(
                    factory.complete_response(
                        prompt=instruction,
                        system_prompt=system,
                        model=getattr(config, "model", None),
                        api_key=str(getattr(config, "api_key", "") or ""),
                        base_url=getattr(config, "base_url", None),
                        api_version=getattr(config, "api_version", None),
                        binding=getattr(config, "binding", None),
                        extra_headers=getattr(config, "extra_headers", None) or None,
                        max_tokens=output_limit,
                        image_data=payload["base64"],
                        image_mime_type=payload["mime_type"],
                        image_filename=source_file,
                        strict_image_attempt=True,
                        reasoning_effort="none",
                        max_retries=0,
                        **({"on_wire_send": attempt.mark_sent} if attempt is not None else {}),
                    ),
                    timeout=min(OCR_TIMEOUT_SECONDS, DESCRIBE_TIMEOUT_SECONDS),
                )
                if attempt is not None:
                    attempt.settle(response)
            usage = budget_ledger.usage_from_response(response)
            text = validate_subject_response(response, max_tokens=output_limit)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_reason = failure_kind(exc)
            continue
        text = str(text or "").strip()
        if not text:
            last_reason = "empty"
            continue
        if len(text) > MAX_OCR_CHARS:
            if exam:
                return OcrResult("unsupported", reason="output_truncated", usage=usage)
            return OcrResult(
                status="partial",
                text=text[:MAX_OCR_CHARS],
                reason="output_truncated",
                quality="partial",
                usage=usage, model=str(getattr(config, "model", "") or "") or None,
            )
        uncertain = any(marker in text for marker in UNCERTAINTY_MARKERS)
        return OcrResult(
            status="needs_review" if uncertain else "complete",
            text=text,
            quality="needs_review" if uncertain else "complete",
            usage=usage, model=str(getattr(config,"model","") or "") or None,
            image_sha256=hashlib.sha256(base64.b64decode(payload["base64"])).hexdigest() if exam else None,
        )
    return OcrResult(status="unsupported", reason=last_reason, usage=usage)


def _write_artifact(
    *,
    directory: Path,
    source_path: Path,
    full_sha: str,
    source_file: str,
    material_id: str | None,
    result: OcrResult,
    uncertain: bool,
    cancel=None,
    cache_identity: str | None = None,
) -> dict | None:
    blocks = _blocks(result.text, source_sha256=full_sha, source_file=source_file)
    if not blocks:
        return None
    derived_header = "【派生OCR，需人工核对】"
    retrieval_text = f"{derived_header}\n{result.text}"
    if (cancel is not None and cancel()) or _sha(source_path) != full_sha:
        return None
    directory.parent.mkdir(parents=True, exist_ok=True)
    target_parent = directory.parent
    directory = Path(tempfile.mkdtemp(prefix=".ocr-stage-", dir=target_parent))
    try:
        stem = "ocr"
        (directory / f"{stem}.md").write_text(retrieval_text, encoding="utf-8")
        (directory / f"{stem}_content_list.json").write_text(
            json.dumps(blocks, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        manifest = {
            "engine": "source_ocr",
            **({"exam_evidence": result.exam_evidence} if result.exam_evidence else {}),
            "signature": OCR_SIGNATURE,
            "strategy": OCR_STRATEGY,
            "source_hash": parse_cache.source_hash_from_path(source_path),
            "source_sha256": full_sha,
            "source_name": source_file,
            "material_id": material_id,
            "cache_identity": str(cache_identity or ""),
            "status": result.status,
            "quality": result.quality,
            "reason": result.reason,
            "uncertain": bool(uncertain),
            "derived": True,
            "exact_pixels": False,
            "region": {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0},
            "retrieval_text": retrieval_text,
            "block_count": len(blocks),
            "text_sha256": _sha(directory / "ocr.md"),
            "blocks_sha256": _sha(directory / "ocr_content_list.json"),
        }
        parse_cache.write_manifest(directory, manifest)
        if (cancel is not None and cancel()) or _sha(source_path) != full_sha:
            return None
        target = target_parent / (OCR_SIGNATURE + "_" + directory.name.removeprefix(".ocr-stage-"))
        os.replace(directory, target)
    finally:
        if directory.exists():
            shutil.rmtree(directory)
    return load_ocr_artifact_for_path(source_path)


async def ensure_ocr_artifact(
    path: str | Path,
    *,
    source_file: str,
    material_id: str | None = None,
    force: bool = False,
    cancel=None,
    max_tokens: int | None = None,
    exam_subject: str | None = None,
) -> dict | None:
    """Create or reuse one versioned OCR artifact. Callers own the write intent."""
    source = Path(path)
    existing = None if force else load_ocr_artifact_for_path(source)
    if existing is not None and existing.get("status") != "partial":
        if exam_subject:
            restore_exam_rows(exam_subject, existing["source_sha256"], 1, existing)
        return existing
    try:
        full_sha = await asyncio.to_thread(_sha, source)
    except OSError:
        return None
    result = await _transcribe_for_subject(exam_subject, source, source_file=source_file, **({"max_tokens": max_tokens} if max_tokens is not None else {}))
    if (cancel is not None and cancel()) or await asyncio.to_thread(_sha, source) != full_sha:
        return None
    if exam_subject:
        result = _exam_transcript(exam_subject, full_sha, 1, result)
    if result.status not in ("complete", "needs_review", "partial") or not result.text.strip():
        # Keep the stable reason for the preparation coverage row; never write
        # an empty artifact or turn a truncation into "complete".
        return {
            "status": "unsupported",
            "reason": result.reason or "no_text",
            "usage": result.usage,
            "quality": "unavailable",
            "text": "",
            "retrieval_text": "",
            "blocks": [],
            "derived": True,
            "exact_pixels": False,
        }
    uncertain = result.status != "complete" or any(
        marker in result.text for marker in UNCERTAINTY_MARKERS
    )
    if result.status == "complete":
        result = OcrResult("needs_review", result.text, result.reason, "needs_review", result.usage)
    return _write_artifact(
        directory=_artifact_dir(await asyncio.to_thread(_source_hash, source)),
        source_path=source,
        full_sha=full_sha,
        source_file=source_file,
        material_id=material_id,
        result=result,
        uncertain=uncertain,
        cancel=cancel,
    )


__all__ = [
    "MAX_OCR_CHARS",
    "MAX_REPROCESS_PAGES",
    "OCR_MAX_TOKENS",
    "PDF_PAGE_MAX_TOKENS",
    "PDF_PAGE_OCR_SIGNATURE",
    "PDF_PAGE_OCR_STRATEGY",
    "PDF_PAGE_TOTAL_BUDGET",
    "ensure_pdf_page_ocr",
    "load_pdf_page_artifact_versions",
    "load_pdf_page_artifacts",
    "OCR_SIGNATURE",
    "OCR_STRATEGY",
    "OcrResult",
    "ensure_ocr_artifact",
    "load_ocr_artifact_for_path",
    "transcribe_image",
]


def pdf_text_with_page_ocr(path: Path, parsed) -> str | None:
    """Return ordered existing page text for retrieval, with OCR overrides.

    None means no override. Refuse an unlocated base rather than duplicating
    the damaged original beside its replacement.
    """
    overrides = load_pdf_page_artifacts(path)
    if not overrides:
        return None
    by_page: dict[int, list[str]] = {}
    for block in parsed.blocks or []:
        text = block.get("text", block.get("content", ""))
        if not isinstance(text, str) or not text.strip():
            continue
        page_idx = block.get("page_idx")
        if type(page_idx) is not int or page_idx < 0:
            from deeptutor.services.parsing.types import ParserError
            raise ParserError("Page OCR requires a parser with physical page positions.")
        by_page.setdefault(page_idx, []).append(text)
    if parsed.markdown.strip() and not by_page:
        from deeptutor.services.parsing.types import ParserError
        raise ParserError("Page OCR cannot be merged into unlocated parser text.")
    for artifact in overrides:
        by_page[int(artifact["page_idx"])] = [
            str(block.get("text") or "") for block in artifact.get("blocks") or []
        ]
    return "\n\n".join(
        f"--- Page {page + 1} ---\n" + "\n".join(by_page[page])
        for page in sorted(by_page)
    )
