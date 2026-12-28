import base64
import json
import time
from unittest.mock import Mock

import pytest

from team_skills.library.bundle import bundle_tree_sha256
from teamevolver.client import bundles, capture, reporting, trae_harness
from teamevolver.client.local import atomic_json, profile_key, set_runtime_capture_scope


def bundle(files, *, version=1, name="workflow"):
    return {"name": name, "skill_id": "skill-01", "version": version, "tree_sha256": bundle_tree_sha256(files),
            "files": [{"path": k, "content_b64": base64.b64encode(v).decode()} for k, v in files.items()]}


def published(name="workflow"):
    content = (b"---\r\nname: 'workflow'\r\ndescription: A workflow\r\nmetadata:\r\n  custom: true\r\n---\r\n"
               + b"Body")
    return {**bundle({"SKILL.md": content}, name=name), "name": name}


@pytest.fixture
def trae_env(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    monkeypatch.setenv("TRAE_CHAT_SESSION_ID", "chat-1")
    skills = tmp_path / "trae-skills"
    monkeypatch.setenv("TRAE_SKILLS_DIR", str(skills))
    harness = tmp_path / "harness"
    monkeypatch.setenv("TRAE_HARNESS_ROOT", str(harness))
    project = tmp_path / "repo"
    project.mkdir()
    cfg = {"url": "http://te.example:52127", "tenant": "pilot", "user_id": "alice", "runtime": "trae",
           "runtimes": ["trae"], "features": {"capture": {"mode": "auto", "scope": "global"}}}
    atomic_json(profile_key("default") / "config.json", cfg)
    set_runtime_capture_scope("default", "trae", scope="global")
    bundles.install("default", skills, [published()])
    return project, harness, skills


def event(kind, data, ident="e"):
    return json.dumps({"event_id": ident, "wire": {"event_type": kind, "data": data}})


def write_events(path, lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for line in lines:
            stream.write(line + "\n")


def turn_lines(created_ms, project, *, skill="workflow"):
    return [
        event("metadata", {"session_id": "chat-1", "turn_id": "turn-1", "created_at": created_ms, "cwd": str(project),
                           "user_message_context": {"parsed_query": ["Fix the bug"]}}),
        event("plan_item", {"tool_call_info": {
            "id": "pi_1", "name": "Skill", "params": {"name": skill, "args": "do work"},
            "result": {"status": "success", "error_message": "", "data": {"content": "loaded"}}}}),
        event("plan_item", {"tool_call_info": {
            "id": "pi_2", "name": "Shell", "params": {"command": "pytest -q"},
            "result": {"status": "success", "error_message": "", "data": {"exit_code": 0, "output": "ok"}}}}),
    ]


def test_scan_captures_tool_calls_incrementally(trae_env):
    project, harness, _ = trae_env
    path = harness / "chat-1" / "turn-1.events.jsonl"
    created = int((time.time() + 1) * 1000)
    write_events(path, turn_lines(created, project))
    assert trae_harness.scan("default") == {"trae_harness_files": 1}
    turns = trae_harness.load_turns("default", "chat-1")
    assert len(turns) == 1 and [c["name"] for c in turns[0]["tool_calls"]] == ["Skill", "Shell"]
    assert turns[0]["prompts"] == ["Fix the bug"] and turns[0]["created_at_ms"] == created
    assert trae_harness.scan("default") == {}
    write_events(path, [event("plan_item", {"tool_call_info": {
        "id": "pi_3", "name": "Read", "params": {"file_path": "/tmp/x"},
        "result": {"status": "success", "error_message": "", "data": {"content": "x"}}}})])
    assert trae_harness.scan("default") == {"trae_harness_files": 1}
    turns = trae_harness.load_turns("default", "chat-1")
    assert [c["id"] for c in turns[0]["tool_calls"]] == ["pi_1", "pi_2", "pi_3"]


def test_report_supplements_tool_calls_used_and_injected_skills(trae_env):
    project, harness, _ = trae_env
    created = int((time.time() + 5) * 1000)
    write_events(harness / "chat-1" / "turn-1.events.jsonl", turn_lines(created, project))
    raw = {"turns": [{
        "prompt_text": "Fix the bug", "response_text": "Done",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created / 1000)),
    }]}
    doc = reporting.build_report(
        raw, runtime="trae", project=project, user="alice", since=0,
        known=bundles.skill_observer("default"), tool_content="text",
        now=created / 1000 + 5, profile="default")
    turn = doc["turns"][0]
    assert [call["function"]["name"] for call in turn["tool_calls"]] == ["Skill", "Shell"]
    assert "pytest -q" in turn["tool_calls"][1]["function"]["arguments"]
    assert turn["tool_results"][1]["tool_call_id"] == "pi_2"
    assert turn["used_skills"] == ["workflow"]
    assert turn["skill_refs"] == [{"name": "workflow", "skill_id": "skill-01", "used": True,
                                   "source": "tool-path", "event_id": "pi_1"},
                                  {"name": "workflow", "skill_id": "skill-01", "version": 1,
                                   "source": "configured", "used": False}]
    assert turn["injected_skills"] == ["workflow"]


def test_report_prefers_native_tool_calls_and_honors_omit_policy(trae_env):
    project, harness, _ = trae_env
    created = int((time.time() + 5) * 1000)
    write_events(harness / "chat-1" / "turn-1.events.jsonl", turn_lines(created, project))
    own = [{"id": "own-1", "type": "function", "function": {"name": "Read", "arguments": "{}"}}]
    raw = {"turns": [{"prompt_text": "Fix the bug", "response_text": "Done",
                      "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created / 1000)),
                      "tool_calls": own, "tool_results": []}]}
    doc = reporting.build_report(
        raw, runtime="trae", project=project, user="alice", since=0,
        known=bundles.skill_observer("default"), tool_content="omit",
        now=created / 1000 + 5, profile="default")
    assert [call["id"] for call in doc["turns"][0]["tool_calls"]] == ["pi_1", "pi_2"]
    assert doc["turns"][0]["tool_calls"][0]["function"]["name"] == "Skill"
    assert [r["tool_call_id"] for r in doc["turns"][0]["tool_results"]] == ["pi_1", "pi_2"]
    raw = {"turns": [{"prompt_text": "Fix the bug", "response_text": "Done",
                      "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created / 1000))}]}
    doc = reporting.build_report(
        raw, runtime="trae", project=project, user="alice", since=0,
        known=bundles.skill_observer("default"), tool_content="omit",
        now=created / 1000 + 5, profile="default")
    assert doc["turns"][0]["tool_calls"][0]["function"]["arguments"] == "[omitted by local capture policy]"


@pytest.mark.parametrize("scope", ["foreign", "unknown", "history", "revoked", "new-tenant"])
def test_trae_events_do_not_store_or_reuse_unbound_turns(trae_env, scope):
    from teamevolver.client.local import config

    project, harness, _ = trae_env
    other = project.parent / "other"
    other.mkdir()
    set_runtime_capture_scope("default", "trae", scope="project", project=project)
    at = int((time.time() + 5) * 1000)
    path = harness / "chat-1/turn-1.events.jsonl"
    if scope == "unknown":
        write_events(path, turn_lines(at, project)[1:])
    else:
        write_events(path, turn_lines(at - 3600_000 if scope == "history" else at,
                                      other if scope == "foreign" else project))
    result = trae_harness.scan("default")
    if scope in {"foreign", "history", "unknown"}:
        assert result == {}
        assert not list((profile_key("default") / "trae-turns").rglob("*.json"))
    else:
        assert result == {"trae_harness_files": 1}
        assert trae_harness.load_turns("default", "chat-1")
        if scope == "revoked":
            set_runtime_capture_scope("default", "trae", scope="off")
        else:
            atomic_json(profile_key("default") / "config.json", {**config("default"), "tenant": "another"})
    assert trae_harness.load_turns("default", "chat-1") == []


@pytest.mark.parametrize("variant", ["exact", "other-id", "other-args", "other-project", "ambiguous-turn", "reused-id"])
def test_hook_only_recovers_a_missing_result_with_exact_native_call_identity(trae_env, variant):
    project, harness, _ = trae_env
    start = time.time()
    other = project.parent / "other"
    other.mkdir()
    set_runtime_capture_scope("default", "trae", scope="project", project=project)
    path = harness / "chat-1/turn-1.events.jsonl"

    def native_lines(turn_id):
        return [event("metadata", {"session_id": "chat-1", "turn_id": turn_id,
                                   "created_at": int((start + 1) * 1000),
                                   "cwd": str(other if variant == "other-project" else project),
                                   "user_message_context": {"parsed_query": ["Read the file"]}}),
                event("plan_item", {"tool_call_info": {
                    "id": "other" if variant == "other-id" else "read-known", "name": "Read",
                    "params": {"path": "elsewhere" if variant == "other-args" else "missing.txt"},
                    "result": {"status": "failed", "error_message": "File does not exist", "data": {}}}})]

    write_events(path, native_lines("turn-1"))
    if variant == "ambiguous-turn":
        write_events(path.with_name("turn-2.events.jsonl"), native_lines("turn-2"))
    if variant == "reused-id":
        write_events(path, [event("plan_item", {"tool_call_info": {
            "id": "read-known", "name": "Read", "params": {"path": "not-the-same.txt"},
            "result": {"status": "failed"}}})])
    hook = {"session_id": "chat-1", "cwd": str(project)}
    for kind, fields in [
        ("UserPromptSubmit", {"prompt": "Read the file"}),
        ("PreToolUse", {"tool_name": "Read", "tool_use_id": "read-known", "tool_input": {"path": "missing.txt"}}),
        ("Stop", {"last_assistant_message": "Attempted"}),
    ]:
        assert capture.enqueue("default", "trae", {**hook, "hook_event_name": kind, **fields})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    when = time.time() + (5 if variant == "exact" else 40)
    outcome = capture.drain("default", api, now=when)
    assert outcome["sent"] == 1
    t, = api.request.call_args.kwargs["body"]["turns"]
    assert {c["id"] for c in t["tool_calls"]} == {"read-known"}
    if variant == "exact":
        assert t["capture"]["status"] == "native"
        result, = t["tool_results"]
        assert result["tool_call_id"] == "read-known" and result["has_error"]
    else:
        assert t["capture"]["status"] == "partial" and not t["tool_results"]
    assert capture.drain("default", api, now=when + 4) == {}
    api.request.assert_called_once()


def test_replaced_trae_journal_drops_its_old_cached_evidence(trae_env):
    project, harness, _ = trae_env
    path = harness / "chat-1/turn-1.events.jsonl"
    created = int((time.time() + 5) * 1000)
    write_events(path, turn_lines(created, project))
    assert trae_harness.scan("default") == {"trae_harness_files": 1}
    assert trae_harness.load_turns("default", "chat-1")
    replacement = path.with_suffix(".new")
    write_events(replacement, turn_lines(created, project)[1:])  # This inode has no scoped metadata.
    replacement.replace(path)
    trae_harness.scan("default")
    assert not trae_harness.load_turns("default", "chat-1")
