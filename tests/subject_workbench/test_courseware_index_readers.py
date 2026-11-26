"""Both manual index readers must honor a partial courseware publication."""
import uuid

from deeptutor.subjects import courseware_drafts, courseware_publication, material_text, study_extract
from tests.subject_workbench.test_courseware_confirmation import course


def test_partial_courseware_is_the_only_index_text_and_resolves_to_physical_page(
    wb_client, wb_subject, no_worker
):
    sid, mid, rec, api = course(wb_client, wb_subject)
    first = wb_client.get(api).json()
    chosen = "Checked source, a = 2 (not alpha)."
    changed = courseware_drafts.edit_page(
        sid, mid, 1, expected_revision=first["revision"], text=chosen, resolve_symbol=True
    )
    receipt = courseware_drafts.publish(
        sid, mid, expected_revision=changed["revision"], request_id=str(uuid.uuid4()),
        accept_partial=True,
    )
    assert receipt["status"] == "partial"
    assert [p["page"] for p in receipt["pending"]] == [2]
    kb = rec["kb_name"]
    result = material_text.prepare_index_source(sid, kb, material_ids=[mid])
    manifest = material_text.read_index_source(result["manifest"].parent, subject_id=sid, kb_name=kb)
    included = [f for f in manifest["files"].values() if not f["excluded"]]
    assert len(included) == 1
    source = included[0]
    assert (source["material_id"], source["skip_parse"]) == (mid, True)
    revision = material_text.read_revision(sid, mid, source["text_revision"])
    known, gap = revision["blocks"]
    assert (known["page"], known["text"]) == (1, chosen) and not courseware_publication.guarded(known)
    assert gap["page"] == 2 and courseware_publication.guarded(gap)
    assert "presentation.pdf 第 2 页" in gap["text"] and "缺少可辨认的正文" in gap["text"]
    assert source["text"] == chosen + "\n\n" + gap["text"]
    assert [(b["block_id"], b["semantic_pending"]) for b in source["source_units"]] == [
        (known["id"], False), (gap["id"], True),
    ]
    learning = study_extract.source_materials(sid, [mid])
    assert len(learning) == 1 and learning[0]["text_revision"] == source["text_revision"]
    assert [(b["page"], b["text"]) for b in learning[0]["blocks"]] == [(1, chosen), (2, gap["text"])]
    assert courseware_publication.guarded(learning[0]["blocks"][1])
