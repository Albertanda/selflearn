"""Resumable physical-page parser batches; assets are content addressed."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from deeptutor.subjects import json_store
from deeptutor.subjects.workbench_errors import WorkbenchCode, WorkbenchError


def parse_pdf(api, subject_id, job_id, meta, record, source, work_dir, *, request, batch_size):
    import pymupdf

    with pymupdf.open(source) as doc:
        total = len(doc)
    pages = list(meta.get("pages") or []) if meta.get("scope") == "pages" else list(range(1, total + 1))
    origin = job_id
    # Only validated retry ancestors may supply completed checkpoints.
    if record.get("material_id"):
        current = api.workbench_jobs.read_job(subject_id, job_id)
        seen = set()
        while current.get("retry_of"):
            prior_id = current["retry_of"]
            if prior_id in seen:
                raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID)
            seen.add(prior_id)
            prior = api.workbench_jobs.read_job(subject_id, prior_id)
            old = prior.get("metadata") or {}
            if any(old.get(k) != meta.get(k) for k in ("material_id", "expected_source_sha256", "expected_effective_text_signature", "engine_request", "scope", "pages")):
                break
            origin, current = prior_id, prior
        root = api.store.subject_dir(subject_id) / api.WORK_DIR / "parse-batches" / origin
    else:
        root = work_dir / "parse-batches"
    json_store.make_directory(root)
    assets = root / "assets"
    json_store.make_directory(assets)
    blocks, markdown = [], []
    usage = {"parse_calls": 0, "cache_hits": 0, "fallback_calls": 0}
    source_sha = api._sha_file(source)
    for start in range(0, len(pages), batch_size):
        chunk = pages[start:start + batch_size]
        if record.get("material_id"):
            api._cancel_check(subject_id, job_id)
            api._verify_source(subject_id, record, expected_revision=meta["expected_material_revision"], expected_sha=source_sha)
        identity = hashlib.sha256(json.dumps({"source": source_sha, "request": request, "pages": chunk}, sort_keys=True).encode()).hexdigest()
        manifest = json_store.confined(root, root / (identity + ".json"))
        text = json_store._read_text(manifest)
        if text is not None:
            saved = json_store._strict_loads(text, source=manifest)
            body = saved.get("body")
            if not isinstance(body, dict) or hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest() != saved.get("sha256"):
                raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="parse checkpoint is corrupt")
            for asset in body["assets"]:
                data = json_store.confined(assets, assets / asset).read_bytes()
                if hashlib.sha256(data).hexdigest() != Path(asset).stem:
                    raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="parse batch asset changed")
            usage["cache_hits"] += 1
        else:
            parsed = api._parse_once(subject_id, job_id, {**meta, "scope": "pages", "pages": chunk, "force": True}, record, source, work_dir,
                                     request=request, phase=f"batch-{start:06d}-{identity[:8]}")
            mapped, declared = [], set()
            for raw in parsed.get("blocks") or []:
                row = dict(raw)
                index = row.get("page_idx")
                if type(index) is int and 0 <= index < len(chunk):
                    row["page_idx"] = chunk[index] - 1
                elif type(row.get("page")) is int and 1 <= row["page"] <= len(chunk):
                    row["page"] = chunk[row["page"] - 1]
                else:
                    raise WorkbenchError(WorkbenchCode.DOC_ARTIFACT_INVALID, detail="parser batch has no physical page")
                image = row.get("img_path")
                if image:
                    source_root = Path(parsed["asset_dir"])
                    original = Path(image)
                    original = json_store.confined(source_root, original if original.is_absolute() else source_root / original)
                    data = original.read_bytes()
                    name = hashlib.sha256(data).hexdigest() + original.suffix.lower()
                    target = json_store.confined(assets, assets / name)
                    if not target.exists():
                        api._atomic_bytes(target, data)
                    row["img_path"] = name
                    declared.add(name)
                mapped.append(row)
            if api._sha_file(source) != source_sha:
                raise WorkbenchError(WorkbenchCode.DOC_SOURCE_CHANGED)
            if record.get("material_id"):
                api._cancel_check(subject_id, job_id)
                api._verify_source(subject_id, record, expected_revision=meta["expected_material_revision"], expected_sha=source_sha)
            body = {"blocks": mapped, "markdown": str(parsed.get("markdown") or ""), "assets": sorted(declared)}
            digest = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            json_store.atomic_write_object(manifest, {"body": body, "sha256": digest})
            for key, value in (parsed.get("usage") or {}).items():
                usage[key] = usage.get(key, 0) + int(value)
            if record.get("material_id"):
                api.workbench_jobs.update_job(subject_id, job_id, mutate=lambda row: {
                    **row, "progress": {**row["progress"], "processed": start + len(chunk)},
                    "metadata": {**row.get("metadata", {}), "parse_batch_checkpoint": {"origin_job_id": origin, "processed": start + len(chunk), "total": len(pages)}},
                })
        blocks.extend(body["blocks"])
        markdown.append(body["markdown"])
    return {"markdown": "\n\n".join(markdown), "blocks": blocks, "asset_dir": assets, "workdir": root,
            "cache_hit": False, "local_to_original": None, "usage": usage,
            "batch_count": (len(pages) + batch_size - 1) // batch_size}
