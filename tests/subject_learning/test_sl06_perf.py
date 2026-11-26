"""SL-06 bounded scale checks: 1000 units, 64 libraries, candidate limits."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import statistics
import time

from deeptutor.subjects import kb_scope, material_catalog, material_manifest, material_text, store
from deeptutor.subjects.learning import retrieval_snapshot, retrieval_sources
from tests.phase1 import helpers


def _scale_subject(root: Path) -> str:
    created = store.create_subject("SL06 scale")
    subject_id = created["id"]
    subject_root = store.subject_dir(subject_id)
    catalog = []
    pointers = {}
    kb_config = {"knowledge_bases": {}}
    for material_index in range(20):
        material_id = f"mat_scale_{material_index:02d}"
        kind = "textbook" if material_index % 2 == 0 else "assignment"
        filename = f"{material_id}.md"
        blocks = [
            {
                "id": f"scale-{material_index:02d}-b{block_index:03d}",
                "text": f"scale material {material_index:02d} target token {material_index * 50 + block_index:04d}",
                "page": block_index + 1,
            }
            for block_index in range(50)
        ]
        text = "\n\n".join(block["text"] for block in blocks) + "\n"
        source_bytes = text.encode()
        digest = hashlib.sha256(source_bytes).hexdigest()
        revision = material_catalog.material_revision_for(subject_id, kind, filename, digest)
        directory = subject_root / "materials" / kind
        directory.mkdir(parents=True, exist_ok=True)
        (directory / filename).write_bytes(source_bytes)
        catalog.append({
            "material_id": material_id, "subject_id": subject_id, "revision": revision,
            "filename": filename, "kind": kind, "representation": "document",
            "sha256": digest, "size_bytes": len(source_bytes), "mime_type": "text/markdown",
            "kb_name": f"kb-{kind}", "lecture_id": None, "origin_material_id": None,
            "index_state": "indexed", "active_job_id": None, "deleted": False,
            "exam_year": None, "term": None, "created_at": "2026-11-07T00:00:00Z",
            "updated_at": "2026-11-07T00:00:00Z",
            "storage_path": f"materials/{kind}/{filename}",
            "raw_path": f"knowledge_bases/kb-{kind}/raw/{filename}", "request_id": "",
        })
        text_revision = "txtrev_" + hashlib.sha256(f"{subject_id}{material_id}{digest}".encode()).hexdigest()[:24]
        revision_doc = {
            "schema_version": 1, "material_id": material_id, "text_revision": text_revision,
            "source_sha256": digest, "material_revision": revision,
            "parser_signature": "builtin-plain-text-v1", "base_text_revision": None,
            "origin": "parser", "created_at": "2026-11-07T00:00:00Z",
            "content_sha256": "",
            "restored_from_auto": False,
            "blocks": [
                {**block, "source_block_id": block["id"], "source_range": None,
                 "slide": None, "section": None, "parser_position": None,
                 "char_range": None, "quality_status": "complete", "quality_reason": "",
                 "mapping": "exact"}
                for block in blocks
            ],
        }
        revision_doc["content_sha256"] = material_text._revision_content(revision_doc["blocks"])
        revision_dir = subject_root / "material_text_revisions" / material_id
        revision_dir.mkdir(parents=True, exist_ok=True)
        (revision_dir / f"{text_revision}.json").write_text(json.dumps(revision_doc), encoding="utf-8")
        pointers[material_id] = {
            "text_revision": text_revision, "effective_text_signature": text_revision,
            "material_revision": revision, "source_sha256": digest,
            "updated_at": "2026-11-07T00:00:00Z",
        }
        kb_name = f"kb-{kind}"
        kb_dir = subject_root / "knowledge_bases" / kb_name
        raw_dir = kb_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / filename).write_bytes(source_bytes)
        store.upsert_knowledge_record(subject_id, {"kb_name": kb_name, "type": kind, "status": "ready"})
        kb_config["knowledge_bases"][kb_name] = {"status": "ready", "updated_at": "2026-11-07T00:00:00Z"}
    for kind in ("textbook", "assignment"):
        kb_name = f"kb-{kind}"
        kb_dir = subject_root / "knowledge_bases" / kb_name
        files = material_manifest.source_files(kb_dir / "raw")
        material_manifest.save_manifest(
            kb_dir, material_manifest.build_manifest(subject_id=subject_id, kb_name=kb_name, files=files)
        )
        material_manifest.save_index_state(kb_dir, {
            "schema_version": 1, "subject_id": subject_id, "kb_name": kb_name,
            "status": "ready", "fingerprint": material_manifest.fingerprint(files),
            "shape": material_manifest.shape(files), "documents": len(files),
            "task_id": None, "updated_at": "2026-11-07T00:00:00Z",
        })
    (subject_root / "subject_text_state.json").write_text(json.dumps({
        "schema_version": 1, "revision": material_text._state_revision(pointers),
        "materials": pointers, "updated_at": "2026-11-07T00:00:00Z",
    }), encoding="utf-8")
    (subject_root / "materials_catalog.json").write_text(json.dumps({
        "schema_version": 1,
        "revision": "matcat_" + hashlib.sha256(json.dumps(catalog, sort_keys=True).encode()).hexdigest()[:24],
        "materials": catalog,
    }), encoding="utf-8")
    (subject_root / "knowledge_bases" / "kb_config.json").write_text(json.dumps(kb_config), encoding="utf-8")
    from tests.subject_learning.conftest import seed_published_retrieval
    seed_published_retrieval(subject_id, catalog, 'synthetic-scale-index')
    return subject_id


def test_thousand_units_and_warm_bm25_are_bounded(sl01_runtime: Path):
    subject_id = _scale_subject(sl01_runtime)
    started = time.perf_counter()
    snapshot = retrieval_snapshot.get_snapshot(subject_id, force=True)
    cold_ms = (time.perf_counter() - started) * 1000
    assert snapshot["source_unit_count"] == 1000
    assert len(snapshot["units"]) == 1000
    started = time.perf_counter()
    ranked = retrieval_snapshot.bm25_rank(snapshot, "target token 0500", limit=60)
    warm_ms = (time.perf_counter() - started) * 1000
    assert 1 <= len(ranked) <= 60
    assert all(unit_id.startswith("unit_") for unit_id in ranked)
    samples = []
    for _ in range(10):
        tick = time.perf_counter()
        retrieval_snapshot.bm25_rank(snapshot, "target token 0500", limit=60)
        samples.append((time.perf_counter() - tick) * 1000)
    samples.sort()
    payload = {
        "source_units": len(snapshot["units"]),
        "cold_snapshot_ms": round(cold_ms, 3),
        "first_bm25_ms": round(warm_ms, 3),
        "warm_bm25_p50_ms": round(statistics.median(samples), 3),
        "warm_bm25_p95_ms": round(samples[max(0, len(samples) - 2)], 3),
        "max_candidates": 60,
        "max_results": 20,
    }
    out_dir = Path(os.environ.get("SL01_EVIDENCE_DIR", str(Path.cwd() / "benchmark-output")))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sl06-scale-units.json").write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    assert cold_ms < 30_000 and warm_ms < 2_000, (cold_ms, warm_ms)


def test_sixty_four_library_cap_and_concurrency(sl06_benchmark, monkeypatch):
    subject_id = sl06_benchmark["subjects"]["science"]["subject_id"]
    names = [f"kb-{index:02d}" for index in range(70)]
    monkeypatch.setattr(kb_scope, "subject_kb_names", lambda _subject: names)
    monkeypatch.setattr(kb_scope, "subject_kb_warning_status", lambda *_args, **_kwargs: "ready")
    monkeypatch.setattr(kb_scope, "encode_subject_kb_ref", lambda subject, name: f"subject:kb:{subject}:{name}")
    monkeypatch.setattr(
        kb_scope,
        "resolve_kb_ref",
        lambda ref, **_kwargs: kb_scope.ResolvedSubjectKb(
            kb_ref=ref, name=ref.rsplit(":", 1)[-1], base_dir=Path("/tmp"),
            subject_id=subject_id, read_only=False, provider="llamaindex", status="ready",
        ),
    )
    state = {"active": 0, "max_active": 0}

    class Service:
        async def raw_candidates(self, query, kb_name, *, top_k=15):
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            try:
                await asyncio.sleep(0.01)
                return {
                    "status": "ok", "provider": "fixture", "signature": "sig", "generation": "gen",
                    "vector_available": True, "bm25_available": True, "degraded_reasons": [],
                    "candidates": [
                        {"path": "vector", "rank": rank, "chunk_id": f"{kb_name}-{rank}",
                         "text": f"{kb_name} {rank}", "source_revision": f"matrev_{kb_name}@txtrev_x@blk_{rank}",
                         "material_id": f"mat_{kb_name}", "block_id": f"blk_{rank}"}
                        for rank in (1, 2)
                    ],
                }
            finally:
                state["active"] -= 1

    result = asyncio.run(
        retrieval_sources.fetch_raw_candidates(
            subject_id, "anything", max_kbs=64, concurrency=4,
            service_factory=lambda _base, _provider: Service(),
        )
    )
    assert result["registered_kb_count"] == 70
    assert result["authorized_kb_count"] == 64
    assert result["queried_kb_count"] == 64
    assert result["omitted_kb_count"] == 6
    assert "kb_limit:64" in result["degraded_reasons"]
    assert len(result["candidates"]) <= retrieval_sources.MAX_CANDIDATES
    assert "candidate_limit:60" in result["degraded_reasons"]
    assert state["max_active"] <= 4
    scale = {
        "registered_kbs": result["registered_kb_count"],
        "authorized_kbs": result["authorized_kb_count"],
        "queried_kbs": result["queried_kb_count"],
        "omitted_kbs": result["omitted_kb_count"],
        "candidates": len(result["candidates"]),
        "candidate_limit": retrieval_sources.MAX_CANDIDATES,
        "max_concurrency": state["max_active"],
        "degraded_reasons": result["degraded_reasons"],
    }
    out_dir = Path(os.environ.get("SL01_EVIDENCE_DIR", str(Path.cwd() / "benchmark-output")))
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sl06-scale-kbs.json").write_text(json.dumps(scale, indent=2) + "\n", encoding="utf-8")
