"""Current-generation membership and publication admission regressions."""
import json

from deeptutor.subjects.learning import initial_publication as pub


def test_generation_drops_deleted_or_edited_prior_sources(monkeypatch, tmp_path):
    prior = {"material_id": "mat_old", "material_revision": "r1", "source_sha256": "a" * 64,
             "text_revision": "t1", "eligible_units": ["mat_old|page:1"], "omitted_units": []}
    artifact = tmp_path / "publication.json"
    artifact.write_text(json.dumps({"materials": {"mat_old": prior}}))
    class Publisher:
        def current(self):
            return {"generation": {"generation_id": "gen_old", "effective_text_manifest": {"mat_old": "t1"},
                "eligible_units": ["mat_old|page:1"], "omitted_units": []}, "pointer_revision": "p1"}
        def _artifact_path(self, *_args):
            return artifact
    monkeypatch.setattr(pub, "_publisher", lambda _: Publisher())
    monkeypatch.setattr(pub.material_catalog, "effective_materials", lambda *a, **k: ([], "s1", False))
    new = {**prior, "material_id": "mat_new", "eligible_units": ["mat_new|text"]}
    generation, context = pub._generation_payload("science", [new], created_at="2026-11-05T00:00:00Z")
    assert "mat_old" not in generation["effective_text_manifest"]
    assert "mat_old|page:1" not in generation["eligible_units"]
    assert "mat_old" not in context["artifact"]["materials"]


def test_cancelled_reuse_is_not_reported_as_success(monkeypatch):
    generation = {"generation_id": "gen_a", "effective_text_manifest": {}, "eligible_units": [], "omitted_units": []}
    monkeypatch.setattr(pub, "_generation_payload", lambda *a, **k: (generation, {
        "publisher": object(), "current": {"generation": generation, "pointer_revision": "p1"},
    }))
    result = pub._publish_generation("science", [], created_at="2026-11-05T00:00:00Z", cancel=lambda: True)
    assert result.get("error") == "cancelled"


def test_unlocated_block_is_not_qualified_by_document_pass():
    blocks, units, omissions = pub._eligible("mat_a", {
        "quality": "pass", "blocks": [{"id": "b", "text": "unmeasured", "quality_status": "unknown"}],
        "quality_pages": [], "legacy_parser": True,
    })
    assert blocks == [] and units == [] and omissions
