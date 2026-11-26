"""Durable, verifiable work checkpoints for SL-03.

Only validated work is written.  A checkpoint is addressed by the dependency
signature from :mod:`deeptutor.subjects.learning.dependencies`, and the reader
requires both the stored signature and every recorded dependency signature to
match the caller's current values.  A structurally valid JSON file is not
enough: stale or half-written work falls back to a real recomputation.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

from deeptutor.subjects import json_store, store

SCHEMA_VERSION = 1
CHECKPOINT_VERSION = "sl03-work-checkpoint-v1"
WINDOW_DIR = "learning_work/checkpoints/windows"
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_SIGNATURE_RE = re.compile(r"^sig_[0-9a-f]{64}$")


def utc_now() -> str:
    from deeptutor.subjects.workbench_contracts import utc_now as _utc_now

    return _utc_now()


def _root(subject_id: str) -> Path:
    return store.subject_dir(subject_id)


def _safe_key(signature: str) -> str:
    if not isinstance(signature, str) or _SIGNATURE_RE.fullmatch(signature) is None:
        raise ValueError("invalid work signature")
    return signature[4:]


def window_path(subject_id: str, signature: str) -> Path:
    root = _root(subject_id)
    directory = json_store.confined(root, root / WINDOW_DIR)
    return json_store.confined(directory, directory / f"{_safe_key(signature)}.json")


def _dependency_map(rows: Sequence[Mapping[str, Any]] | Mapping[str, str] | None) -> dict[str, str]:
    if rows is None:
        return {}
    if isinstance(rows, Mapping):
        return {str(key): str(value) for key, value in rows.items()}
    return {
        str(row.get("unit_id")): str(row.get("signature") or "")
        for row in rows
        if isinstance(row, Mapping) and row.get("unit_id")
    }


def read_window(
    subject_id: str,
    signature: str,
    *,
    dependencies: Sequence[Mapping[str, Any]] | Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Read a validated window output, or ``None`` for any doubt.

    Corrupt, oversized, wrong-version, wrong-signature or dependency-mismatched
    files are treated as a cache miss.  The caller then recomputes and may
    replace the bad file atomically.
    """
    path = window_path(subject_id, signature)
    if not path.is_file() or path.is_symlink():
        return None
    try:
        if path.stat().st_size > MAX_OUTPUT_BYTES:
            return None
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if (
        payload.get("schema_version") != SCHEMA_VERSION
        or payload.get("checkpoint_version") != CHECKPOINT_VERSION
        or payload.get("kind") != "study_window"
        or payload.get("signature") != signature
    ):
        return None
    raw_deps = payload.get("dependencies")
    if not isinstance(raw_deps, list) or any(
        not isinstance(row, dict)
        or not isinstance(row.get("unit_id"), str) or not row["unit_id"]
        or not isinstance(row.get("signature"), str) or not row["signature"]
        for row in raw_deps
    ):
        return None
    stored_deps = _dependency_map(raw_deps)
    if len(stored_deps) != len(raw_deps):
        return None
    current_deps = _dependency_map(dependencies)
    if dependencies is not None and stored_deps != current_deps:
        return None
    output = payload.get("output")
    if not isinstance(output, dict):
        return None
    # The stored content hash binds the output bytes to the signature record.
    expected_hash = str(payload.get("output_sha256") or "")
    actual_hash = hashlib.sha256(
        json.dumps(output, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).hexdigest()
    if not expected_hash or expected_hash != actual_hash:
        return None
    return {
        key: payload[key]
        for key in (
            "signature",
            "output",
            "model_fingerprint",
            "strategy",
            "created_at",
            "dependencies",
        )
        if key in payload
    }


def write_window(
    subject_id: str,
    signature: str,
    output: Mapping[str, Any],
    *,
    dependencies: Sequence[Mapping[str, Any]] | Mapping[str, str] | None = None,
    model_fingerprint: str,
    strategy: str,
) -> dict[str, Any]:
    """Atomically persist one validated output.

    The caller must only pass output that already passed the real worker's
    source/schema validation.  This function adds no "best effort" success.
    """
    if not isinstance(output, Mapping):
        raise ValueError("checkpoint output must be an object")
    canonical = json.dumps(
        dict(output), ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    if len(canonical.encode("utf-8")) > MAX_OUTPUT_BYTES:
        raise ValueError("checkpoint output is too large")
    payload = {
        "schema_version": SCHEMA_VERSION,
        "checkpoint_version": CHECKPOINT_VERSION,
        "kind": "study_window",
        "signature": signature,
        "model_fingerprint": str(model_fingerprint),
        "strategy": str(strategy),
        "dependencies": [
            {"unit_id": key, "signature": value}
            for key, value in sorted(_dependency_map(dependencies).items())
        ],
        "output": json.loads(canonical),
        "output_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "created_at": utc_now(),
    }
    if len(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")) + 1 > MAX_OUTPUT_BYTES:
        raise ValueError("checkpoint is too large")
    path = window_path(subject_id, signature)
    json_store.make_directory(path.parent)
    json_store.atomic_write_object(path, payload)
    return {
        "signature": signature,
        "created_at": payload["created_at"],
        "dependencies": payload["dependencies"],
    }


def list_window_signatures(subject_id: str) -> list[str]:
    root = _root(subject_id)
    directory = json_store.confined(root, root / WINDOW_DIR)
    if not directory.is_dir():
        return []
    out: list[str] = []
    for path in sorted(directory.glob("*.json")):
        if path.is_symlink() or not path.is_file():
            continue
        if re.fullmatch(r"[0-9a-f]{64}", path.stem) is None:
            continue
        out.append("sig_" + path.stem)
    return out


def summary(subject_id: str, *, reused_windows: int = 0, computed_windows: int = 0) -> dict[str, Any]:
    return {
        "checkpoint_version": CHECKPOINT_VERSION,
        "stored_windows": len(list_window_signatures(subject_id)),
        "reused_windows": max(0, int(reused_windows)),
        "computed_windows": max(0, int(computed_windows)),
    }


__all__ = [
    "CHECKPOINT_VERSION",
    "SCHEMA_VERSION",
    "list_window_signatures",
    "read_window",
    "summary",
    "window_path",
    "write_window",
]
