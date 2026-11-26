"""Immutable, bounded batches for study plans and resumable leaf state.

A job publishes a descriptor only after all referenced files exist. Files are
content-addressed, so interrupted publication preserves the earlier descriptor.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from deeptutor.subjects import json_store
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

BATCH_SIZE = 128
_DIGEST = re.compile(r"^[0-9a-f]{64}$")


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _path(root: Path, digest: str) -> Path:
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习批次签名非法")
    return json_store.confined(root, root / (digest + ".json"))


def _read(root: Path, digest: str) -> dict:
    path = _path(root, digest)
    text = json_store._read_text(path)
    try:
        value = json_store._strict_loads(text, source=path)
        if not isinstance(value, dict) or _digest(value) != digest:
            raise ValueError("batch mismatch")
        return value
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习批次缺失或损坏", cause=exc) from exc


def _write(root: Path, value: dict) -> str:
    digest = _digest(value)
    path = _path(root, digest)
    if path.exists():
        _read(root, digest)
    else:
        json_store.make_directory(root)
        json_store.atomic_write_object(path, value)
    return digest


def write_rows(root: Path, rows: Iterable[Mapping[str, Any]]) -> dict:
    chunks = []
    pending = []
    total = 0
    for row in rows:
        pending.append(dict(row))
        if len(pending) == BATCH_SIZE:
            chunks.append({"sha256": _write(root, {"rows": pending}), "count": len(pending)})
            total += len(pending)
            pending = []
    if pending:
        chunks.append({"sha256": _write(root, {"rows": pending}), "count": len(pending)})
        total += len(pending)
    manifest = {"version": 1, "count": total, "batch_size": BATCH_SIZE, "batches": chunks}
    return {"sha256": _write(root, manifest), "count": total, "batch_size": BATCH_SIZE}


def _manifest(root: Path, descriptor: Mapping[str, Any]) -> dict:
    value = _read(root, descriptor.get("sha256"))
    if (value.get("version") != 1 or value.get("count") != descriptor.get("count")
            or value.get("batch_size") != BATCH_SIZE or descriptor.get("batch_size") != BATCH_SIZE
            or not isinstance(value.get("batches"), list)):
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习批次目录非法")
    counts = [row.get("count") for row in value["batches"]]
    if any(type(count) is not int or not 1 <= count <= BATCH_SIZE for count in counts) or sum(counts) != value["count"]:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习批次数量不一致")
    return value


def read_rows(root: Path, descriptor: Mapping[str, Any]) -> Iterator[dict]:
    for chunk in _manifest(root, descriptor)["batches"]:
        rows = _read(root, chunk["sha256"]).get("rows")
        if not isinstance(rows, list) or len(rows) != chunk["count"] or any(not isinstance(row, dict) for row in rows):
            raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习批次内容非法")
        yield from rows


class WindowBatches(Sequence):
    """Read at most one immutable window batch at a time during iteration."""
    def __init__(self, root: Path, descriptor: Mapping[str, Any]):
        self.root = root
        self.descriptor = dict(descriptor)

    def __len__(self):
        return self.descriptor["count"]

    def __iter__(self):
        return read_rows(self.root, self.descriptor)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return list(self)[index]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        for row_index, row in enumerate(self):
            if row_index == index:
                return row
        raise IndexError(index)
