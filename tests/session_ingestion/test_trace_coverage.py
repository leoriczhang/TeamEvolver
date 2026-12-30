import json

from session_ingestion.projections import session_list_meta
from session_ingestion.trace_coverage import trace_coverage
from team_skills.evolution.agent.cards import build_session_index
from team_skills.evolution.experience.evidence import turn_evidence
from team_skills.evolution.stages.summarize import _extract_session_metadata


def test_archive_lead_keeps_version_and_usage_unknown_even_with_matching_request():
    directory = "/home/user/.agents/skills/film"
    cmd = f's="{directory}"; for p in "$s/SKILL.md"; do cat "$p"; done'
    turn = {
        "prompt_text": f"[$film]({directory}/SKILL.md) make a video",
        "injected_skills": ["film", "other"],
        "tool_calls": [{"id": "r", "function": {"name": "exec_command", "arguments": json.dumps({"cmd": cmd})}}],
        "tool_results": [{"tool_call_id": "r", "tool_name": "exec_command",
                          "content": f"--- {directory}/SKILL.md ---\n---\nname: film\n---\nrendered: 120"}],
    }
    archive = {"session_id": "s", "runtime_context": {"client_source_id": "1" * 64}, "turns": [turn]}
    meta = session_list_meta(archive)
    assert not meta["used_skills"] and not meta.get("used_skill_versions")
    assert meta["skill_leads"] == [{"name": "film", "turn": 1, "basis": "read_receipt"}]
    assert "read_receipt" in build_session_index([archive])
    assert "production_receipts" not in turn_evidence(turn)
    turn["tool_results"][0]["tool_call_id"] = "wrong"
    coverage = trace_coverage(archive)
    assert coverage["skill_leads"][0]["basis"] == "requested"
    assert coverage["unpaired_calls"] == coverage["unpaired_results"] == 1
    turn.pop("prompt_text")
    assert not trace_coverage(archive)["skill_leads"]


def test_partial_capture_counts_each_thread_separately_without_fabricating_results():
    turn = {"tool_calls": [{"id": "same"}], "capture": {"status": "partial"},
            "agent_threads": [{"tool_results": [{"tool_call_id": "same", "content": "[truncated by TE client]"}]}]}
    archive = {"turns": [turn, {"prompt_text": "redo"}]}
    stats = trace_coverage(archive)
    assert stats["unpaired_calls"] == stats["unpaired_results"] == stats["partial_tracks"] == 1
    assert stats["turns_without_tools"] == stats["truncated_results"] == 1


def test_failed_and_omitted_results_never_become_receipts():
    turn = {"tool_results": [
        {"tool_name": "bash", "content": "Process exited with code 8\nOutput:\nRendered: 120 frames"},
        {"tool_name": "bash", "content": "[omitted by local capture policy]"},
    ]}
    session = {"turns": [turn]}
    stats = trace_coverage(session)
    assert stats["failed_results"] == stats["empty_results"] == 1
    _extract_session_metadata(session)
    assert session["_has_tool_errors"]
    evidence = turn_evidence(turn)
    assert evidence["tool_errors"] and not evidence["tool_receipts"] and "production_receipts" not in evidence


def test_reused_call_id_does_not_pair_a_child_result_with_parent_action():
    parent = {
        "tool_calls": [{"id": "1", "function": {"arguments": '{"cmd":"FFmpeg rendered: 10"}'}}],
        "agent_threads": [{"tool_results": [{"tool_name": "exec_command", "tool_call_id": "1", "content": "ok"}]}],
    }
    assert "production_receipts" not in turn_evidence(parent)


def test_old_reporting_helper_does_not_steal_the_no_skill_group():
    from team_skills.evolution.kernel.enums import NO_SKILL_KEY
    from team_skills.evolution.stages.aggregate import aggregate_sessions_by_skill

    session = {"_skills_referenced": {"te-connect"}, "runtime_context": {"client_source_id": "a" * 64}}
    assert aggregate_sessions_by_skill([session]) == {NO_SKILL_KEY: [session]}
    assert session["_skills_referenced"] == {"te-connect"}
    mixed = {**session, "_skills_referenced": {"te-connect", "film"}}
    assert aggregate_sessions_by_skill([mixed]) == {"film": [mixed]}
    ma = {**session, "runtime": {"type": "managed-agents"}}
    assert aggregate_sessions_by_skill([ma]) == {"te-connect": [ma]}
