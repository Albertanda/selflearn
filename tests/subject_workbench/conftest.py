"""Isolated fixtures for SUB-R1.

These tests never use a real subject, real model, or the developer's data
trees.  The runtime is redirected through the existing phase-1 harness; network
is blocked by default.  TestClient executes FastAPI background tasks inline, so
upload tests replace the worker with a recorder unless the test exercises the
real worker explicitly.
"""

from __future__ import annotations

from contextlib import contextmanager
import io
from pathlib import Path
from typing import Iterator

import pytest

from tests.phase1 import helpers


@pytest.fixture
def wb_runtime(tmp_path: Path) -> Iterator[Path]:
    with helpers.isolated_runtime(tmp_path) as root:
        yield root


@pytest.fixture
def wb_subject(wb_runtime: Path):
    return helpers.make_subject(wb_runtime, "工作台科目A", term="2026秋")


@pytest.fixture
def wb_subject_b(wb_runtime: Path):
    return helpers.make_subject(wb_runtime, "工作台科目B", term="2026秋")


@contextmanager
def workbench_client() -> Iterator[object]:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.api.routers import subject_workbench, subjects

    app = FastAPI()
    app.include_router(subjects.router, prefix="/api/v1/subjects")
    app.include_router(subject_workbench.router, prefix="/api/v1/subjects")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def wb_client(wb_runtime: Path) -> Iterator[object]:
    with workbench_client() as client:
        yield client


class Upload:
    def __init__(self, name: str, body: bytes) -> None:
        self.filename = name
        self._buffer = io.BytesIO(body)

    async def read(self, size: int = -1) -> bytes:
        return self._buffer.read(size)


@pytest.fixture
def no_worker(monkeypatch):
    calls: list[tuple[str, str]] = []

    async def _recorder(subject_id: str, job_id: str) -> None:
        calls.append((subject_id, job_id))

    monkeypatch.setattr(
        "deeptutor.subjects.material_mutations._schedule_worker",
        lambda _tasks, subject_id, job_id: _recorder(subject_id, job_id),
    )
    return calls


@pytest.fixture(autouse=True)
def _reset_uploads():
    from deeptutor.subjects import uploads

    uploads.reset_registry_for_tests()
    yield
    uploads.reset_registry_for_tests()
