import json
from pathlib import Path
import uuid

from deeptutor.subjects import material_manifest, uploads


def _upload(wb_client, sid, rev, name="第一章.txt", body=b"hello workbook\n", kind="textbook"):
    r = wb_client.post(
        f"/api/v1/subjects/{sid}/materials/upload",
        files=[("files", (name, body, "text/plain"))],
        data={"kind": kind, "request_id": str(uuid.uuid4()), "expected_revision": rev},
    )
    assert r.status_code == 202, r.text
    return r.json()


def test_subject_read_and_upload(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    r = wb_client.get(f"/api/v1/subjects/{sid}")
    assert r.status_code == 200, r.text
    assert r.json()["subject"]["name"] == "工作台科目A"
    rev = r.json()["revision"]
    assert rev.startswith("legacy:")
    body = _upload(wb_client, sid, rev)
    assert body["materials"][0]["filename"] == "第一章.txt"
    assert body["job"]["status"] == "queued"


def test_delete_removes_both_copies_and_tombstones(wb_client, wb_subject, no_worker):
    sid = wb_subject.subject_id
    rev = wb_client.get(f"/api/v1/subjects/{sid}").json()["revision"]
    body = _upload(wb_client, sid, rev)
    material = body["materials"][0]
    kb_dir = Path(wb_subject.knowledge_bases) / "textbook-kb"
    assert (Path(wb_subject.materials) / "textbook" / "第一章.txt").is_file()
    assert (kb_dir / "raw" / "第一章.txt").is_file()
    uploads.reset_registry_for_tests()
    r = wb_client.request(
        "DELETE",
        f"/api/v1/subjects/{sid}/materials/{material['material_id']}",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_revision": body["catalog_revision"],
            "expected_material_revision": material["revision"],
        },
    )
    assert r.status_code == 200, r.text
    deleted = r.json()
    assert deleted["deleted"] is True
    assert not (Path(wb_subject.materials) / "textbook" / "第一章.txt").exists()
    assert not (kb_dir / "raw" / "第一章.txt").exists()
    assert deleted["knowledge_state"] == "empty"
    listed = wb_client.get(f"/api/v1/subjects/{sid}/materials?kind=textbook").json()
    assert listed["items"] == []
    state = material_manifest.load_index_state(kb_dir, subject_id=sid, kb_name="textbook-kb")
    assert state["status"] == "error"
