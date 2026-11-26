"""Presentation notes remain readable through the SL semantics projection."""

import uuid

import pytest

from deeptutor.subjects.learning import contracts
from tests.subject_learning.test_sl_04_02 import (
    _material,
)
from tests.subject_learning.test_sl_04_02 import (
    _reset_uploads as _reset_uploads,
)
from tests.subject_learning.test_sl_04_02 import (
    client as client,
)
from tests.subject_learning.test_sl_04_02 import (
    no_worker as no_worker,
)
from tests.subject_learning.test_sl_04_02 import (
    runtime as runtime,
)
from tests.subject_learning.test_sl_04_02 import (
    subject as subject,
)


@pytest.mark.parametrize("note", ["第一行\n\t第二行", "文" * 4000], ids=["multiline", "max_length"])
def test_saved_presentation_note_survives_material_reads(client, subject, no_worker, note):
    material = _material(client, subject, "notes.txt")
    base = f"/api/v1/subjects/{subject.subject_id}"
    revision = client.get(f"{base}/material-items").json()["revision"]
    response = client.patch(
        f"{base}/materials/{material['material_id']}/presentation",
        json={
            "request_id": str(uuid.uuid4()),
            "expected_meta_revision": revision,
            "display_name": "有备注的资料",
            "note": note,
        },
    )
    assert response.status_code == 200, response.text
    listed = client.get(f"{base}/materials?limit=100")
    assert listed.status_code == 200, listed.text
    row = next(
        row for row in listed.json()["items"] if row["material_id"] == material["material_id"]
    )
    assert row["presentation"]["note"] == note
    detail = client.get(f"{base}/materials/{material['material_id']}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["presentation"]["note"] == note
    semantics = client.get(f"{base}/learning/material-semantics")
    assert semantics.status_code == 200, semantics.text
    assert semantics.json()["materials"][material["material_id"]]["note"] == note


@pytest.mark.parametrize("note", ["x" * 4001, "unsafe\x00text"])
def test_note_contract_still_rejects_oversize_or_control_characters(note):
    value = {
        "material_id": "mat_notes",
        "role": "unspecified",
        "role_source": "default",
        "note": note,
        "bindings": [],
        "revision": "meta_notes",
    }
    with pytest.raises(contracts.ContractViolation):
        contracts.validate_material_learning_meta(value)
