"""Rollback cooperating learning JSON writes while their subject lock is held."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import tempfile

from deeptutor.subjects import json_store


@contextmanager
def rollback_files(paths):
    snapshots = {}
    for raw in paths:
        path = Path(raw)
        # Apply the existing trusted-root/symlink checks before taking bytes.
        text = json_store._read_text(path)
        snapshots[path] = None if text is None else (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    try:
        yield
    except BaseException:
        for path, original in snapshots.items():
            if original is None:
                path.unlink(missing_ok=True)
                continue
            body, mode = original
            if path.is_file() and not path.is_symlink() and path.read_bytes() == body:
                continue
            fd, name = tempfile.mkstemp(prefix=".learning-rollback-", dir=path.parent)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(body)
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.fchmod(handle.fileno(), mode)
                os.replace(name, path)
            finally:
                Path(name).unlink(missing_ok=True)
        raise
