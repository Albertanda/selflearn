"""Every registered repository collection must accept its own domain contract."""

import copy

import pytest

from deeptutor.subjects.learning.repository import COLLECTION_SCHEMAS, RepositoryRevisionConflict
from tests.subject_learning.test_sl_01_01 import _all_samples
from tests.subject_learning.test_sl_01_02 import REQ, REQ_B, REQ_C, repo


@pytest.mark.parametrize("collection,schema", list(COLLECTION_SCHEMAS.items()))
def test_all_repository_contracts_round_trip_and_cas(tmp_path, collection, schema):
    store = repo(tmp_path)
    payload = copy.deepcopy(_all_samples()[schema])
    key = payload.get("id") or payload.get("run_id") or payload["material_id"]
    first = store.put(collection, key, payload, expected_revision="new", request_id=REQ)
    assert store.get(collection, key) == first["payload"]
    assert store.list(collection) == [first["payload"]]
    assert store.put(collection, key, payload, expected_revision="new", request_id=REQ)["duplicate"]
    second = store.put(collection, key, first["payload"], expected_revision=first["revision"], request_id=REQ_B)
    assert second["revision"] != first["revision"]
    with pytest.raises(RepositoryRevisionConflict):
        store.put(collection, key, first["payload"], expected_revision=first["revision"], request_id=REQ_C)
