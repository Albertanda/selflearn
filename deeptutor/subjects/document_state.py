"""Authority for adopted document-parse revisions.

A material's automatic text is selected by an explicit pointer in
``subject_document_state.json``, never by cache directory mtime. Until the
adoption workflow creates a pointer, the legacy reader keeps its deterministic
fallback (see :mod:`deeptutor.subjects.material_reader`).

Every read path is strict and read-only. It never creates the state file, a
revision directory, a lock directory, an asset or a manifest. A missing state
is the fixed empty state; a missing/corrupt *selected* artifact is an explicit
error, not permission to try another cache directory. Only the explicit
adoption transaction in :mod:`deeptutor.subjects.document_recognition` writes
the state, after a candidate has been sealed.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping
import unicodedata

from deeptutor.services.parsing import recognition_contracts as contracts
from deeptutor.services.parsing.recognition_normalize import text_projection
from deeptutor.subjects import json_store, store

STATE_NAME = "subject_document_state.json"
REVISIONS_DIR = "document_parse_revisions"
DOCUMENT_NAME = "document.json"
ASSETS_DIR = "assets"
MANIFEST_NAME = "manifest.json"
VISUAL_PROVENANCE_NAME = "visual_candidate.json"
SCHEMA_VERSION = 1
EMPTY_STATE_REVISION = contracts.EMPTY_STATE_REVISION

ARTIFACT_INVALID = "workbench_doc_artifact_invalid"
SOURCE_CHANGED = "workbench_doc_source_changed"
NOT_FOUND = "workbench_doc_not_found"


class DocumentStateError(RuntimeError):
    """One stable document-state error without a filesystem path."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message[:240]
        super().__init__(f"{code}: {self.message}")


def _subject_root(subject_id: str) -> Path:
    return store.subject_dir(subject_id)


def state_path(subject_id: str) -> Path:
    root = _subject_root(subject_id)
    return json_store.confined(root, root / STATE_NAME)


def revisions_root(subject_id: str) -> Path:
    root = _subject_root(subject_id)
    return json_store.confined(root, root / REVISIONS_DIR)


def revision_dir(subject_id: str, material_id: str, parse_revision: str) -> Path:
    base = revisions_root(subject_id)
    material = json_store.safe_segment(material_id, what="material_id")
    revision = json_store.safe_segment(parse_revision, what="parse_revision")
    return json_store.confined(base, base / material / revision)


def document_path(subject_id: str, material_id: str, parse_revision: str) -> Path:
    directory = revision_dir(subject_id, material_id, parse_revision)
    return json_store.confined(directory, directory / DOCUMENT_NAME)


def assets_dir(subject_id: str, material_id: str, parse_revision: str) -> Path:
    directory = revision_dir(subject_id, material_id, parse_revision)
    return json_store.confined(directory, directory / ASSETS_DIR)


def read_state(subject_id: str) -> dict[str, Any]:
    """Read the pointer state, or the fixed in-memory empty state."""

    path = state_path(subject_id)
    text = json_store._read_text(path)
    if text is None:
        return contracts.empty_document_state()
    try:
        payload = json_store._strict_loads(text, source=path)
        return contracts.validate_document_state(payload)
    except Exception as exc:
        raise DocumentStateError(
            ARTIFACT_INVALID, "document state failed validation"
        ) from exc


def state_exists(subject_id: str) -> bool:
    try:
        return state_path(subject_id).is_file()
    except Exception:
        return False



def seal_manifest(document: Mapping[str, Any]) -> dict[str, Any]:
    """Minimal last-written seal; identity/digest bind the normalized payload."""
    return {
        "schema_version": SCHEMA_VERSION,
        **{key: document[key] for key in (
            "material_id", "parse_revision", "source_sha256", "artifact_sha256"
        )},
    }


def _visual_digest(payload: Mapping[str, Any]) -> str:
    body = {key: value for key, value in payload.items() if key != "visual_artifact_sha256"}
    return hashlib.sha256(
        json.dumps(
            body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def _validate_visual_provenance(
    payload: Any,
    document: Mapping[str, Any],
    *,
    directory: Path,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance is not an object")
    body = dict(payload)
    if body.get("schema_version") != SCHEMA_VERSION or body.get("kind") != "document_visual":
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance kind is unsupported")
    if (
        body.get("material_id") != document.get("material_id")
        or body.get("parse_revision") != document.get("parse_revision")
        or body.get("source_sha256") != document.get("source_sha256")
        or body.get("document_artifact_sha256") != document.get("artifact_sha256")
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance identity mismatch")
    digest = body.get("visual_artifact_sha256")
    if (
        not isinstance(digest, str)
        or contracts.SHA256_RE.fullmatch(digest) is None
        or _visual_digest(body) != digest
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance digest mismatch")
    targets = body.get("targets")
    if not isinstance(targets, list) or not targets:
        raise DocumentStateError(ARTIFACT_INVALID, "visual targets are invalid")
    declared = {
        str(row.get("asset_id")): dict(row)
        for row in document.get("assets") or []
        if isinstance(row, Mapping) and row.get("asset_id")
    }
    pages: set[int] = set()
    for index, row in enumerate(targets):
        if not isinstance(row, Mapping):
            raise DocumentStateError(ARTIFACT_INVALID, "visual target is invalid")
        page = row.get("page")
        if type(page) is not int or page < 1 or page in pages:
            raise DocumentStateError(ARTIFACT_INVALID, "visual target page is invalid")
        pages.add(page)
        asset_id = row.get("input_asset_id")
        asset = declared.get(str(asset_id))
        if (
            not isinstance(asset_id, str)
            or contracts.ASSET_ID_RE.fullmatch(asset_id) is None
            or asset is None
            or asset.get("sha256") != row.get("input_sha256")
        ):
            raise DocumentStateError(
                ARTIFACT_INVALID, f"visual target {index} image is not declared"
            )
        bbox = row.get("bbox")
        if bbox is not None:
            if (
                not isinstance(bbox, list)
                or len(bbox) != 4
                or any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not 0.0 <= float(value) <= 1.0
                    for value in bbox
                )
                or not (
                    float(bbox[0]) < float(bbox[2])
                    and float(bbox[1]) < float(bbox[3])
                )
            ):
                raise DocumentStateError(ARTIFACT_INVALID, "visual target bbox is invalid")
    if not isinstance(body.get("usage"), Mapping):
        raise DocumentStateError(ARTIFACT_INVALID, "visual usage ledger is invalid")
    if not isinstance(body.get("model"), Mapping) or not isinstance(
        body.get("comparisons"), list
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance is incomplete")
    if not directory.is_dir() or directory.is_symlink():
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance directory is invalid")
    return body


def read_visual_provenance(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    document: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Read the optional immutable visual sidecar, validating it against ``document``.

    A revision without a sidecar is a normal text/parse revision. A present but
    corrupt sidecar fails closed: callers must not display or adopt unverified
    image/model provenance.
    """

    directory = revision_dir(subject_id, material_id, parse_revision)
    path = json_store.confined(directory, directory / VISUAL_PROVENANCE_NAME)
    text = json_store._read_text(path)
    if text is None:
        return None
    try:
        payload = json_store._strict_loads(text, source=path)
    except Exception as exc:
        raise DocumentStateError(ARTIFACT_INVALID, "visual provenance JSON is invalid") from exc
    return _validate_visual_provenance(payload, document, directory=directory)



def read_parse_revision(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    *,
    expected_artifact_sha256: str | None = None,
) -> dict[str, Any]:
    """Strictly read one adopted revision; never fall back to another cache."""

    path = document_path(subject_id, material_id, parse_revision)
    text = json_store._read_text(path)
    if text is None:
        raise DocumentStateError(NOT_FOUND, "selected parse revision is missing")
    try:
        payload = json_store._strict_loads(text, source=path)
        document = contracts.validate_parse_revision(payload)
    except Exception as exc:
        raise DocumentStateError(
            ARTIFACT_INVALID, "selected parse revision failed validation"
        ) from exc
    seal_path = json_store.confined(path.parent, path.parent / MANIFEST_NAME)
    seal_text = json_store._read_text(seal_path)
    try:
        seal = json_store._strict_loads(seal_text, source=seal_path) if seal_text is not None else None
    except Exception as exc:
        raise DocumentStateError(ARTIFACT_INVALID, "selected revision seal is invalid") from exc
    if seal != seal_manifest(document):
        raise DocumentStateError(ARTIFACT_INVALID, "selected revision is not sealed")
    if (
        document["material_id"] != material_id
        or document["parse_revision"] != parse_revision
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "selected parse revision identity mismatch")
    if (
        expected_artifact_sha256 is not None
        and document["artifact_sha256"] != expected_artifact_sha256
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "selected parse revision digest mismatch")
    visual_path = json_store.confined(path.parent, path.parent / VISUAL_PROVENANCE_NAME)
    visual_text = json_store._read_text(visual_path)
    if visual_text is not None:
        try:
            visual = json_store._strict_loads(visual_text, source=visual_path)
        except Exception as exc:
            raise DocumentStateError(
                ARTIFACT_INVALID, "visual provenance JSON is invalid"
            ) from exc
        _validate_visual_provenance(visual, document, directory=path.parent)
    elif document["engine_request"]["engine"] == "vision":
        raise DocumentStateError(
            ARTIFACT_INVALID, "vision revision is missing its provenance sidecar"
        )
    return document


def pointer_for(subject_id: str, material_id: str) -> dict[str, Any] | None:
    state = read_state(subject_id)
    pointer = state["materials"].get(material_id)
    return dict(pointer) if pointer is not None else None


def pointer_matches(pointer: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    return (
        str(pointer.get("material_revision") or "")
        == str(record.get("revision") or "")
        and str(pointer.get("source_sha256") or "")
        == str(record.get("sha256") or "")
    )


def pinned_revision(
    subject_id: str,
    record: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return the selected revision, or ``None`` when no pin exists.

    A pin whose material revision/SHA no longer matches raises a stable source
    change error. The caller must not choose another cache in response.
    """

    material_id = str(record.get("material_id") or "")
    if not material_id:
        raise DocumentStateError(NOT_FOUND, "material id is missing")
    pointer = pointer_for(subject_id, material_id)
    if pointer is None:
        return None
    if not pointer_matches(pointer, record):
        raise DocumentStateError(SOURCE_CHANGED, "material revision does not match the pin")
    from deeptutor.subjects.material_reader import resolve_material_file
    try:
        source = resolve_material_file(subject_id, record)
        digest = hashlib.sha256()
        with source.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except Exception as exc:
        raise DocumentStateError(SOURCE_CHANGED, "selected source is unavailable") from exc
    if digest.hexdigest() != str(pointer.get("source_sha256") or ""):
        raise DocumentStateError(SOURCE_CHANGED, "selected source bytes changed")
    document = read_parse_revision(
        subject_id,
        material_id,
        str(pointer["parse_revision"]),
        expected_artifact_sha256=str(pointer.get("artifact_sha256") or "") or None,
    )
    if (
        document["source_sha256"] != str(pointer.get("source_sha256") or "")
        or document["material_revision"] != str(pointer.get("material_revision") or "")
    ):
        raise DocumentStateError(ARTIFACT_INVALID, "pin and parse revision disagree")
    return document


def asset_path(
    subject_id: str,
    material_id: str,
    parse_revision: str,
    asset_id: str,
) -> Path:
    """Resolve one declared asset name inside the revision's own directory.

    The identifier is opaque and cannot contain a separator. The caller still
    verifies that the document declares it, that the file is regular (not a
    symlink) and that its digest matches before serving bytes.
    """

    if not isinstance(asset_id, str) or contracts.ASSET_ID_RE.fullmatch(asset_id) is None:
        raise DocumentStateError(NOT_FOUND, "asset id is invalid")
    root = assets_dir(subject_id, material_id, parse_revision)
    path = json_store.confined(root, root / asset_id)
    if path.is_symlink() or not path.is_file():
        raise DocumentStateError(NOT_FOUND, "asset is missing")
    return path


def write_state(subject_id: str, materials: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Write one validated pointer state after an explicit adoption decision.

    This is intentionally not reachable from a GET. Callers must hold the
    subject write lease and include the document-state write in their rollback
    set together with every coupled text pointer and receipt.
    """

    pointers = {str(key): dict(value) for key, value in materials.items()}
    from deeptutor.subjects.workbench_contracts import utc_now

    payload = {
        "schema_version": SCHEMA_VERSION,
        "revision": contracts.document_state_revision(pointers),
        "materials": pointers,
        "updated_at": utc_now(),
    }
    validated = contracts.validate_document_state(payload)
    path = state_path(subject_id)
    json_store.atomic_write_object(path, validated)
    return validated


def export_projection(subject_id: str) -> dict[str, Any]:
    """Current adopted revisions only; never scan private or unadopted files."""

    state = read_state(subject_id)
    revisions: list[dict[str, Any]] = []
    for material_id, pointer in sorted(state["materials"].items()):
        document = read_parse_revision(
            subject_id,
            material_id,
            str(pointer["parse_revision"]),
            expected_artifact_sha256=str(pointer.get("artifact_sha256") or "") or None,
        )
        if (
            document["material_revision"] != str(pointer.get("material_revision") or "")
            or document["source_sha256"] != str(pointer.get("source_sha256") or "")
        ):
            raise DocumentStateError(
                ARTIFACT_INVALID, "exported revision and pointer disagree"
            )
        revisions.append(document)
    return {
        "schema_version": SCHEMA_VERSION,
        "state": state,
        "revisions": revisions,
    }


def text_blocks(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The non-empty, referenceable text projection for legacy consumers."""

    # Quality analysis records its findings at document level. Carry only
    # explicitly located findings into the legacy block projection, without
    # mutating the sealed candidate or assigning page-wide warnings to every
    # formula on that page.
    by_block: dict[str, list[dict[str, Any]]] = {}
    for issue in document.get("issues") or []:
        if not isinstance(issue, Mapping):
            continue
        for block_id in issue.get("block_ids") or []:
            by_block.setdefault(block_id, []).append(dict(issue))
    blocks = []
    for block in document.get("blocks") or []:
        projected = dict(block)
        issues = list(block.get("issues") or [])
        for issue in by_block.get(block.get("block_id"), []):
            if issue not in issues:
                issues.append(issue)
        projected["issues"] = issues
        blocks.append(projected)
    return text_projection(blocks)


def quality_pages(document: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Project adopted coverage/issues onto the legacy page-quality shape."""

    from deeptutor.services.parsing.recognition_quality import QUALITY_VERSION
    from deeptutor.subjects.learning.quality_policy import recognition_issues

    issues = recognition_issues(document)
    blocks = [dict(row) for row in document.get("blocks") or [] if isinstance(row, Mapping)]
    rows: list[dict[str, Any]] = []
    for unit in (document.get("coverage") or {}).get("units") or []:
        page = unit.get("page")
        slide = unit.get("slide")
        unit_blocks = [
            block
            for block in blocks
            if (page is not None and block.get("page") == page)
            or (slide is not None and block.get("slide") == slide)
        ]
        text = "\n".join(str(block.get("text") or "") for block in unit_blocks)
        replacements = text.count("\ufffd")
        unit_issues = [issue for issue in issues if (page is not None and issue.get("page") == page)
                       or (slide is not None and issue.get("slide") == slide)]
        hard = [row for row in unit_issues if row.get("severity") in {"warning", "error"}]
        state = str(unit.get("state") or "")
        status = {
            "recognized": "needs_review" if hard else "complete",
            "needs_review": "needs_review",
            "unprocessed": "unreadable",
            "failed": "unreadable",
            "empty_confirmed": "empty",
            "unsupported": "unreadable",
        }.get(state, "unreadable")
        reason = ""
        if hard:
            reason = str(hard[0].get("code") or "")
        elif state == "unprocessed":
            reason = "unprocessed_visual"
        elif state == "failed":
            reason = "missing_page"
        elif state == "unsupported":
            reason = "unsupported"
        rows.append(
            {
                "page": page if type(page) is int else None,
                "page_idx": page - 1 if type(page) is int else None,
                "slide": slide if type(slide) is int else None,
                "chars": len(text),
                "replacement_count": replacements,
                "replacement_ratio": round(replacements / max(1, len(text)), 6),
                "empty": not bool(text),
                "has_visual_content": any(
                    block.get("kind") in {"image", "chart"} for block in unit_blocks
                ),
                "status": status,
                "reason": reason,
                "private_use_count": sum(
                    1 for char in text if unicodedata.category(char) == "Co"
                ),
                "quality_version": str((document.get("engine_request") or {}).get("quality_version") or ""),
                "evaluated_quality_version": QUALITY_VERSION,
                "reasons": [row["code"] for row in hard],
                "strategy": "document-recognition-v2",
            }
        )
    return rows


def quality_signature(document: Mapping[str, Any]) -> str:
    payload = {
        "artifact_sha256": document.get("artifact_sha256"),
        "quality": document.get("quality"),
        "quality_version": (document.get("engine_request") or {}).get("quality_version"),
        "coverage": document.get("coverage"),
        "issues": document.get("issues"),
    }
    return hashlib.sha256(
        json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


__all__ = [
    "ARTIFACT_INVALID",
    "ASSETS_DIR",
    "DOCUMENT_NAME",
    "DocumentStateError",
    "EMPTY_STATE_REVISION",
    "MANIFEST_NAME",
    "NOT_FOUND",
    "REVISIONS_DIR",
    "SCHEMA_VERSION",
    "SOURCE_CHANGED",
    "STATE_NAME",
    "assets_dir",
    "document_path",
    "pinned_revision",
    "pointer_for",
    "pointer_matches",
    "quality_pages",
    "quality_signature",
    "read_parse_revision",
    "read_state",
    "seal_manifest",
    "revision_dir",
    "revisions_root",
    "state_exists",
    "state_path",
    "text_blocks",
]
