"""A controlled pair can report a single-file comparison, never per-file credit from a combined change."""
from copy import deepcopy

import pytest

from team_replay.engine import make_context
from team_replay.execution import run_branch
from team_replay.file_trace import file_impact
from team_replay.hooks import AgentObservation
from team_skills.evolution.history import detail_evaluation, evolution_feedback, skill_payload
from tests.support.skills import _skill_md

PATH = "experience/state/overflow.md"
SCRIPT = "scripts/verify.py"
BEFORE = {"SKILL.md": _skill_md("video"), PATH: b"old", SCRIPT: b"print(1)"}
AFTER = {**BEFORE, PATH: b"Verify with scripts/verify.py"}
CASE = {"case_id": "cid", "query": "render", "checks": [{"id": "a", "kind": "output", "text": "output"}],
        "provenance": {"session_id": "s2", "replay_selection": "historical"}}


def _messages(call_id, tool, args, text):
    return ({"role": "assistant", "tool_calls": [{"id": call_id, "function": {"name": tool, "arguments": args}}]},
            {"role": "tool", "tool_call_id": call_id, "content": text})


def _branch(name, payload):
    class Runtime:
        def send(self, prompt):
            return AgentObservation("created", execution_snapshot={"skill_mounts": {"video": {"skill_id": "copyID"}}},
                                    messages=(*_messages("read", "Read", {"path": "/mnt/skills/copyID/" + PATH},
                                                         "Verify with scripts/verify.py"),
                                              *_messages("run", "Bash", {"command": "python /mnt/skills/copyID/" +
                                                                          SCRIPT}, "1")))

        def close(self):
            pass

    def judge(**kwargs):
        assert "skill_file_events" not in str(kwargs)
        return {"judge": "model", "items": [{"id": "a", "satisfied": True, "evidence": "created"}]}

    ctx = make_context(name, payload, CASE, {"runtime": {"type": "mock"}}, 10)
    return run_branch(None, ctx, CASE, harness={}, max_interactions=1, judge=judge, session=Runtime())


@pytest.fixture
def example():
    job = {"candidate_skill": skill_payload("video", AFTER), "current_skill": skill_payload("video", BEFORE),
           "session_ids": ["s1"]}
    pair = {"baseline": {"ok": True}, "candidate": _branch("candidate", job["candidate_skill"])}
    assert pair["candidate"]["ok"]
    return job, {"cid": {"cases": [pair], "status": "evaluated", "comparison": {"winner": "candidate"}}}


def test_isolated_delta_reports_receipts_and_retains_case_provenance(example):
    job, results = example
    summary = file_impact(job, [CASE], results)
    group, = summary["cases"]
    assert group["origin"] == "other_session"
    check, = group["files"]
    assert check["signal"] == "candidate"
    assert check["baseline"] == {"state": "unknown"}
    assert check["candidate"]["event_id"] == "read"
    assert check["candidate"]["followup_event_id"] == "run"
    assert check["candidate"]["scope"] == "full"
    value = {"replay": {"file_impact": summary}}
    assert detail_evaluation(value)["replay"]["file_impact"] == summary
    assert evolution_feedback(value)["replay"]["file_impact"] == summary


@pytest.mark.parametrize("change,expected", [
    ("joint", "combined"), ("missing", "unobserved"), ("search", "unobserved"), ("stale", "unobserved"),
    ("historical", "uncontrolled"), ("single", "uncontrolled"), ("blocked", "uncontrolled"),
])
def test_no_unjustified_file_credit(example, change, expected):
    job, results = deepcopy(example)
    case = results["cid"]
    observation = case["cases"][0]["candidate"]["skill_file_events"][0]
    if change == "joint":
        job["candidate_skill"] = skill_payload("video", {**AFTER, "SKILL.md": _skill_md("video", "another change")})
    if change == "missing":
        case["cases"][0]["candidate"].pop("skill_file_events")
    if change == "search":
        observation["action"] = "search"
    if change == "stale":
        observation["file_sha256"] = "0" * 64
    if change == "historical":
        case["baseline_mode"] = "original_session"
    if change == "single":
        job["validation_method"] = "candidate_execution"
    if change == "blocked":
        case["comparison"]["winner"] = "inconclusive"
    job["session_ids"].append("s2")
    group, = file_impact(job, [CASE], results)["cases"]
    assert group["origin"] == "overlap"
    assert {item["signal"] for item in group["files"]} == {expected}


def test_history_deduplicates_input_and_archived_session_before_comparing(example):
    job, results = example

    def make(key, text, source, selection="historical"):
        return {"case_id": key, "query": text, "provenance": {"session_id": key,
                "source_runtime_context": {"source_session_id": source}, "replay_selection": selection}}

    cases = [make("s1", "new request", "a", "current"), make("s2", "  new   request  ", "b"),
             make("s3", "new text", "a"), make("s4", "different input", "c"), make("s5", "different input", "d")]
    result = file_impact(job, cases, {case["case_id"]: results["cid"] for case in cases})
    assert [row["origin"] for row in result["cases"]] == [
        "source", "reused_input", "reused_input", "other_session", "reused_input"]
    assert result["other_inputs"] == {"candidate": 1, "baseline": 0, "tie": 0, "undetermined": 0}


def test_unchanged_peer_is_not_a_second_treatment_and_unexecuted_cases_are_not_counted(example):
    job, results = example
    peer = skill_payload("other", {"SKILL.md": _skill_md("other")})
    group = {"skill_name": "video", "current_skill": {"skills": [job["current_skill"], peer]},
             "candidate_skill": {"skills": [job["candidate_skill"], peer]}}
    impact = file_impact(group, [CASE, {**CASE, "case_id": "not-run"}], results)
    case, = impact["cases"]
    assert case["files"][0]["signal"] == "candidate"
    group["current_skill"]["skills"].pop()
    assert not file_impact(group, [CASE], results)


@pytest.mark.asyncio
async def test_real_validator_projects_only_returned_receipts_and_keeps_gate_unchanged():
    from types import SimpleNamespace

    from team_replay.gateway import HostReplayGateway
    from team_skills.evolution.validation import TrueReplayValidator
    from tests.support.replay import Host, judge

    class TraceHost(Host):
        def resolve_replay_factory(self, runtime_type, source_session):
            def opened(ctx):
                def send(_message):
                    current = ctx.treatment.branch == "candidate"
                    body = (AFTER if current else BEFORE)[PATH].decode()
                    return AgentObservation("complete", metrics={"tool_call_count": 1, "total_tokens": 20},
                                            messages=_messages("lookup", "read_file",
                                                               {"path": "/mnt/skills/video/" + PATH}, body))
                return SimpleNamespace(send=send, close=lambda: None)
            return SimpleNamespace(open=opened, revision="test")

    case = {**CASE, "skill_ids": ["video"], "provenance": {"source_runtime": {"type": "fake"},
            "session_id": "s1", "replay_selection": "current"}}
    job = {"job_id": "experiment", "candidate_skill": skill_payload("video", AFTER), "skill_ids": ["video"],
           "current_skill": skill_payload("video", BEFORE), "session_ids": ["s1"],
           "replay_cases": [case], "validation_method": "full_ab"}
    result = await TrueReplayValidator(HostReplayGateway(TraceHost(), judge))(job, {})
    record, = result["file_impact"]["cases"]
    outcome, = record["files"]
    assert record["origin"] == "source" and outcome["signal"] == "tie"
    assert outcome["baseline"]["state"] == outcome["candidate"]["state"] == "read"
    assert not result["accepted"]  # A pair of reads is not an improvement.
