from deeptutor.subjects import document_quality_jobs as jobs, document_quality_routing as routing


def test_large_plan_freezes_all_windows_and_estimates_unlocated_pages():
    logical = [{"target_id": f"page_{n}", "action": "locate", "unit_ref": {}, "region_id": None}
               for n in range(298)]
    plan = routing._execution_plan({"owner": "pair", "unresolved": logical})
    assert plan["estimates"]["wire_calls_upper"] == 596
    assert plan["estimates"]["batch_count"] == 2
    assert plan["plan_id"] != plan["legacy_plan_id"]
    assert all(t["estimated_wire_calls"] == 2 for t in plan["unresolved"])
    steps = [{"target_id": t["target_id"], "action": action} for t in logical
             for action in ("locate", "transcribe", "expand", "verify")]
    windows = jobs._execution_batches(logical, steps)
    assert [(len(b["target_ids"]), b["step_count"]) for b in windows] == [(256, 1024), (42, 168)]
    meta = {"steps": steps, "batches": windows}
    assert list(jobs._batch_steps(meta)) == steps
    assert meta["active_batch"] == 2
    assert list(jobs._batch_steps({"steps": steps})) == steps
