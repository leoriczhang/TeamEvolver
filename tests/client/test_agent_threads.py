import json
import time
from unittest.mock import Mock

import pytest

from session_ingestion.projections import session_list_meta
from session_ingestion.push.protocol import AgentProtocolError, client_session_envelope, normalize_session_envelope
from teamevolver.client import capture
from teamevolver.client import transcripts as tx
from teamevolver.client.local import atomic_json, profile_key, set_runtime_capture_scope
from tests.support.client import write_jsonl

ROOT_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CHILD_ID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "state"))
    project = tmp_path / "workspace"
    project.mkdir()
    source = tmp_path / "journals"
    source.mkdir()
    runtimes = ["codex", "claude-code", "deepseek-harness", "antigravity", "workbuddy"]
    atomic_json(profile_key("local") / "config.json", {
        "url": "http://127.0.0.1:52110", "tenant": "test", "user_id": "alice", "runtimes": runtimes,
        "features": {"capture": {"mode": "auto"}}, "transcript_roots": {rt: str(source) for rt in runtimes},
    })
    for rt in runtimes:
        set_runtime_capture_scope("local", rt, scope="project", project=project)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "test"})
    return project, source, api


def _codex_rows(ident, cwd, start, *, child=False, target=CHILD_ID):
    turn = "child-turn" if child else "main-turn"

    def row(event, kind, at, **more):
        return {"type": event, "timestamp": start + at, "payload": {"type": kind, **more}}

    user = [row("event_msg", "user_message", .1, message="Delegate task")]
    if child:
        user = [row("response_item", "message", .1, role="user", content=[{"type": "input_text", "text": "PRIVATE"}],
                    internal_chat_message_metadata_passthrough={"turn_id": turn,
                                                                "content_item_kinds": ["agents_md.instructions"]}),
                row("response_item", "message", .2, role="user", content=[{"type": "input_text", "text": "Use Skill"}],
                    internal_chat_message_metadata_passthrough={"turn_id": turn,
                                                                "content_item_kinds": ["user.text"]})]
    call_id, tool = ("read-skill", "Skill") if child else ("spawn", "spawn_agent")
    metadata = {"id": ident, "cwd": str(cwd), "runtime_workspace_roots": [str(cwd)]}
    if child:
        metadata.update(parent_thread_id=ROOT_ID, source={"subagent": {"thread_spawn": {"parent_thread_id": ROOT_ID}}})
    return [{"type": "session_meta", "payload": metadata},
            row("event_msg", "task_started", 0, turn_id=turn),
            row("turn_context", None, .05, turn_id=turn, cwd=str(cwd), model="child-model" if child else "main-model"),
            *user,
            row("response_item", "function_call", .3, call_id=call_id, name=tool,
                arguments=json.dumps({"name": "example"} if child else {"message": "Use Skill"})),
            row("response_item", "function_call_output", .4, call_id=call_id,
                output="Skill content" if child else json.dumps({"agent_id": target, "nickname": "Verifier"})),
            row("event_msg", "task_complete", 1 if child else 8, turn_id=turn, last_agent_message="Done")]


def test_codex_child_is_archived_with_its_skills_and_never_counts_as_a_session(conn):
    project, root, api = conn
    start = time.time() + 1
    day = root / "2026/12/28"
    source = write_jsonl(day / f"rollout-2026-12-28T01-00-00-{ROOT_ID}.jsonl",
                         _codex_rows(ROOT_ID, project, start))
    write_jsonl(day / f"rollout-2026-12-28T01-00-01-{CHILD_ID}.jsonl",
                _codex_rows(CHILD_ID, project, start + 1, child=True))
    event = {"cwd": str(project), "transcript_path": str(source), "session_id": ROOT_ID,
             "hook_event_name": "Stop"}
    assert capture.enqueue("local", "codex", event)
    assert capture.drain("local", api, quiet=0, now=start + 10) == {"sent": 1}
    body = client_session_envelope(normalize_session_envelope(api.request.call_args.kwargs["body"]))
    assert len(body["turns"]) == 1 and "PRIVATE" not in json.dumps(body)
    parent, = body["turns"]
    child, = parent["agent_threads"]
    assert child["parent_tool_call_id"] == parent["tool_calls"][0]["id"] == "spawn"
    assert child["used_skills"] == ["example"] and child["models"] == ["child-model"]
    assert child["tool_results"][0]["tool_call_id"] == "read-skill" and len(parent["tool_calls"]) == 1
    assert session_list_meta(body)["used_skills"] == ["example"]
    assert "child-model" in session_list_meta(body)["models"]
    child["parent_tool_call_id"] = "unrelated-call"
    with pytest.raises(AgentProtocolError, match="parent call"):
        client_session_envelope(body)


def test_child_rollout_outside_authorized_workspace_is_not_collected(conn, tmp_path):
    project, root, _ = conn
    outside = tmp_path / "unrelated"
    outside.mkdir()
    start = time.time() + 1
    day = root / "2026/12/28"
    source = write_jsonl(day / f"rollout-2026-12-28T01-00-00-{ROOT_ID}.jsonl",
                         _codex_rows(ROOT_ID, project, start))
    child = write_jsonl(day / f"rollout-2026-12-28T01-00-01-{CHILD_ID}.jsonl",
                        _codex_rows(CHILD_ID, outside, start + 1, child=True))
    with pytest.raises(ValueError, match="fork"):
        tx.parse(child, "codex", CHILD_ID)
    turn, = tx.parse(source, "codex", ROOT_ID, scope_root=project)
    assert not turn.children


def test_claude_background_completion_is_not_a_user_turn_and_keeps_child_tools(conn):
    project, root, api = conn
    start = time.time() + 1
    ident, child_id, call = "parent", "a17", "toolu_delegate"

    def row(kind, sequence, at, content, **fields):
        return {"type": kind, "sessionId": ident, "uuid": sequence, "cwd": str(project),
                "timestamp": tx.iso(start + at), "message": {"role": kind, "content": content}, **fields}

    main = [row("user", "u", 0, "Delegate read"),
            row("assistant", "a", 1, [{"type": "tool_use", "id": call, "name": "Agent",
                                       "input": {"prompt": "Use example Skill", "subagent_type": "reader"}}]),
            row("user", "r", 1.1, [{"type": "tool_result", "tool_use_id": call, "content": "started"}],
                toolUseResult={"agentId": child_id, "prompt": "Use example Skill", "status": "async_launched"}),
            row("assistant", "a2", 2, [{"type": "text", "text": "Started the verification."}])]
    source = write_jsonl(root / f"{ident}.jsonl", main)
    event = {"cwd": str(project), "transcript_path": str(source), "session_id": ident,
             "hook_event_name": "SessionEnd"}
    assert capture.enqueue("local", "claude-code", event)
    assert capture.drain("local", api, quiet=0, now=start + 7) == {"waiting": 1}
    api.request.assert_not_called()
    child = [row("user", "cu", 1.2, "Use example Skill"),
             row("assistant", "ca", 1.8, [{"type": "tool_use", "id": "skill", "name": "Skill",
                                          "input": {"name": "example"}}]),
             row("user", "cr", 2.4, [{"type": "tool_result", "tool_use_id": "skill", "content": "observed content"}]),
             row("assistant", "ca2", 3, [{"type": "text", "text": "Verified."}])]
    child[-1]["message"].update(stop_reason="end_turn", model="child-model")
    write_jsonl(root / ident / "subagents" / f"agent-{child_id}.jsonl",
                [{**r, "agentId": child_id, "isSidechain": True} for r in child])
    notice = (f"<task-notification>\n<task-id>{child_id}</task-id>\n<tool-use-id>{call}</tool-use-id>\n"
              "<output-file>/not-used</output-file>\n<status>completed</status>\n</task-notification>")
    write_jsonl(source, [*main,
                        row("user", "notice", 4, notice, turnOrigin="task_notification",
                            origin={"kind": "task-notification"}),
                        row("assistant", "notice-reply", 5, "Processed the background result.")])
    assert capture.drain("local", api, quiet=0, now=start + 10) == {"sent": 1}
    payload = api.request.call_args.kwargs["body"]
    main, = payload["turns"]
    sub, = main["agent_threads"]
    assert sub["agent_name"] == "reader" and sub["used_skills"] == ["example"]
    assert sub["tool_results"][0]["tool_call_id"] == "skill"
    assert "<task-notification>" not in json.dumps(payload)


def test_oversized_single_turn_keeps_all_delegated_pairs_and_skill_evidence(conn, monkeypatch):
    project, _, _ = conn
    at = time.time()
    parent = tx.Turn("main", at, str(project), ["Delegate"], "Done", completed=at + 4)
    parent.call("spawn", "Agent", {"task": "read"})
    parent.result("spawn", "started")
    child = tx.Turn("child", at + 1, str(project), ["Read"], "Verified", completed=at + 3)
    for i in range(5):
        child.call(f"tool-{i}", "Skill", {"name": "test"})
        child.result(f"tool-{i}", "x" * 3000)
    parent.children.append(tx.AgentThread("child-id", "reader", "spawn", child))
    monkeypatch.setattr(tx, "MAX_PAYLOAD", 8000)
    body = tx.envelope("claude-code", "source", "alice", [parent], fit_tool_text=True,
                       **capture.evidence_options("local", "claude-code", "text"))
    sub, = body["turns"][0]["agent_threads"]
    assert len(sub["tool_calls"]) == len(sub["tool_results"]) == 5
    assert "truncated by TE transport limit" in json.dumps(body) and sub["used_skills"] == ["test"]
    assert sub["capture"]["gaps"] == ["tool-content-truncated"]


def test_workbuddy_uses_only_the_sidecar_named_by_native_agent_result(conn):
    project, root, api = conn
    at = time.time() + 1

    def row(typ, ses, time, **fields):
        return {"type": typ, "sessionId": ses, "timestamp": tx.iso(at + time), "cwd": str(project), **fields}

    slug = root / "workspace"
    source = write_jsonl(slug / f"{ROOT_ID}.jsonl", [
        row("message", ROOT_ID, 0, role="user", id="user", content="Run a verification"),
        row("function_call", ROOT_ID, 1, callId="spawn", name="Agent", arguments={"prompt": "Read"}),
        row("function_call_result", ROOT_ID, 2, callId="spawn", name="Agent", status="completed",
            output={"type": "text", "text": "Verified\n[Agent ID: agent-example]"}),
        row("message", ROOT_ID, 3, role="assistant", content="Done", status="completed"),
    ])
    write_jsonl(slug / ROOT_ID / "subagents" / "agent-example.jsonl", [
        row("message", CHILD_ID, 1.02, role="user", content="Read", id="sub-user"),
        row("function_call", CHILD_ID, 1.06, callId="skill", name="Skill", arguments={"name": "workflow"}),
        row("function_call_result", CHILD_ID, 1.2, callId="skill", name="Skill", output={"text": "verified"}),
        row("message", CHILD_ID, 1.25, role="assistant", content="Checked", status="completed"),
    ])
    assert capture.enqueue("local", "workbuddy", {"cwd": str(project), "session_id": ROOT_ID,
                                                 "hook_event_name": "Stop", "transcript_path": str(source)})
    assert capture.drain("local", api, quiet=0, now=at + 10).get("sent") == 1
    t, = api.request.call_args.kwargs["body"]["turns"]
    c, = t["agent_threads"]
    assert c["parent_tool_call_id"] == "spawn" and c["used_skills"] == ["workflow"]
