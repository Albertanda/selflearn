"""Bounded legacy page-OCR plans and recoverable result checkpoints."""
from deeptutor.subjects import json_store, workbench_jobs
from deeptutor.subjects.learning import study_batches


def root(subject_id, job_id):
    directory = workbench_jobs.jobs_root(subject_id)
    return json_store.confined(directory, directory / job_id / "page-ocr")


def pages(subject_id, job_id, metadata):
    descriptor = metadata.get("page_batches")
    if descriptor is None:
        path = root(subject_id, job_id) / "pages.ref.json"
        text = json_store._read_text(path)
        descriptor = json_store._strict_loads(text, source=path) if text else None
    return ([row["page"] for row in study_batches.read_rows(root(subject_id, job_id), descriptor)]
            if descriptor else list(metadata.get("pages") or []))


def freeze_pages(subject_id, job_id, values):
    descriptor = study_batches.write_rows(root(subject_id, job_id), ({"page": p} for p in values))
    json_store.atomic_write_object(root(subject_id, job_id) / "pages.ref.json", descriptor)
    return descriptor


def results(subject_id, job_id, metadata, *, committed_only=False):
    path = root(subject_id, job_id) / "state.pending"
    text = None if committed_only else json_store._read_text(path)
    if text:
        metadata = {**metadata, **json_store._strict_loads(text, source=path)}
    descriptor = metadata.get("page_result_batches")
    return (list(study_batches.read_rows(root(subject_id, job_id), descriptor))
            if descriptor else list(metadata.get("results") or []))


def checkpoint(subject_id, job_id, values):
    directory = root(subject_id, job_id)
    json_store.make_directory(directory)
    descriptor = study_batches.write_rows(directory, values) if len(values) > 128 else None
    payload = {"results": [] if descriptor else list(values), "page_result_batches": descriptor}
    json_store.atomic_write_object(directory / "state.pending", payload)
    return payload


def published(subject_id, job_id):
    (root(subject_id, job_id) / "state.pending").unlink(missing_ok=True)
