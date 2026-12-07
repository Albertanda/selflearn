"""Durable rollback boundary for legacy index and canonical study publication.

The single-file canonical store is atomic by itself. A publication also changes
legacy consumers, so its previous bytes are saved before the first mutation.
Readers reject a pending transaction. Startup or the next explicit write
restores every previous file, then the saved window checkpoints allow retry.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import logging
import os

from deeptutor.subjects import json_store, store
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError

JOURNAL_FILE = "learning/study_publication_transaction.json"
FILES = ("study_index.json", "study_index_requests.json",
         "knowledge_points.json", "learning/sl05_knowledge.json",
         "material_pages.json", "subject_text_state.json", "subject_text_requests.json",
         "document_page_marks.json")
TEXTBOOK_FILES = ("subject_text_state.json", "subject_text_requests.json")
QUALITY_FILES = ("subject_text_state.json", "subject_text_requests.json", "learning_work/material_quality_candidates.json")
FIGURE_FILES = ("subject_text_state.json", "subject_text_requests.json", "learning_work/teaching_figure_decisions.json")
_WRITERS = ContextVar("study_publication_writer", default=frozenset())
logger = logging.getLogger(__name__)


def _path(subject_id, relative):
    root = store.subject_dir(subject_id)
    return json_store.confined(root, root / relative)


def assert_readable(subject_id):
    if subject_id not in _WRITERS.get() and _path(subject_id, JOURNAL_FILE).exists():
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, detail="学习发布等待恢复")


def _checksum(files):
    raw = json.dumps(files, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _remove_journal(subject_id):
    path = _path(subject_id, JOURNAL_FILE)
    path.unlink()
    descriptor = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def recover_pending(subject_id):
    """Called under the existing subject lock, before a new write starts."""
    if subject_id in _WRITERS.get():
        return
    path = _path(subject_id, JOURNAL_FILE)
    raw = json_store._read_text(path)
    if raw is None:
        return
    try:
        row = json.loads(raw)
        files = row["files"]
        if (set(row) != {"version", "files", "checksum"} or row["version"] != 1
                or set(files) not in (set(FILES), set(FILES[:7]), set(FILES[:4]), set(QUALITY_FILES), set(FIGURE_FILES), set(TEXTBOOK_FILES)) or row["checksum"] != _checksum(files)):
            raise ValueError("invalid publication recovery record")
        # Validate all saved bodies before overwriting any destination.
        values = {}
        for relative, text in files.items():
            if text is not None and not isinstance(text, str):
                raise ValueError("invalid saved publication")
            if text is not None:
                value = json_store._strict_loads(text, source=relative)
                if not isinstance(value, (dict, list)):
                    raise ValueError("invalid saved publication shape")
                if relative == "knowledge_points.json":
                    if not isinstance(value, list):
                        raise ValueError("invalid saved knowledge points")
                elif not isinstance(value, dict):
                    raise ValueError("invalid saved study object")
                values[relative] = value
            else:
                values[relative] = None
    except Exception as exc:
        raise WorkbenchError(WorkbenchCode.STORAGE_ERROR, cause=exc) from exc
    for relative, value in values.items():
        target = _path(subject_id, relative)
        if value is None:
            target.unlink(missing_ok=True)
            if target.parent.is_dir():
                descriptor = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
        elif isinstance(value, list):
            json_store.atomic_write_list(target, value)
        else:
            json_store.atomic_write_object(target, value)
    _remove_journal(subject_id)


@contextmanager
def transaction(subject_id, *, material_quality=False, teaching_figures=False, textbook=False):
    """Run inside the subject lock, never expose a partially published state."""
    if subject_id in _WRITERS.get():
        yield
        return
    recover_pending(subject_id)
    if textbook:
        paths = TEXTBOOK_FILES
    elif teaching_figures:
        paths = FIGURE_FILES
    elif material_quality:
        paths = QUALITY_FILES
    else:
        paths = FILES
    files = {name: json_store._read_text(_path(subject_id, name)) for name in paths}
    journal = _path(subject_id, JOURNAL_FILE)
    json_store.make_directory(journal.parent)
    json_store.atomic_write_object(journal, {"version": 1, "files": files, "checksum": _checksum(files)})
    token = _WRITERS.set(_WRITERS.get() | {subject_id})
    try:
        yield
    except BaseException:
        _WRITERS.reset(token)
        recover_pending(subject_id)
        raise
    else:
        _WRITERS.reset(token)
        _remove_journal(subject_id)


def recover_all_visible_workspaces():
    root = store.subjects_root()
    if not root.is_dir():
        return 0
    recovered = 0
    for child in sorted(root.iterdir()):
        if child.is_symlink() or not child.is_dir() or not store.is_valid_subject_id(child.name):
            continue
        if not (child / JOURNAL_FILE).exists():
            continue
        try:
            if store.get_subject(child.name) is None:
                continue
            with json_store.json_transaction(child):
                recover_pending(child.name)
            recovered += 1
        except Exception:
            logger.warning("Could not restore interrupted study publication", exc_info=True)
    return recovered
