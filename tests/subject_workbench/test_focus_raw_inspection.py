"""Raw model diagnostics stay bound to a material, page and receipt and never become a reading."""

import hashlib

from deeptutor.subjects import (
    courseware_drafts as drafts,
)
from deeptutor.subjects import (
    courseware_preparation as prep,
)
from deeptutor.subjects import (
    json_store,
)
from tests.subject_workbench.test_courseware_confirmation import course


def test_inspect_exact_source_response_without_mutating_draft(wb_client, wb_subject, no_worker):
    sid, mid, _, base = course(wb_client, wb_subject)
    key = "b" * 64
    raw = '{"unexpected": "inspect only"}'
    sha = hashlib.sha256(raw.encode()).hexdigest()
    cache = prep._reading_path(key)
    json_store.make_directory(cache.parent)
    json_store.atomic_write_object(
        cache, {"cache_key": key, "text": raw, "text_digest": prep._digest(raw)}
    )
    state = drafts._state(sid, mid)
    state["pages"]["1"]["focus_reviews"] = {
        key: {"page": 1, "cache_key": key, "receipt_sha256": sha}
    }
    drafts._save(sid, mid, state)
    revision = wb_client.get(base + "/summary").json()["revision"]

    def read(page=1, focus_key=key, rev=revision):
        return wb_client.get(
            f"{base}/pages/{page}/receipt", params={"revision": rev, "focus_key": focus_key}
        )

    assert read().json() == {"status": "received", "raw": raw, "raw_sha256": sha}
    assert not read(page=2).is_success
    assert not read(focus_key="c" * 64).is_success
    assert not read(focus_key="invalid").is_success
    assert read(rev="9" * 64).status_code == 409
    # A valid cache for this same key still must match the receipt's independent digest.
    json_store.atomic_write_object(
        cache, {"cache_key": key, "text": "unrelated", "text_digest": prep._digest("unrelated")}
    )
    assert read().json() == {"status": "unavailable"}
    assert drafts._state(sid, mid) == state
