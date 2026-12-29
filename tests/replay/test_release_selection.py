import pytest

from team_replay.datasets.release_selection import plan_release_batch


def row(dataset, native, *, real=True):
    task = f"Produce the video for {native}"
    turns = [{"prompt_text": f"{task} revision {i}", "response_text": f"Delivered version {i} for {native}"}
             for i in range(1, 4)]
    return {
        "dataset_id": dataset, "revision": 2, "document_hash": f"hash-{dataset}",
        "case": {
            "case_id": f"case-{dataset}-{native}", "query": task,
            "provenance": {
                "native_session_id": native, "request_sources": [{"turn": 1, "quote": task}],
                "session_snapshot": {"turns": turns, "runtime_context": {"source_session_id": native}},
                "delivery_admission": {"real_task": real, "deliveries": [
                    {"user_turn": i, "reply_turn": i, "quote": t["response_text"], "result": f"Version {i}"}
                    for i, t in enumerate(turns, 1)
                ]},
            },
        },
    }


def test_batch_selects_one_distinct_dataset_per_target_and_prefers_a_complete_assignment():
    targets = [f"skill-{i}" for i in range(5)]
    sources = {t: [row(f"source-{t}", f"original-{t}")] for t in targets}
    regressions = {t: [row(f"regression-{t}", f"historical-{t}")] for t in targets}
    regressions[targets[0]].insert(0, regressions[targets[1]][0])
    regressions[targets[2]].insert(0, row("source-in-regression", f"original-{targets[4]}"))
    plan = plan_release_batch(sources, regressions)
    assert plan["ready"] and not plan["missing"]
    selected = [*plan["source"].values(), *plan["regression"].values()]
    assert len({r["dataset_id"] for r in selected}) == len({r["native_session_id"] for r in selected}) == 10
    assert plan["regression"][targets[0]]["dataset_id"] == "regression-skill-0"


def test_batch_stays_incomplete_when_real_business_evidence_is_missing():
    no_quote = row("invented", "original-2")
    no_quote["case"]["provenance"]["delivery_admission"]["deliveries"][0]["quote"] = "A fabricated delivery"
    source = {"a": [row("source-a", "original-1")], "b": [row("test", "test-1", real=False), no_quote]}
    regression = {"a": [row("other-use", "original-1")], "b": [row("regression-b", "original-3")]}
    plan = plan_release_batch(source, regression)
    assert not plan["ready"]
    assert set(plan["source"]) == {"a"} and set(plan["regression"]) == {"b"}
    assert {(x["kind"], x["target"]) for x in plan["missing"]} == {("source", "b"), ("regression", "a")}


def test_batch_does_not_silently_expand_past_five_targets():
    six = {f"skill-{i}": [] for i in range(6)}
    with pytest.raises(ValueError, match="at most five"):
        plan_release_batch(six, six)


def test_batch_with_many_cases_but_only_four_regression_datasets_is_maximal_and_stable():
    targets = list("abcde")
    sources = {t: [row("source-" + t, "native-" + t)] for t in targets}
    pool = [row(f"history-{j}", f"sample-{j}-{k}") for j in range(4) for k in range(16)]
    plan = plan_release_batch(sources, {t: pool for t in targets})
    assert not plan["ready"] and len(plan["source"]) == 5
    assert [pin["native_session_id"] for pin in plan["regression"].values()] == [
        f"sample-{j}-0" for j in range(4)
    ]
    assert plan["missing"] == [{"kind": "regression", "target": "e", "reason": "no_independent_match"}]


def test_case_in_same_dataset_with_different_cross_dataset_conflicts_is_kept():
    sources = {"a": [row("first", "shared"), row("first", "independent")],
               "b": [row("second", "shared"), row("second", "shared")]}
    plan = plan_release_batch(sources, {"a": [], "b": []})
    assert plan["source"]["a"]["native_session_id"] == "independent"
    assert plan["source"]["b"]["native_session_id"] == "shared"
