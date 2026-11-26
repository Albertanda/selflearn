"""Resolve an image only through a current, cited canonical question source."""
import hashlib
from pathlib import Path

from PIL import Image

from deeptutor.services.parsing.recognition_normalize import text_projection
from deeptutor.subjects import (
    document_recognition,
    document_state,
    material_catalog,
    material_reader,
)
from deeptutor.subjects.learning import concepts, contracts
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

_IMAGE_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}


def resolve_part(subject_id: str, part: dict) -> tuple[Path, str, str]:
    asset_ref = part.get("asset_ref")
    if not isinstance(asset_ref, str) or contracts.ASSET_REF_RE.fullmatch(asset_ref) is None:
        raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
    for ref in part.get("source_refs") or []:
        if concepts._current_ref(subject_id, ref)["validity"] != "current":
            continue
        material_id = ref["material_id"]
        record, _, _ = material_catalog.find_material(subject_id, material_id)
        if record.get("deleted"):
            continue
        # Original uploaded images are content-addressed in the same asset
        # namespace as sealed document images. Never interpret the ID as a path.
        if Path(record.get("filename") or "").suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            source = material_reader.resolve_material_file(subject_id, record)
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            if asset_ref == f"asset_{digest}" and digest == record.get("sha256"):
                try:
                    with Image.open(source) as decoded:
                        mime = _IMAGE_FORMATS.get(decoded.format)
                        decoded.verify()
                except (OSError, ValueError):
                    continue
                if mime:
                    return source, mime, digest
        try:
            document = document_state.pinned_revision(subject_id, record)
            _, _, current_block = concepts._current_block(subject_id, material_id, ref["block_id"])
            original_id = current_block.get("source_block_id") or current_block["id"]
            cited = document and any(
                asset_ref in block.get("asset_ids", [])
                and any(row["id"] == original_id for row in text_projection([block]))
                for block in document.get("blocks", [])
            )
            if cited and any(row.get("asset_id") == asset_ref for row in document.get("assets") or []):
                return document_recognition.asset_response(
                    subject_id, material_id, document["parse_revision"], asset_ref)
        except (document_state.DocumentStateError, WorkbenchError):
            continue
    raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)


def response(subject_id: str, question_id: str, asset_ref: str) -> tuple[Path, str, str]:
    from deeptutor.subjects.learning import questions

    question = questions.get_question(subject_id, question_id)["question"]
    if question["validity"] != "current":
        raise WorkbenchError(WorkbenchCode.SOURCE_CHANGED)
    parts = [*question["statement_parts"], *question["conditions"],
             *(question.get("source_answer") or []), *(question.get("source_analysis") or [])]
    for child in question["subquestions"]:
        parts.extend(child["statement_parts"])
    for part in parts:
        if part.get("kind") == "image" and part.get("asset_ref") == asset_ref:
            return resolve_part(subject_id, part)
    raise WorkbenchError(WorkbenchCode.DOC_NOT_FOUND)
