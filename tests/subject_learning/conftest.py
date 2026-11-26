"""Reusable SL-01 isolation fixtures and evidence guardrails.

No fixture here weakens the existing phase-1 network guard or copies real
settings.  These helpers are for later subject-learning cards as well:

* temporary home/subject trees via ``tests.phase1.helpers.isolated_runtime``;
* local fake parser/embedding/LLM/rerank services with an explicit call/budget
  ledger and fault injection (never a fallback provider);
* a path-confinement guard for protected trees and evidence output;
* a fresh evidence directory + SHA256 manifest writer.

There is deliberately no autouse fixture: existing suites keep their own
isolation, while subject-learning tests opt in explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any, Iterator, Mapping, Sequence
import uuid

import pytest

from tests.phase1 import helpers

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_ROOT = REPO_ROOT / ".phase1-evidence"


class IsolationGuardError(RuntimeError):
    """A test tried to write outside its disposable/confinement boundary."""


class FakeServiceError(RuntimeError):
    """A deterministic injected service fault; callers must not fall back."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"fixture_{code}")


@dataclass
class FakeBudget:
    """Thread-safe test ledger; zero input limit retains the unlimited default."""

    max_calls: int = 20
    max_input_tokens: int = 0
    max_output_tokens: int = 4096
    calls: int = 0
    reserved_input_tokens: int = 0
    reserved_output_tokens: int = 0
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        for name in ("max_calls", "max_input_tokens", "max_output_tokens", "calls", "reserved_input_tokens", "reserved_output_tokens"):
            self._validate_count(name, getattr(self, name))

    @staticmethod
    def _validate_count(name: str, value: int) -> None:
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")

    def reserve(self, *, input_tokens: int = 0, output_tokens: int = 0) -> None:
        self._validate_count("input_tokens", input_tokens)
        self._validate_count("output_tokens", output_tokens)
        with self._lock:
            if self.calls + 1 > self.max_calls:
                raise FakeServiceError("budget_exhausted")
            if self.reserved_input_tokens + input_tokens > self.max_input_tokens and self.max_input_tokens:
                raise FakeServiceError("budget_exhausted")
            if self.reserved_output_tokens + output_tokens > self.max_output_tokens:
                raise FakeServiceError("budget_exhausted")
            self.calls += 1
            self.reserved_input_tokens += input_tokens
            self.reserved_output_tokens += output_tokens


@dataclass
class FakeCall:
    kind: str
    status: str
    input_units: int
    output_units: int
    model: str | None = None
    detail: str = ""


@dataclass
class FakeServices:
    """Deterministic, offline stand-ins used only by tests.

    A real protocol service is never contacted; a fault is surfaced as
    :class:`FakeServiceError` and never triggers a second provider.
    """

    budget: FakeBudget = field(default_factory=FakeBudget)
    calls: list[FakeCall] = field(default_factory=list)

    def _record(self, kind: str, status: str, input_units: int = 0, output_units: int = 0, *, model: str | None = None, detail: str = "") -> None:
        self.calls.append(FakeCall(kind, status, input_units, output_units, model, detail))

    @property
    def call_count(self) -> int:
        return len(self.calls)

    def parse(self, data: bytes, *, fault: str | None = None) -> list[dict[str, Any]]:
        if not isinstance(data, bytes):
            raise TypeError("parser input must be bytes")
        self.budget.reserve(input_tokens=len(data))
        if fault in ("timeout", "malformed", "unsupported"):
            self._record("parser", "failed", len(data), 0, detail=fault)
            raise FakeServiceError(fault)
        text = data.decode("utf-8", errors="replace")
        rows = [
            {"id": f"fake_blk_{index}", "text": line, "page": 1}
            for index, line in enumerate(part for part in text.splitlines() if part.strip())
        ]
        self._record("parser", "ok", len(data), len(rows))
        return rows

    def embed(self, texts: Sequence[str], *, fault: str | None = None) -> list[list[float]]:
        self.budget.reserve(input_tokens=sum(len(text) for text in texts), output_tokens=8 * len(texts))
        if fault in ("timeout", "malformed", "wrong_dimension"):
            self._record("embedding", "failed", sum(len(text) for text in texts), 0, model="fixture-embed", detail=fault)
            raise FakeServiceError(fault)
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vectors.append([round(byte / 255.0, 6) for byte in digest[:8]])
        self._record("embedding", "ok", sum(len(text) for text in texts), len(vectors), model="fixture-embed")
        return vectors

    def complete(self, prompt: str, *, max_tokens: int = 32, fault: str | None = None) -> str:
        self.budget.reserve(input_tokens=len(prompt), output_tokens=max_tokens)
        if fault in ("timeout", "malformed", "empty"):
            self._record("llm", "failed", len(prompt), 0, model="fixture-llm", detail=fault)
            raise FakeServiceError(fault)
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:24]
        response = f"FIXTURE_ONLY:{digest}"
        self._record("llm", "ok", len(prompt), len(response), model="fixture-llm")
        return response

    def rerank(self, request: Mapping[str, Any], *, fault: str | None = None) -> dict[str, Any]:
        from deeptutor.subjects.learning import contracts

        validated = contracts.validate_rerank_request(request)
        self.budget.reserve(
            input_tokens=sum(candidate["estimated_tokens"] for candidate in validated["candidates"]),
            output_tokens=len(validated["candidates"]),
        )
        if fault in ("timeout", "malformed", "invalid_index", "nan"):
            self._record("rerank", "failed", sum(c["estimated_tokens"] for c in validated["candidates"]), 0, model=validated["model_id"], detail=fault)
            raise FakeServiceError(fault)
        items = [
            {"candidate_id": candidate["candidate_id"], "score": float(index + 1)}
            for index, candidate in enumerate(validated["candidates"])
        ]
        result = contracts.validate_rerank_result(
            {"status": "ok", "items": items, "degraded_reasons": [], "allow_subset": False},
            request=validated,
        )
        self._record("rerank", "ok", sum(c["estimated_tokens"] for c in validated["candidates"]), len(items), model=validated["model_id"])
        return result


def assert_confined(root: Path, path: Path) -> Path:
    """Reject a path that escapes or traverses a symlink under *root*."""
    root = Path(root)
    path = Path(path)
    if root.is_symlink():
        raise IsolationGuardError("trusted root is a symlink")
    try:
        relative = path.relative_to(root)
    except ValueError:
        raise IsolationGuardError("path is outside the trusted root") from None
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise IsolationGuardError("path component is a symlink")
    resolved_root = root.resolve()
    resolved = path.resolve()
    if resolved != resolved_root and resolved_root not in resolved.parents:
        raise IsolationGuardError("path escapes the trusted root")
    return path


class ProtectedTree:
    """A disposable sentinel tree used to prove no real path receives writes."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.sentinel = self.root / "sentinel.txt"
        self.sentinel.write_text("do-not-touch\n", encoding="utf-8")

    def write(self, target: str, value: bytes) -> Path:
        path = assert_confined(self.root, self.root / target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
        return path

    def digest(self) -> str:
        return hashlib.sha256(self.sentinel.read_bytes()).hexdigest()


def new_evidence_dir(base: Path, *, label: str) -> Path:
    """Create a fresh directory; never reuse or write outside the base."""
    base = Path(base)
    if base.resolve().is_relative_to(REPO_ROOT) and not base.resolve().is_relative_to(EVIDENCE_ROOT):
        raise IsolationGuardError("evidence base inside the repository must be under .phase1-evidence")
    run_dir = base / "runs" / f"{label}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    run_dir.mkdir(parents=True, exist_ok=False)
    return run_dir


class EvidenceManifest:
    """Write a small SHA256-addressed manifest after files are complete."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.entries: list[dict[str, Any]] = []
        self.written = False

    def add(
        self,
        name: str,
        path: Path,
        *,
        status: str,
        command: str = "",
        exit_code: int | None = None,
        kind: str = "test",
    ) -> dict[str, Any]:
        if self.written:
            raise IsolationGuardError("manifest is sealed")
        path = Path(path)
        entry = {
            "name": name,
            "kind": kind,
            "status": status,
            "command": command,
            "exit_code": exit_code,
            "path": str(path),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
        }
        self.entries.append(entry)
        return entry

    def write(self, filename: str = "manifest.json", *, extra: Mapping[str, Any] | None = None) -> Path:
        if self.written:
            raise IsolationGuardError("manifest is already sealed")
        payload = {
            "schema_version": 1,
            "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
            "read_only_source": True,
            "entries": self.entries,
            **(dict(extra) if extra else {}),
        }
        target = self.directory / filename
        target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.written = True
        return target


# ---------------------------------------------------------------------------
# Fixtures (explicit opt-in; do not alter existing suites)
# ---------------------------------------------------------------------------
@pytest.fixture
def sl01_runtime(tmp_path: Path) -> Iterator[Path]:
    with helpers.isolated_runtime(tmp_path, guard_network=True) as root:
        yield root


@pytest.fixture
def sl01_subjects(sl01_runtime: Path):
    return helpers.make_subject(sl01_runtime, "SL01科目A"), helpers.make_subject(sl01_runtime, "SL01科目B")


@pytest.fixture
def sl01_fake_services() -> FakeServices:
    return FakeServices()


@pytest.fixture
def sl01_evidence_dir(tmp_path: Path) -> Path:
    base = Path(os.environ.get("SL01_EVIDENCE_DIR", str(tmp_path / "evidence")))
    return new_evidence_dir(base, label="sl01-fixture")


@pytest.fixture
def sl01_evidence_manifest(sl01_evidence_dir: Path) -> EvidenceManifest:
    return EvidenceManifest(sl01_evidence_dir)


# ---------------------------------------------------------------------------
# SL-06 deterministic six-discipline corpus
# ---------------------------------------------------------------------------
def seed_published_retrieval(subject_id, records, generation):
    """Seed an already published synthetic corpus, including its text proof.

    This is a query benchmark fixture, not evidence of running an index worker.
    New-upload integration tests must use the actual explicit build instead.
    """
    from deeptutor.subjects import index_publications, material_manifest, material_text, uploads

    for kb_name in sorted({record['kb_name'] for record in records}):
        directory = uploads.kb_paths(subject_id, kb_name, create=False)[0]
        material_text.prepare_index_source(subject_id, kb_name)
        source = material_text.read_index_source(directory, subject_id=subject_id, kb_name=kb_name)
        state = material_manifest.load_index_state(directory, subject_id=subject_id, kb_name=kb_name)
        material_manifest.save_index_state(directory, {**state, 'text_set_digest': source['text_set_digest']})
    index_publications.publish(subject_id, 'retrieval',
        [index_publications.manifest_row(subject_id, row) for row in records], generation=generation)


def seed_sl06_benchmark(root: Path) -> dict[str, Any]:
    """Materialize the frozen SL-01 text as real product materials.

    The original physical formats are deliberately not used for the B-layer
    retrieval benchmark: parsing/OCR quality is a separate C-layer claim. Every
    authored block becomes a current effective-text revision with its frozen
    block id, so only retrieval/filter/expansion are exercised.
    """
    import json as _json

    from deeptutor.subjects import material_catalog, material_manifest, material_text, store

    fixture_root = Path(__file__).resolve().parent / "fixtures"
    corpus = _json.loads((fixture_root / "corpus.json").read_text(encoding="utf-8"))
    queries = _json.loads((fixture_root / "queries.json").read_text(encoding="utf-8"))
    role_kind = {
        "primary": "textbook",
        "reference": "ppt",
        "practice": "assignment",
        "assessment": "past_exam",
    }
    by_discipline: dict[str, list[dict[str, Any]]] = {}
    for document in corpus["documents"]:
        by_discipline.setdefault(document["discipline"], []).append(document)

    subjects: dict[str, dict[str, Any]] = {}
    for discipline in ("science", "computer", "business", "humanities", "law", "language"):
        subject = store.create_subject(f"SL06 {discipline} benchmark")
        subject_id = subject["id"]
        subject_root = store.subject_dir(subject_id)
        catalog_rows: list[dict[str, Any]] = []
        pointers: dict[str, dict[str, str]] = {}
        kb_config: dict[str, Any] = {"knowledge_bases": {}}
        for document in by_discipline[discipline]:
            kind = role_kind[document["role"]]
            material_id = document["material_id"]
            filename = f"{material_id}.md"
            text = "\n\n".join(str(block["text"]) for block in document["blocks"]) + "\n"
            source_bytes = text.encode("utf-8")
            sha = hashlib.sha256(source_bytes).hexdigest()
            material_revision = material_catalog.material_revision_for(
                subject_id, kind, filename, sha
            )
            source_dir = subject_root / "materials" / kind
            source_dir.mkdir(parents=True, exist_ok=True)
            source_path = source_dir / filename
            source_path.write_bytes(source_bytes)
            catalog_rows.append(
                {
                    "material_id": material_id,
                    "subject_id": subject_id,
                    "revision": material_revision,
                    "filename": filename,
                    "kind": kind,
                    "representation": "document",
                    "sha256": sha,
                    "size_bytes": len(source_bytes),
                    "mime_type": "text/markdown",
                    "kb_name": f"kb-{material_id}",
                    "lecture_id": None,
                    "origin_material_id": None,
                    "index_state": "indexed",
                    "active_job_id": None,
                    "deleted": False,
                    "exam_year": None,
                    "term": None,
                    "created_at": "2026-11-07T00:00:00Z",
                    "updated_at": "2026-11-07T00:00:00Z",
                    "storage_path": f"materials/{kind}/{filename}",
                    "raw_path": f"knowledge_bases/kb-{material_id}/raw/{filename}",
                    "request_id": "",
                }
            )
            text_revision = "txtrev_" + hashlib.sha256(
                f"{subject_id}\0{material_id}\0{sha}".encode()
            ).hexdigest()[:24]
            blocks = [
                {
                    "id": str(block["block_id"]),
                    "text": str(block["text"]),
                    "source_block_id": str(block["block_id"]),
                    "source_range": None,
                    "page": block.get("page"),
                    "slide": block.get("slide"),
                    "section": block.get("section"),
                    "parser_position": None,
                    "char_range": None,
                    "quality_status": "complete",
                    "quality_reason": "",
                    "mapping": "exact",
                }
                for block in document["blocks"]
            ]
            revision_payload = {
                "schema_version": 1,
                "material_id": material_id,
                "text_revision": text_revision,
                "source_sha256": sha,
                "material_revision": material_revision,
                "parser_signature": "builtin-plain-text-v1",
                "base_text_revision": None,
                "origin": "parser",
                "blocks": blocks,
                "created_at": "2026-11-07T00:00:00Z",
                "content_sha256": material_text._revision_content(blocks),
                "restored_from_auto": False,
            }
            revision_dir = subject_root / "material_text_revisions" / material_id
            revision_dir.mkdir(parents=True, exist_ok=True)
            (revision_dir / f"{text_revision}.json").write_text(
                _json.dumps(revision_payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            pointers[material_id] = {
                "text_revision": text_revision,
                "effective_text_signature": "fixture:" + text_revision,
                "material_revision": material_revision,
                "source_sha256": sha,
                "updated_at": "2026-11-07T00:00:00Z",
            }

            kb_name = f"kb-{material_id}"
            kb_dir = subject_root / "knowledge_bases" / kb_name
            raw_dir = kb_dir / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            (raw_dir / filename).write_bytes(source_bytes)
            store.upsert_knowledge_record(
                subject_id, {"kb_name": kb_name, "type": kind, "status": "ready"}
            )
            kb_config["knowledge_bases"][kb_name] = {
                "status": "ready",
                "updated_at": "2026-11-07T00:00:00Z",
            }
            files = material_manifest.source_files(raw_dir)
            material_manifest.save_manifest(
                kb_dir,
                material_manifest.build_manifest(
                    subject_id=subject_id, kb_name=kb_name, files=files
                ),
            )
            material_manifest.save_index_state(
                kb_dir,
                {
                    "schema_version": 1,
                    "subject_id": subject_id,
                    "kb_name": kb_name,
                    "status": "ready",
                    "fingerprint": material_manifest.fingerprint(files),
                    "shape": material_manifest.shape(files),
                    "documents": len(files),
                    "task_id": None,
                    "updated_at": "2026-11-07T00:00:00Z",
                },
            )

        state = {
            "schema_version": 1,
            "revision": material_text._state_revision(pointers),
            "materials": pointers,
            "updated_at": "2026-11-07T00:00:00Z",
        }
        (subject_root / "subject_text_state.json").write_text(
            _json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        catalog = {
            "schema_version": 1,
            "revision": "matcat_" + hashlib.sha256(
                _json.dumps(catalog_rows, sort_keys=True).encode()
            ).hexdigest()[:24],
            "materials": catalog_rows,
        }
        (subject_root / "materials_catalog.json").write_text(
            _json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (subject_root / "knowledge_bases" / "kb_config.json").write_text(
            _json.dumps(kb_config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        seed_published_retrieval(subject_id, catalog_rows, 'synthetic-prior-index')
        subjects[discipline] = {
            "subject_id": subject_id,
            "root": subject_root,
            "materials": [row["material_id"] for row in catalog_rows],
            "kbs": [f"kb-{row['material_id']}" for row in catalog_rows],
        }
    return {"subjects": subjects, "corpus": corpus, "queries": queries}


@pytest.fixture
def sl06_benchmark(sl01_runtime: Path) -> dict[str, Any]:
    return seed_sl06_benchmark(sl01_runtime)
