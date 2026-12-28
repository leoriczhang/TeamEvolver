import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import normalize_session_envelope
from teamevolver.client import antigravity, capture, ui
from teamevolver.client.local import ClientError, atomic_json, profile_key, set_runtime_capture_scope
from teamevolver.client.transcripts import iso
from tests.support.client import write_jsonl


@pytest.fixture
def integration(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project = tmp_path / "workspace"
    project.mkdir()
    atomic_json(profile_key("demo") / "config.json", {
        "url": "http://localhost:52010", "tenant": "test", "user_id": "alice", "runtimes": ["antigravity"],
        "features": {"capture": {"mode": "auto"}},
    })
    set_runtime_capture_scope("demo", "antigravity", scope="project", project=project)
    address = antigravity.roots()[1] / "chat" / ".system_generated" / "logs" / "transcript_full.jsonl"
    info = {"conversationId": "chat", "rootConversationId": "chat", "cwd": str(project),
            "workspacePaths": [str(project)], "transcriptPath": str(address), "lastUserInput": "Use the Skill"}
    return project, address, info


def test_native_named_hook_merges_and_only_removes_its_definition(integration):
    settings = antigravity.customization_dir() / "hooks.json"
    original = {"my-hook": {"Stop": [{"command": "true"}]}}
    atomic_json(settings, original)
    capture.install_hooks("antigravity", "demo")
    assert ui._hook_installed("antigravity", "demo")
    all_hooks = json.loads(settings.read_text())
    assert all_hooks["my-hook"] == original["my-hook"]
    assert "command" in all_hooks["teamevolver-demo"]["Stop"][0]
    capture.install_hooks("antigravity", "other")
    capture.install_hooks("antigravity", "other", remove=True)
    assert json.loads(settings.read_text()) == all_hooks
    all_hooks["teamevolver-demo"]["enabled"] = False
    atomic_json(settings, all_hooks)
    assert not ui._hook_installed("antigravity", "demo")
    with pytest.raises(ClientError, match="local changes"):
        capture.install_hooks("antigravity", "demo", remove=True)


def test_antigravity_native_ids_parallel_results_two_turns_and_no_history(integration):
    project, path, event = integration
    at = time.time()
    local = project / ".agents/skills/native/SKILL.md"
    local.parent.mkdir(parents=True)
    local.write_text("---\nname: native\n---\nContent\n")

    def row(index, origin, kind, **kwargs):
        return {"step_index": index, "source": origin, "type": kind, "status": "DONE",
                "created_at": iso(at if index >= 2 else at - 500), **kwargs}

    write_jsonl(path, [
        row(0, "USER_EXPLICIT", "USER_INPUT", content="Historical task"),
        row(1, "MODEL", "PLANNER_RESPONSE", content="Historical answer"),
        row(2, "USER_EXPLICIT", "USER_INPUT", content="<USER_REQUEST>\nUse the Skill\n</USER_REQUEST>\nPRIVATE"),
        row(3, "SYSTEM", "SYSTEM_MESSAGE", content="PRIVATE"),
        row(4, "MODEL", "PLANNER_RESPONSE", model="ag-model", tool_calls=[
            {"name": "read_file", "args": {"Path": json.dumps(str(local))}},
            {"name": "read_file", "args": {"Path": "/missing.txt"}},
        ]),
        row(5, "MODEL", "GENERIC", content="File not found"),
        row(6, "MODEL", "GENERIC", content="Showing lines 1-4 of 4\n" + local.read_text()),
        row(7, "MODEL", "PLANNER_RESPONSE", model="ag-model", content="Finished", reasoning="PRIVATE"),
        row(8, "USER_EXPLICIT", "USER_INPUT", content="Follow up"),
        row(9, "MODEL", "PLANNER_RESPONSE", model="ag-model", content="Second answer"),
    ])
    stop = {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True}
    assert not capture.enqueue("demo", "antigravity", {**event, **stop})
    start = {**event, "hookEventName": "PreInvocation", "initialNumSteps": 3, "invocationNum": 0}
    assert not capture.enqueue("demo", "antigravity", {**start, "rootConversationId": "parent"})
    assert not capture.enqueue("demo", "antigravity", {**start, "workspacePaths": [str(project.parent)]})
    assert not capture.enqueue("demo", "antigravity", {
        **start, "conversationId": "wrong", "rootConversationId": "wrong",
    })
    assert capture.enqueue("demo", "antigravity", start)
    for index, key, file, error in ((6, "read-native", str(local), ""), (5, "failed", "/missing.txt", "failed")):
        assert capture.enqueue("demo", "antigravity", {
            **event, "hookEventName": "PostToolUse", "stepIdx": index, "error": error,
            "toolCall": {"id": key, "name": "read_file", "args": {"Path": file}},
        })
    assert not capture.enqueue("demo", "antigravity", {**event, **stop, "fullyIdle": False})
    assert capture.enqueue("demo", "antigravity", {**event, **stop})
    assert not capture.enqueue("demo", "antigravity", {**event, **stop})
    follow = {**event, "lastUserInput": "Follow up"}
    assert capture.enqueue("demo", "antigravity", {**follow, "hookEventName": "PreInvocation", "initialNumSteps": 9,
                                                    "invocationNum": 0})
    assert capture.enqueue("demo", "antigravity", {**follow, **stop})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    assert capture.drain("demo", api, now=at + 10) == {"sent": 2}
    payloads = [call.kwargs["body"] for call in api.request.call_args_list]
    assert len({doc["runtime_context"]["client_source_id"] for doc in payloads}) == 1
    first, second = sorted([doc["turns"][0] for doc in payloads], key=lambda t: len(t["tool_calls"]), reverse=True)
    assert first["prompt_text"] == "Use the Skill" and second["prompt_text"] == "Follow up"
    assert first["used_skills"] == ["native"] and first["models"] == ["ag-model"]
    assert {r["tool_call_id"]: r["has_error"] for r in first["tool_results"]} == {"read-native": False, "failed": True}
    assert "PRIVATE" not in json.dumps(payloads) and "Historical" not in json.dumps(payloads)
    assert capture.drain("demo", api, now=at + 30) == {}


def test_antigravity_slash_skill_is_observed_but_injected_text_is_not_reported(integration):
    project, _, _ = integration
    body = "Only carry out the requested task."
    path = project / ".agents/skills/native/SKILL.md"
    now = time.time()
    actual = ("<USER_REQUEST>\n/native\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
              "<SKILL>The user has explicitly invoked the (native) skill. Here is the file:\n"
              f"{path}\nHere are its contents:\n{body}</SKILL>\n</ADDITIONAL_METADATA>")
    rows = [{"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
             "created_at": iso(now), "content": actual},
            {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
             "created_at": iso(now), "content": "Done"}]
    from teamevolver.client import transcripts

    turns = antigravity.parse(rows)
    report = transcripts.envelope("antigravity", "slash", "alice", turns,
                                  **capture.evidence_options("demo", "antigravity", "omit"))
    turn = report["turns"][0]
    assert turn["prompt_text"] == "/native" and turn["used_skills"] == ["native"]
    assert body not in json.dumps(report) and str(path) not in json.dumps(report)


def test_child_messages_reset_the_invocation_counter_without_replacing_the_parent_turn(integration):
    project, path, event = integration
    start = time.time()
    use = {"Prompt": "Read the Skill", "Role": "reader"}
    child = {**event, "conversationId": "child", "lastUserInput": "",
             "transcriptPath": str(path.parents[3] / "child/.system_generated/logs/transcript_full.jsonl")}

    def step(i, origin, kind, **more):
        return {"step_index": i, "source": origin, "type": kind, "status": "DONE", "created_at": iso(start), **more}

    write_jsonl(path, [step(0, "USER_EXPLICIT", "USER_INPUT", content="Use the Skill"),
                       step(1, "MODEL", "PLANNER_RESPONSE", tool_calls=[{"name": "invoke_subagent", "args": use}]),
                       step(2, "MODEL", "GENERIC",
                            content='Created the following subagent:\n{"conversationId":"child"}'),
                       step(3, "SYSTEM", "SYSTEM_MESSAGE", content="PRIVATE"),
                       step(4, "MODEL", "PLANNER_RESPONSE", content="done")])
    write_jsonl(Path(child["transcriptPath"]), [
        step(0, "SYSTEM", "SYSTEM_MESSAGE", content="PRIVATE"),
        step(1, "MODEL", "PLANNER_RESPONSE", model="child-model", tool_calls=[{
            "name": "Skill", "args": {"name": "fixture"},
        }]),
        step(2, "MODEL", "GENERIC", content="verified content"),
        step(3, "MODEL", "PLANNER_RESPONSE", content="child finished"),
    ])

    def invoke(target, **more):
        return capture.enqueue("demo", "antigravity", {**target, "hookEventName": "PreInvocation",
                                                       "invocationNum": 0, **more})

    def tool(target, i, ident, name, args):
        return capture.enqueue("demo", "antigravity", {**target, "hookEventName": "PostToolUse", "stepIdx": i,
                                                       "toolCall": {"id": ident, "name": name, "args": args}})

    stop = {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "fullyIdle": True}
    assert not invoke(child, initialNumSteps=0)
    assert invoke(event, initialNumSteps=1)
    assert tool(event, 2, "delegate-1", "invoke_subagent", use)
    assert invoke(child, initialNumSteps=0)
    assert tool(child, 2, "skill-1", "Skill", {"name": "fixture"})
    assert invoke(event, initialNumSteps=4)
    assert capture.enqueue("demo", "antigravity", {**child, **stop})
    assert capture.enqueue("demo", "antigravity", {**event, **stop})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "test"})
    assert capture.drain("demo", api, now=start + 10) == {"sent": 1}
    payload = api.request.call_args.kwargs["body"]
    turn, = payload["turns"]
    thread, = turn["agent_threads"]
    assert thread["parent_tool_call_id"] == "delegate-1" and thread["models"] == ["child-model"]
    assert thread["used_skills"] == ["fixture"] and "PRIVATE" not in json.dumps(payload)


def test_recovered_retry_keeps_turn_but_does_not_guess_parallel_tool_results(integration):
    _, path, event = integration
    at = time.time()

    def row(i, kind, origin="MODEL", status="DONE", **kwargs):
        return {"step_index": i, "source": origin, "type": kind, "status": status, "created_at": iso(at), **kwargs}

    write_jsonl(path, [
        row(0, "USER_INPUT", "USER_EXPLICIT", content=event["lastUserInput"]),
        row(1, "PLANNER_RESPONSE", tool_calls=[
            {"name": "Skill", "args": {"name": "first"}}, {"name": "Skill", "args": {"name": "second"}},
        ]),
        row(2, "GENERIC", content="An unattributed result"),
        row(3, "PLANNER_RESPONSE", status="ERROR", content="PRIVATE provider failure"),
        row(4, "PLANNER_RESPONSE", content="Retry succeeded"),
    ])
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "PreInvocation", "initialNumSteps": 1,
                                                   "invocationNum": 0})
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "Stop", "fullyIdle": True,
                                                   "terminationReason": "NO_TOOL_CALL"})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "ok"})
    assert capture.drain("demo", api, now=at + 10) == {"sent": 1}
    turn, = normalize_session_envelope(api.request.call_args.kwargs["body"])["turns"]
    assert turn["response_text"] == "Retry succeeded"
    assert len(turn["tool_calls"]) == 2 and turn["tool_results"] == [] and "used_skills" not in turn
    assert turn["capture"] == {"source": "antigravity-hooks", "status": "partial", "unpaired_tool_calls": 2,
                               "gaps": ["tool-result-unattributed"]}
    assert "PRIVATE" not in json.dumps(turn)


@pytest.mark.parametrize("callback", ["full", "missing", "duplicate-id"])
def test_identical_parallel_calls_keep_their_native_result_ids(integration, callback):
    _, path, event = integration
    at = time.time()
    args = {"Path": "check.txt"}
    def row(i, kind, origin="MODEL", **fields):
        return {"step_index": i, "source": origin, "type": kind, "status": "DONE", "created_at": iso(at), **fields}

    calls = [{"name": "read_file", "args": args}] * 2
    write_jsonl(path, [row(0, "USER_INPUT", "USER_EXPLICIT", content=event["lastUserInput"]),
                      row(1, "PLANNER_RESPONSE", tool_calls=calls), row(2, "GENERIC", content="Second completed"),
                      row(3, "GENERIC", content="First completed"), row(4, "PLANNER_RESPONSE", content="Done")])
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "PreInvocation", "initialNumSteps": 1,
                                                   "invocationNum": 0})
    callbacks = [(3, "first"), (2, "first" if callback == "duplicate-id" else "second")]
    for step, ident in callbacks[:1] if callback == "missing" else callbacks:
        assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "PostToolUse", "stepIdx": step,
            "toolCall": {"id": ident, "name": "read_file", "args": args}})
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "Stop", "fullyIdle": True,
                                                   "terminationReason": "NO_TOOL_CALL"})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "ok"})
    assert capture.drain("demo", api, now=at + 5) == {"sent": 1}
    turn, = normalize_session_envelope(api.request.call_args.kwargs["body"])["turns"]
    assert len(turn["tool_calls"]) == 2
    if callback != "full":
        assert {r["tool_call_id"]: r["content"] for r in turn["tool_results"]} == (
            {"first": "First completed"} if callback == "missing" else {})
        assert turn["capture"]["status"] == "partial"
        assert turn["capture"]["unpaired_tool_calls"] == (1 if callback == "missing" else 2)
    else:
        assert {r["tool_call_id"]: r["content"] for r in turn["tool_results"]} == {
            "first": "First completed", "second": "Second completed"}
        assert turn["capture"]["status"] == "native"


def test_missing_antigravity_final_journal_is_reported_as_a_gap(integration):
    _, _, event = integration
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "PreInvocation", "initialNumSteps": 1,
                                                   "invocationNum": 0})
    assert capture.enqueue("demo", "antigravity", {**event, "hookEventName": "Stop", "fullyIdle": True,
                                                   "terminationReason": "NO_TOOL_CALL"})
    api = Mock()
    assert capture.drain("demo", api, now=time.time() + 10) == {"waiting": 1}
    assert capture.drain("demo", api, now=time.time() + 100) == {"turn_unavailable": 1}
    issue, = (profile_key("demo") / "capture-issues").glob("*.json")
    assert json.loads(issue.read_text())["runtime"] == "antigravity"
    api.request.assert_not_called()
