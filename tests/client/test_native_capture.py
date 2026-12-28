import base64
import json
import time
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import normalize_session_envelope
from teamevolver.client import bundles, capture, native_hooks, native_sessions, qoder_capture, reporting, ui
from teamevolver.client.__main__ import main
from teamevolver.client.local import atomic_json, profile_key, read_json, set_runtime_capture_scope
from tests.support.client import write_jsonl

RUNTIMES = ["cursor", "hermes-agent", "opencode", "pi-agent", "qoder", "qwenwork"]


@pytest.fixture
def native_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project, logs = tmp_path / "project", tmp_path / "qoder-transcripts"
    project.mkdir()
    logs.mkdir()
    cfg = {"url": "http://127.0.0.1:52127", "tenant": "test", "user_id": "alice",
           "runtimes": RUNTIMES, "features": {"capture": {"mode": "auto"}},
           "transcript_roots": {"qoder": str(logs)}}
    base = profile_key("native")
    atomic_json(base / "config.json", cfg)
    for runtime in RUNTIMES:
        set_runtime_capture_scope("native", runtime, scope="project", project=project)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    return cfg, project, logs, base, api


def _cursor_events(cwd, generation):
    fields = {"conversation_id": "cursor-conv", "generation_id": generation, "workspace_roots": [str(cwd)]}
    call = {"tool_name": "Read", "tool_use_id": "call-1", "tool_input": {"path": "fixture"}}
    return [{**fields, "hook_event_name": kind, **data} for kind, data in (
        ("beforeSubmitPrompt", {"prompt": "Read the fixture"}),
        ("preToolUse", call),
        ("postToolUse", {**call, "tool_output": "A genuine tool result"}),
        ("afterAgentResponse", {"text": "Read and checked the fixture"}),
        ("stop", {"status": "completed"}),
    )]


def test_cursor_setup_requires_all_events_in_native_config_dir(native_profile, monkeypatch, tmp_path):
    root = tmp_path / "cursor-state"
    monkeypatch.setenv("CURSOR_CONFIG_DIR", str(root))
    path = root / "hooks.json"
    cmd = {"command": "another hook"}
    atomic_json(path, {"version": 1, "hooks": {"stop": [cmd]}})
    assert capture.install_hooks("cursor", "native")["path"] == str(path)
    assert ui._hook_installed("cursor", "native")
    assert bundles.default_skill_dir("cursor") == root / "skills"
    doc = read_json(path)
    del doc["hooks"]["postToolUse"]
    atomic_json(path, doc)
    assert not ui._hook_installed("cursor", "native")
    assert native_hooks.default_path("cursor") == path
    capture.install_hooks("cursor", "native", remove=True)
    assert read_json(path)["hooks"] == {"stop": [cmd]}


@pytest.mark.parametrize("stdin", [b'{"hook_event_name":"preToolUse","workspace_roots":["/not-authorized"]}', b"{"])
def test_cursor_native_callback_is_neutral_when_capture_skips(stdin, native_profile, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", SimpleNamespace(buffer=BytesIO(stdin)))
    assert main(["--profile", "native", "capture", "hook", "--runtime", "cursor"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {} and not out.err


def test_cursor_joins_only_complete_authorized_generations_and_dedupes(native_profile):
    _, project, _, base, api = native_profile
    good = _cursor_events(project, "good-generation")
    incomplete = _cursor_events(project, "missing-result")
    cancelled = _cursor_events(project, "cancelled")
    cancelled[-1]["status"] = "aborted"
    unauthorized = _cursor_events(project.parent, "outside")
    for row in [*good, *incomplete[:2], *incomplete[3:], *cancelled]:
        capture.enqueue("native", "cursor", row)
    assert not any(capture.enqueue("native", "cursor", row) for row in unauthorized)

    assert capture.drain("native", api, quiet=0, now=time.time() + 110) == {"sent": 1, "turn_unavailable": 1}
    body = api.request.call_args.kwargs["body"]
    assert body["runtime"] == {"type": "cursor"}
    turn = body["turns"][0]
    assert turn["response_text"] == "Read and checked the fixture"
    assert turn["tool_results"][0]["tool_call_id"] == turn["tool_calls"][0]["id"] == "call-1"
    for row in good:
        assert not capture.enqueue("native", "cursor", row)
    assert len(list((base / "capture-cursors").glob("*.json"))) == 1


def test_cursor_records_native_failure_without_counting_child_events_as_main(native_profile):
    _, project, _, _, api = native_profile
    prompt, call, returned, answer, stop = _cursor_events(project, "failed-read")
    parent = "spawn-id"
    assert not capture.enqueue("native", "cursor", {**prompt, "agent_id": "child"})
    assert capture.enqueue("native", "cursor", prompt)
    assert not capture.enqueue("native", "cursor", {**call, "parent_tool_call_id": parent})
    assert not capture.enqueue("native", "cursor", {**returned, "parent_tool_call_id": parent})
    assert capture.enqueue("native", "cursor", call)
    assert capture.enqueue("native", "cursor", {**call, "hook_event_name": "postToolUseFailure",
                                                "error_message": "File does not exist", "failure_type": "error"})
    assert capture.enqueue("native", "cursor", {**answer, "text": "The test file was not found"})
    assert capture.enqueue("native", "cursor", stop)
    assert capture.drain("native", api, quiet=0, now=time.time() + 10) == {"sent": 1}
    turn, = normalize_session_envelope(api.request.call_args.kwargs["body"])["turns"]
    assert turn["capture"]["source"] == "cursor-hooks"
    assert turn["tool_results"] == [{"tool_call_id": "call-1", "tool_name": "Read",
                                     "content": "File does not exist", "has_error": True}]
    assert "used_skills" not in turn


def test_pi_snapshot_only_uses_active_branch_and_skips_history(native_profile):
    _, project, _, base, api = native_profile
    now = time.time() + 3
    ident = "pi-active"
    header = {"type": "session", "id": ident, "cwd": str(project), "te_active_branch": True}

    def msg(key, parent, role, content, at, **extra):
        return {"type": "message", "id": key, "parentId": parent,
                "message": {"role": role, "content": content, "timestamp": at, **extra}}

    rows = [header, msg("old", None, "user", "Historic", now - 3600),
            msg("old-reply", "old", "assistant", "Previous answer", now - 3599, stopReason="stop"),
            msg("active", "old-reply", "user", "New request", now),
            msg("active-answer", "active", "assistant", [{"type": "text", "text": "New answer"},
                {"type": "thinking", "thinking": "private"}], now + 1, stopReason="stop")]

    branch = {"id": ident, "cwd": str(project), "rows": rows}
    fork = msg("side-branch", "old", "user", "Side task", now)
    assert not capture.snapshot("native", "pi-agent", {**branch, "rows": [*rows, fork]})
    assert capture.snapshot("native", "pi-agent", branch)
    assert capture.drain("native", api, quiet=0, now=now + 1) == {"sent": 1}
    body = api.request.call_args.kwargs["body"]
    assert [t["prompt_text"] for t in body["turns"]] == ["New request"]
    assert "private" not in json.dumps(body)
    assert not list((base / "capture-snapshots").glob("*.jsonl"))


def test_pi_only_credits_a_witnessed_slash_skill_and_does_not_report_injected_body(native_profile):
    cfg, project, _, base, api = native_profile
    skills = project / ".agents" / "skills"
    cfg["features"]["team_skills"] = {"dests": {"pi-agent": str(skills)}}
    atomic_json(base / "config.json", cfg)
    content = b"---\nname: verify\n---\nPRIVATE integration Skill body\n"
    bundles.install("native", skills, [{
        "name": "verify", "skill_id": "team-verify", "version": 2,
        "tree_sha256": bundles.hash_tree({"SKILL.md": content}),
        "files": [{"path": "SKILL.md", "content_b64": base64.b64encode(content).decode()}],
    }])
    now = time.time() + 3
    ident = "pi-skill"
    skill = skills / "verify" / "SKILL.md"
    body = content.decode().split("\n---\n")[1].strip()
    rows = [{"type": "session", "id": ident, "cwd": str(project), "te_active_branch": True}]
    previous = None
    for i, (role, text, activation) in enumerate([
        ("user", "/skill:verify actual task", {"name": "verify", "path": str(skill), "body": body}),
        ("assistant", "Verified", None),
        ("user", f'<skill name="verify" location="{skill}">\n{body}\n</skill>\n\nOther task', None),
        ("assistant", "Done", None),
    ]):
        key = f"m{i}"
        rows.append({"id": key, "type": "message", "parentId": previous, "timestamp": now + i,
                     "message": {"role": role, "content": text, "stopReason": "stop"},
                     **({"te_skill_activation": activation} if activation else {})})
        previous = key
    assert capture.snapshot("native", "pi-agent", {"id": ident, "cwd": str(project), "rows": rows})
    assert capture.drain("native", api, quiet=0, now=now + 10) == {"sent": 1}
    first, second = api.request.call_args.kwargs["body"]["turns"]
    assert first["prompt_text"] == "/skill:verify actual task" and first["used_skills"] == ["verify"]
    assert next(r for r in first["skill_refs"] if r["used"])["version"] == 2
    assert "used_skills" not in second and second["prompt_text"] == "/skill:verify Other task"
    assert body not in json.dumps([first, second])


def test_opencode_export_requires_durable_success_and_excludes_other_location(native_profile):
    _, project, _, _, api = native_profile
    now = time.time() + 2
    ident = "ses_example"

    def row(kind, key, dt, **fields):
        return {"type": kind, "id": key, "time": {"created": now + dt}, **fields}

    foreign = str(project.parent)
    messages = [
        row("user", "old-prompt", 0, text="Outside"),
        row("assistant", "old-answer", 1, content=[{"type": "text", "text": "Outside"}], finish="stop"),
        row("idle", "old-completion", 2, outcome="succeeded"),
        row("location-switched", "switch", 3, location={"directory": str(project)},
            previous={"location": {"directory": foreign}}),
        row("user", "prompt", 4, text="New user request"),
        row("assistant", "intermediate", 5, finish="tool-calls", content=[
            {"type": "tool", "id": "read-1", "name": "read",
             "state": {"status": "completed", "input": {"path": "probe"}, "content": [
                 {"type": "text", "text": "Read result"}, {"type": "file", "uri": "file://unused"}]}}]),
        row("assistant", "answer", 6, finish="stop", model={"id": "test-model", "providerID": "local"}, content=[
            {"type": "reasoning", "text": "TE_HIDDEN_REASONING_SENTINEL"}, {"type": "text", "text": "Final answer"}]),
        row("idle", "completion", 7, outcome="succeeded"),
    ]
    export = {"info": {"id": ident, "location": {"directory": str(project)}, "outcome": "succeeded"},
              "messages": messages}
    assert native_sessions.opencode_export(export, ident, str(project), now + 8) == []
    rows = native_sessions.opencode_export(export, ident, str(project), now)
    assert "TE_HIDDEN_REASONING_SENTINEL" not in json.dumps(rows)
    assert capture.snapshot("native", "opencode", {"id": ident, "cwd": str(project), "rows": rows})
    assert capture.drain("native", api, quiet=0, now=now + 8) == {"sent": 1}
    actual = api.request.call_args.kwargs["body"]["turns"]
    assert [r["prompt_text"] for r in actual] == ["New user request"]
    assert actual[0]["models"] == ["test-model"]
    assert actual[0]["tool_results"][0]["content"] == "Read result"


@pytest.mark.parametrize("with_timeout", [False, True])
def test_opencode_late_older_export_cannot_replace_queued_turns(native_profile, with_timeout):
    from teamevolver.client.http import ApiError

    _, project, _, base, api = native_profile
    at = time.time() + 2
    ident = "ses_ordered"
    rows = [{"type": "te_opencode_session", "id": ident, "cwd": str(project)}]
    doc = {"id": ident, "cwd": str(project)}
    for i in range(3):
        start = at + i * 4
        rows.extend([{"type": "user", "id": f"u{i}", "text": f"Question {i}", "time": {"created": start}},
                     {"type": "assistant", "id": f"a{i}", "finish": "stop", "time": {"created": start + 1},
                      "content": [{"type": "text", "text": f"Answer {i}"}]},
                     {"type": "idle", "id": f"i{i}", "outcome": "succeeded", "time": {"created": start + 2}}])
    assert capture.snapshot("native", "opencode", {**doc, "rows": rows})
    marker, = (base / "capture-inbox").glob("*.json")
    original = marker.read_bytes()
    if with_timeout:
        api.request.side_effect = ApiError(0, {})
        assert capture.drain("native", api, quiet=0, now=at + 30) == {"TE_UNREACHABLE": 1, "queued": 1}
        api.request.side_effect = None
    assert capture.snapshot("native", "opencode", {**doc, "rows": rows[:4]})
    assert capture.snapshot("native", "opencode", {**doc, "rows": rows})
    assert marker.read_bytes() == original
    assert capture.drain("native", api, quiet=0, now=at + 31) == {"sent": 1}
    payload = api.request.call_args.kwargs["body"]
    assert [turn["response_text"] for turn in payload["turns"]] == [f"Answer {i}" for i in range(3)]
    if with_timeout:
        assert api.request.call_args_list[0].kwargs["body"] == payload
    assert capture.drain("native", api, quiet=0, now=at + 40) == {}
    assert api.request.call_count == 1 + int(with_timeout)


def test_opencode_links_a_completed_child_to_the_native_tool_and_checks_its_parent(native_profile, monkeypatch):
    from teamevolver.client import opencode_children

    _, cwd, _, _, api = native_profile
    start = time.time() + 1

    def message(kind, key, offset, **fields):
        return {"id": key, "type": kind, "time": {"created": start + offset}, **fields}

    info = {"id": "ses_parent", "location": {"directory": str(cwd)}, "outcome": "succeeded"}
    parent = {"info": info, "messages": [message("user", "u", 0, text="Check the Skill"),
              message("assistant", "delegate", 1, finish="tool-calls", content=[{
                  "type": "tool", "name": "subagent", "id": "spawn", "state": {"status": "completed",
                      "metadata": {"sessionID": "ses_child"},
                      "input": {"agent": "Reader", "prompt": "Check the Skill"},
                      "content": "started child"},
              }]), message("assistant", "a", 2, finish="stop", content=[{"type": "text", "text": "Started."}]),
              message("idle", "i", 3, outcome="succeeded"),
              message("synthetic", "s", 7,
                      metadata={"source": "subagent", "state": "completed", "childID": "ses_child"}),
              message("idle", "i2", 8, outcome="succeeded")]}
    children = {"info": {**info, "id": "ses_child", "parentID": "ses_parent"}, "messages": [
        message("user", "cu", 1, text="Check the Skill"),
        message("assistant", "ca", 2, finish="tool-calls", content=[{"type": "tool", "id": "used", "name": "skill",
            "state": {"status": "completed", "input": {"name": "workflow"}, "content": "observed"}}]),
        message("assistant", "ca2", 5, finish="stop", content=[{"type": "text", "text": "Verified."}]),
        message("idle", "ci", 6, outcome="succeeded"),
    ]}
    monkeypatch.setattr(opencode_children, "read_export", lambda *_: children)
    rows = native_sessions.opencode_export(parent, "ses_parent", str(cwd), start)
    snap = {"id": "ses_parent", "cwd": str(cwd)}
    assert capture.snapshot("native", "opencode", {**snap, "rows": rows})
    enriched = opencode_children.append_children(list(rows), parent, "ses_parent", str(cwd), "/opencode", lambda: True)
    assert capture.snapshot("native", "opencode", {**snap, "rows": enriched})
    assert capture.snapshot("native", "opencode", {**snap, "rows": rows})  # Same idle, fewer verified children.
    assert capture.drain("native", api, quiet=0, now=start + 10) == {"sent": 1}
    parent_turn, = api.request.call_args.kwargs["body"]["turns"]
    child, = parent_turn["agent_threads"]
    assert child["parent_tool_call_id"] == "spawn" and child["used_skills"] == ["workflow"]
    assert child["tool_results"][0]["tool_call_id"] == "used"
    children["info"]["parentID"] = "ses_unrelated"
    other = native_sessions.opencode_export(parent, "ses_parent", str(cwd), start)
    opencode_children.append_children(other, parent, "ses_parent", str(cwd), "/opencode", lambda: True)
    assert all(row["type"] != "te_opencode_child" for row in other)


def test_qoder_only_reads_configured_transcript_root_and_session_id(native_profile):
    _, project, logs, _, api = native_profile
    now = time.time() + 2
    ident = "Qoder-native-1"
    rows = [{"type": "user", "sessionId": ident, "cwd": str(project), "timestamp": now,
             "uuid": "u", "message": {"content": "Prompt"}},
            {"type": "assistant", "sessionId": ident, "cwd": str(project), "timestamp": now + 1,
             "uuid": "a", "message": {"content": "Completed", "stop_reason": "end_turn"}}]
    source = write_jsonl(logs / "native.jsonl", rows)
    event = {"hook_event_name": "SessionEnd", "transcript_path": str(source), "cwd": str(project),
             "session_id": ident}
    assert not capture.enqueue("native", "qoder", {**event, "transcript_path": str(project / source.name)})
    assert capture.enqueue("native", "qoder", event)
    assert capture.drain("native", api, quiet=0, now=now + 5) == {"sent": 1}
    assert api.request.call_args.kwargs["body"]["runtime"] == {"type": "qoder"}


def test_qoder_active_branch_only_joins_parallel_results_for_the_observed_user_prompt(native_profile):
    _, cwd, logs, _, api = native_profile
    at = time.time() + 2
    ident = "qoder-desktop"

    def row(kind, key, parent, contents, **data):
        return {"type": kind, "uuid": key, "parentUuid": parent, "sessionId": ident,
                "timestamp": at, "cwd": str(cwd), "message": {"content": contents}, **data}

    def user(key, parent, prompt):
        return row("user", key, parent, "PRIVATE RUNTIME INSTRUCTIONS", origin={"kind": "human"},
                   promptId=key, humanInput={"text": prompt})

    def results(key, parent, call, content, **data):
        return row("user", key, parent, [{"type": "tool_result", "tool_use_id": call, "content": content,
                                          "is_error": call == "failed"}], sourceToolAssistantUUID=parent,
                   promptId=data.pop("promptId", "u1"), **data)

    def call(key):
        return {"type": "tool_use", "id": key, "name": "Read", "input": {"file_path": key}}

    rows = [{"type": "workspace-directories", "sessionId": ident, "directories": [str(cwd)]},
            user("u1", None, "Read two files"), row("assistant", "parallel-1", "u1", [call("file"), call("foreign")]),
            row("assistant", "parallel-2", "parallel-1", [call("failed"), call("late"), call("conflicting")]),
            results("first", "parallel-1", "file", "Observed"),
            results("wrong-session", "parallel-1", "foreign", "FOREIGN", sessionId="unrelated"),
            results("wrong-workspace", "parallel-1", "foreign", "FOREIGN", cwd=str(cwd.parent)),
            results("same-id", "parallel-1", "file", "WRONG PROMPT", promptId="u2"),
            results("conflict1", "parallel-2", "conflicting", "Answer A"),
            results("conflict2", "parallel-2", "conflicting", "Answer B"),
            results("second", "parallel-2", "failed", "File missing"),
            row("assistant", "end1", "second", "Finished", message={"content": "Finished", "stop_reason": "end_turn"}),
            user("u2", "end1", "Follow up"), results("too-late", "parallel-2", "late", "STALE"),
            row("assistant", "end2", "u2", "Done", message={"content": "Done", "stop_reason": "end_turn"}),
            {"type": "active-leaf", "sessionId": ident, "leafUuid": "end2"}]
    turns = qoder_capture.parse(rows, ident)
    assert [t.prompts for t in turns] == [["Read two files"], ["Follow up"]]
    assert turns[0].results == {"file": ("Observed", False), "failed": ("File missing", True)}
    assert not turns[1].results
    write_jsonl(logs / "workspace" / (ident + ".jsonl"), rows)
    assert capture.drain("native", api, now=at + 5) == {"sent": 1}
    body = api.request.call_args.kwargs["body"]
    assert body["turns"][0]["capture"]["unpaired_tool_calls"] == 3
    assert "PRIVATE" not in json.dumps(body) and "WRONG PROMPT" not in json.dumps(body)
    assert not capture.drain("native", api, now=at + 10)
    api.request.assert_called_once()


def test_hermes_uses_single_exported_cli_session_and_retains_tool_pair(native_profile):
    _, project, _, _, api = native_profile
    now = time.time() + 3
    ident = "20261218_smoke"
    export = {"id": ident, "source": "cli", "messages": [
        {"role": "system", "content": "Not visible"},
        {"id": 1, "role": "user", "timestamp": now, "content": "Check the file"},
        {"id": 2, "role": "assistant", "timestamp": now, "tool_calls": [
            {"id": "h1", "function": {"name": "file_read", "arguments": '{"path":"fixture"}'}}]},
        {"id": 3, "role": "tool", "timestamp": now + 1, "tool_call_id": "h1", "content": "Observed result"},
        {"id": 4, "role": "assistant", "timestamp": now + 1, "content": "Done", "reasoning": "Not visible"},
    ]}
    header = {"type": "te_hermes_session", "id": ident, "cwd": str(project)}
    projected = native_sessions.hermes_projection(export)
    assert "Not visible" not in json.dumps(projected)
    child = native_sessions.hermes_projection({**export, "parent_session_id": "another-session"})
    assert not capture.snapshot("native", "hermes-agent", {"id": ident, "cwd": str(project), "rows": [header, child]})
    assert capture.snapshot("native", "hermes-agent", {
        "id": ident, "cwd": str(project), "rows": [header, projected]})
    assert capture.drain("native", api, quiet=0, now=now + 5) == {"sent": 1}
    turn = api.request.call_args.kwargs["body"]["turns"][0]
    assert turn["tool_results"][0]["tool_call_id"] == turn["tool_calls"][0]["id"] == "h1"


def test_qwenwork_desktop_uses_local_scope_and_preserves_override_label(native_profile, tmp_path):
    cfg, project, _, _, api = native_profile
    source = tmp_path / "observed.json"
    atomic_json(source, {"turns": [{"prompt_text": "Summarize these notes", "response_text": "Summary"}]})
    result = reporting.report_session(api, "native", cfg, runtime="qwenwork", project=project, source=source)
    assert result["runtime"] == "qwenwork" and result["receipt"]["ingestion_id"] == "receipt"
    assert api.request.call_args.kwargs["body"]["runtime"] == {"type": "qwenwork"}
