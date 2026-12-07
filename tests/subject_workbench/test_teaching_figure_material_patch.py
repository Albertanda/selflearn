"""Figure-only editions may reuse a long server-owned body without opening the edit API."""

import uuid

import pytest

from deeptutor.subjects import material_text as mt
from deeptutor.subjects.workbench_errors import WorkbenchError
from tests.subject_workbench.test_text1_revisions import _release, _upload


def test_limited_figure_patch_keeps_original_sections_and_bounds(
    wb_client, wb_subject, no_worker, monkeypatch
):
    record = _upload(
        wb_client,
        wb_subject,
        [("sections.md", b"ordinary source paragraph " * 64, "text/markdown")],
    )[0]
    _release(wb_subject)
    sid, mid = wb_subject.subject_id, record["material_id"]

    def args(effective):
        return dict(
            request_id=str(uuid.uuid4()),
            expected_material_revision=record["revision"],
            expected_text_revision=effective["text_revision"],
            base_signature=effective["effective_text_signature"],
        )

    base = mt.resolve_material_text(sid, mid)
    rows = base["blocks"]
    assert base["total_chars"] > 256
    monkeypatch.setattr(mt, "MAX_CODEPOINTS", 256)
    monkeypatch.setattr(mt, "MAX_BYTES", 1024)
    fid = "teaching-figure:" + "a" * 64
    figure = dict(
        rows[0],
        id=fid,
        text="Target x ≈ 3. See figure on p. 1.",
        source_block_id="chart-1",
        mapping="quality_region",
        page=1,
    )
    kwargs = {"_figure_patch": (record["sha256"], frozenset([fid]))}
    with pytest.raises(WorkbenchError):
        mt.save_material_text(
            sid, mid, **args(base), blocks=[{"id": x["id"], "text": x["text"]} for x in rows]
        )
    with pytest.raises(WorkbenchError):
        mt.save_material_text(sid, mid, **args(base), blocks=rows, _quality_blocks=True)
    with pytest.raises(WorkbenchError):
        mt.save_material_text(
            sid, mid, **args(base), blocks=[figure], _figure_patch=("x", frozenset([fid]))
        )
    with pytest.raises(WorkbenchError):
        mt.save_material_text(
            sid, mid, **args(base), blocks=[dict(figure, id=rows[0]["id"])], **kwargs
        )
    before = args(base)
    ack = mt.save_material_text(sid, mid, **before, blocks=[figure], **kwargs)
    assert mt.save_material_text(sid, mid, **before, blocks=[figure], **kwargs)["duplicate"]
    new = mt.resolve_material_text(sid, mid)
    assert new["blocks"] == [*rows, figure]
    edition = mt.read_revision(sid, mid, ack["text_revision"])
    assert edition["parser_signature"] == base["parser_signature"]
    assert mt.read_revision(sid, mid, edition["base_text_revision"])["blocks"] == rows
    with pytest.raises(WorkbenchError):
        mt.save_material_text(sid, mid, **args(base), blocks=[], **kwargs)
    mt.save_material_text(sid, mid, **args(new), blocks=[], **kwargs)
    assert mt.resolve_material_text(sid, mid)["blocks"] == rows


def test_figure_patch_preserves_existing_manual_readings(wb_client, wb_subject, no_worker):
    record = _upload(wb_client, wb_subject, [("notes.md", b"parser text", "text/markdown")])[0]
    _release(wb_subject)
    sid, mid = wb_subject.subject_id, record["material_id"]

    def save(blocks, **extra):
        state = mt.resolve_material_text(sid, mid)
        return mt.save_material_text(
            sid,
            mid,
            request_id=str(uuid.uuid4()),
            expected_material_revision=record["revision"],
            expected_text_revision=state["text_revision"],
            base_signature=state["effective_text_signature"],
            blocks=blocks,
            **extra,
        )

    first = mt.resolve_material_text(sid, mid)["blocks"][0]
    save([{"id": first["id"], "text": "Teacher-corrected caption."}])
    manual = mt.resolve_material_text(sid, mid)["blocks"]
    fid = "teaching-figure:" + "b" * 64
    new = dict(
        manual[0], id=fid, text="A to B", source_block_id="chart-2", mapping="quality_region"
    )
    patch = (record["sha256"], frozenset([fid]))
    save([new], _figure_patch=patch)
    assert mt.resolve_material_text(sid, mid)["blocks"] == [*manual, new]
    save([], _figure_patch=patch)
    assert mt.resolve_material_text(sid, mid)["blocks"] == manual
