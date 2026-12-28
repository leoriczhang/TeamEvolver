import pytest

from session_ingestion.push.protocol import AgentProtocolError, client_session_envelope, normalize_session_envelope
from team_skills.evolution.stages.summarize import _extract_session_metadata


def test_client_envelope_keeps_skill_fields_and_drops_unknown_turn_fields():
    body = {
        "schema_version": "teamevolver.agent-session.v2", "protocol_version": "2.0",
        "session_id": "chat-1", "business_time": "2026-12-24T09:56:50Z",
        "runtime": {"type": "trae"},
        "runtime_context": {"user_id": "alice", "client_source_id": "abc"},
        "turns": [{
            "turn_num": 1, "prompt_text": "hi", "response_text": "ok",
            "tool_calls": [], "tool_results": [],
            "used_skills": ["workflow"], "injected_skills": ["workflow", "other"],
            "skill_refs": [], "models": ["m"], "unknown_claim": "drop",
        }],
    }
    envelope = client_session_envelope(body)
    turn = envelope["turns"][0]
    assert turn["used_skills"] == ["workflow"]
    assert turn["injected_skills"] == ["workflow", "other"]
    assert "unknown_claim" not in turn
    session = {"turns": envelope["turns"]}
    _extract_session_metadata(session)
    assert session["_skills_referenced"] == {"workflow"}
    assert session["_skills_injected"] == {"workflow", "other"}
    assert session["_skills_reference_source"] == "explicit"


def test_child_capture_provenance_validates_the_same_way_as_parent():
    child = {"session_thread_id": "thread", "parent_tool_call_id": "spawn", "trace_id": "trace", "agent_id": "child",
             "prompt_text": "Do work", "response_text": "Done", "capture": {"source": "antigravity-hooks",
             "status": "partial", "unpaired_tool_calls": 1, "gaps": ["tool-result-unattributed"]}}
    body = {"schema_version": "teamevolver.agent-session.v2", "protocol_version": "2.0", "session_id": "one",
            "runtime_context": {"user_id": "alice"}, "runtime": {"type": "antigravity", "agent_graph": {
                "entry_agent_id": "main", "agents": {"main": {}, "child": {}}}},
            "turns": [{"tool_calls": [{"id": "spawn"}], "agent_threads": [child]}]}
    result = client_session_envelope(normalize_session_envelope(body))
    assert result["turns"][0]["agent_threads"][0]["capture"] == child["capture"]
    child["capture"]["status"] = "native"
    with pytest.raises(AgentProtocolError, match="provenance"):
        normalize_session_envelope(body)


def test_client_evolution_opt_out_is_kept_as_a_boolean():
    body = {"schema_version": "teamevolver.agent-session.v2", "protocol_version": "2.0", "session_id": "one",
            "runtime_context": {"user_id": "alice", "client_source_id": "e" * 64}, "runtime": {"type": "cursor"},
            "turns": [{"prompt_text": "Work", "response_text": "Done", "evolution_eligible": False}]}
    turn, = client_session_envelope(normalize_session_envelope(body))["turns"]
    assert turn["evolution_eligible"] is False
    body["turns"][0]["evolution_eligible"] = "false"
    with pytest.raises(AgentProtocolError, match="boolean"):
        normalize_session_envelope(body)
