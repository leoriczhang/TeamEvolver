import base64
import json
import shutil
import subprocess
import time
from unittest.mock import Mock

import pytest

from session_ingestion.projections import session_list_meta
from team_skills.library.bundle import bundle_tree_sha256
from teamevolver.client import bundles, capture, reporting, transcripts
from teamevolver.client.local import (
    ClientError,
    atomic_json,
    config,
    profile_key,
    set_runtime_capture_scope,
)
from teamevolver.client.transcripts import Turn
from tests.support.client import write_jsonl


def _bundle(files):
    return {"name": "workflow", "skill_id": "skill-01", "version": 1, "tree_sha256": bundle_tree_sha256(files),
            "files": [{"path": k, "content_b64": base64.b64encode(v).decode()} for k, v in files.items()]}


def test_codex_capture_enriches_tool_calls_used_and_injected_skills(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project, logs, skills = tmp_path / "project", tmp_path / "codex-logs", tmp_path / "codex-skills"
    project.mkdir()
    logs.mkdir()
    content = b"---\nname: workflow\ndescription: A workflow\n---\nBody\n"
    bundles.install("default", skills, [_bundle({"SKILL.md": content})])
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "codex", "runtimes": ["codex"],
        "features": {"capture": {"mode": "auto"}, "team_skills": {"dests": {"codex": str(skills)}}},
        "transcript_roots": {"codex": str(logs)},
    })
    set_runtime_capture_scope("default", "codex", scope="project", project=project)
    start = time.time() + 2
    skill_md = skills / "workflow" / "SKILL.md"
    rows = [
        {"type": "session_meta", "payload": {"id": "abc123", "cwd": str(project)}},
        {"type": "event_msg", "timestamp": start, "payload": {"type": "task_started", "turn_id": "t1"}},
        {"type": "event_msg", "timestamp": start, "payload": {"type": "user_message", "message": "Use the skill"}},
        {"type": "response_item", "timestamp": start + 1, "payload": {
            "type": "function_call", "call_id": "c1", "name": "exec_command",
            "arguments": json.dumps({"cmd": f"cat {skill_md}"})}},
        {"type": "response_item", "timestamp": start + 2, "payload": {
            "type": "function_call_output", "call_id": "c1", "output": skill_md.read_text()}},
        {"type": "event_msg", "timestamp": start + 3, "payload": {
            "type": "task_complete", "turn_id": "t1", "last_agent_message": "Done"}},
    ]
    source = write_jsonl(logs / "rollout.jsonl", rows)
    assert capture.enqueue("default", "codex", {
        "session_id": "abc123", "transcript_path": str(source), "hook_event_name": "Stop", "cwd": str(project)})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    assert capture.drain("default", api, quiet=0, now=start + 5) == {"sent": 1}
    turn = api.request.call_args.kwargs["body"]["turns"][0]
    assert turn["tool_calls"][0]["function"]["name"] == "exec_command"
    assert turn["tool_results"][0]["tool_call_id"] == "c1"
    assert turn["used_skills"] == ["workflow"]
    assert turn["skill_refs"][0]["name"] == "workflow"
    assert turn["injected_skills"] == ["workflow"]


def test_skill_tool_accepts_claude_style_argument_and_unknown_runtime_has_no_injected(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / "claude-skills"
    bundles.install("default", skills, [_bundle({"SKILL.md": b"version 1\n"})])
    lookup = bundles.skill_observer("default")
    turn = Turn("t", time.time() + 1, str(tmp_path))
    assert lookup(turn, "Skill", {"skill": "workflow", "args": "run"}, "loaded")["name"] == "workflow"
    assert lookup(turn, "skill_view", {"name": "workflow"}, "loaded")["name"] == "workflow"
    assert bundles.injected_skills("default", "deepseek-harness")(turn) == []


def test_deepseek_default_plain_jsonl_root_is_watched_without_explicit_config(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh"))
    project = tmp_path / "project"
    project.mkdir()
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "deepseek-harness", "runtimes": ["deepseek-harness"],
        "features": {"capture": {"mode": "auto"}},
    })
    set_runtime_capture_scope("default", "deepseek-harness", scope="project", project=project)
    start = int((time.time() + 1) * 1000)
    sid = "dsh1"
    write_jsonl(tmp_path / "dsh" / "sessions" / "project" / sid / "session.v3.jsonl", [
        {"type": "session", "version": 3, "id": sid, "cwd": str(project), "createdAt": start},
        {"seq": 0, "type": "turn/start", "time": start, "data": {"turn": 1}},
        {"seq": 1, "type": "user/message", "time": start, "data": {"content": "Task"}},
        {"seq": 2, "type": "assistant/message", "time": start,
         "data": {"message": {"content": [{"type": "text", "text": "Done"}]}}},
        {"seq": 3, "type": "turn/end", "time": start + 1, "data": {"reason": {"kind": "completed"}}},
    ])
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    assert capture.drain("default", api, quiet=0, now=time.time() + 10).get("sent") == 1
    assert api.request.call_args.kwargs["body"]["runtime"] == {"type": "deepseek-harness"}


def test_workbuddy_skill_report_gets_injected_skills_from_configured_dest(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / "codebuddy-skills"
    bundles.install("default", skills, [_bundle({"SKILL.md": b"version 1\n"})])
    project = tmp_path / "project"
    project.mkdir()
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "workbuddy", "runtimes": ["workbuddy"],
        "features": {"capture": {"mode": "auto"},
                     "team_skills": {"dests": {"workbuddy": str(skills)}}},
    })
    set_runtime_capture_scope("default", "workbuddy", scope="project", project=project)
    from teamevolver.client import reporting
    doc = reporting.build_report(
        {"turns": [{"prompt_text": "Do it", "response_text": "Done"}]},
        runtime="workbuddy", project=project, user="alice", since=0,
        known=bundles.skill_observer("default"), tool_content="text", profile="default")
    assert doc["turns"][0]["injected_skills"] == ["workflow"]


def test_opencode_snapshot_capture_includes_injected_skills(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project, skills = tmp_path / "project", tmp_path / "opencode-skills"
    project.mkdir()
    bundles.install("default", skills, [_bundle({"SKILL.md": b"version 1\n"})])
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "opencode", "runtimes": ["opencode"],
        "features": {"capture": {"mode": "auto"}, "team_skills": {"dests": {"opencode": str(skills)}}},
    })
    set_runtime_capture_scope("default", "opencode", scope="project", project=project)
    now = time.time() + 2
    ident = "ses_injected"
    rows = [
        {"type": "te_opencode_session", "id": ident, "cwd": str(project)},
        {"type": "user", "id": "u1", "time": {"created": now}, "text": "Use skill"},
        {"type": "assistant", "id": "a1", "time": {"created": now + 1}, "finish": "stop",
         "content": [{"type": "text", "text": "Done"}]},
        {"type": "idle", "id": "i1", "time": {"created": now + 2}, "outcome": "succeeded"},
    ]
    assert capture.snapshot("default", "opencode", {"id": ident, "cwd": str(project), "rows": rows})
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    assert capture.drain("default", api, quiet=0, now=now + 5) == {"sent": 1}
    turn = api.request.call_args.kwargs["body"]["turns"][0]
    assert turn["injected_skills"] == ["workflow"]


def test_workbuddy_transcript_watch_parses_items_and_enriches_skills(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project, skills = tmp_path / "project", tmp_path / "wb-skills"
    root = home / ".workbuddy" / "projects"
    project.mkdir()
    bundles.install("default", skills, [_bundle({"SKILL.md": b"version 1\n"})])
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "workbuddy", "runtimes": ["workbuddy"],
        "features": {"capture": {"mode": "auto"}, "team_skills": {"dests": {"workbuddy": str(skills)}}},
    })
    set_runtime_capture_scope("default", "workbuddy", scope="project", project=project)
    now = time.time() + 2
    ident = "11111111-2222-3333-4444-555555555555"
    skill_md = skills / "workflow" / "SKILL.md"
    rows = [
        {"type": "message", "role": "user", "cwd": str(project), "timestamp": now,
         "content": [{"type": "input_text",
                      "text": "<system-reminder>ctx</system-reminder><user_query>Use the skill</user_query>"}]},
        {"type": "function_call", "id": "row-call", "name": "Read", "callId": "c1", "timestamp": now + 1,
         "arguments": json.dumps({"file_path": str(skill_md)})},
        {"type": "function_call_result", "id": "row-result", "callId": "c1", "timestamp": now + 2,
         "output": {"type": "text", "text": "\n".join(
             f"{i:4}→{line}" for i, line in enumerate(skill_md.read_text().splitlines(), 1))
             + '\n<system-reminder data-role="tool-hint">Read lines 1-5 of 5 (68 bytes).</system-reminder>'},
         "status": "completed"},
        {"type": "message", "role": "assistant", "cwd": str(project), "timestamp": now + 3,
         "content": [{"type": "output_text", "text": "Done"}], "providerData": {"model": "observed-model"}},
        {"type": "acp-terminal-state", "cwd": str(project), "timestamp": now + 4, "stopReason": "end_turn"},
    ]
    write_jsonl(root / "-slug" / f"{ident}.jsonl", rows)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    counts = capture.drain("default", api, quiet=0, now=now + 5)
    assert counts.get("sent") == 1
    turn = api.request.call_args.kwargs["body"]["turns"][0]
    assert turn["prompt_text"] == "Use the skill"
    assert turn["response_text"] == "Done"
    assert turn["tool_calls"][0]["function"]["name"] == "Read"
    assert turn["tool_results"][0]["tool_call_id"] == "c1"
    assert turn["models"] == ["observed-model"]
    assert turn["used_skills"] == ["workflow"]
    assert turn["injected_skills"] == ["workflow"]
    assert next(r for r in turn["skill_refs"] if r["used"])["version"] == 1


def test_workbuddy_report_session_rejected_when_local_transcripts_present(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project = tmp_path / "project"
    project.mkdir()
    (home / ".workbuddy" / "projects" / "-slug").mkdir(parents=True)
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice",
        "runtime": "workbuddy", "runtimes": ["workbuddy"],
        "features": {"capture": {"mode": "auto"}},
    })
    set_runtime_capture_scope("default", "workbuddy", scope="project", project=project)
    source = tmp_path / "report.json"
    source.write_text(json.dumps({"turns": [{"prompt_text": "Task", "response_text": "Done"}]}))
    with pytest.raises(ClientError, match="captured automatically"):
        reporting.report_session(Mock(), "default", config("default"), runtime="workbuddy",
                                 project=project, source=source)


def test_available_versions_are_distinct_from_successful_use_in_omit_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / ".agents" / "skills"
    content = b"---\nname: workflow\n---\nWhole instructions\n"
    unused = {**_bundle({"SKILL.md": b"unused"}), "name": "catalog-only", "skill_id": "unused-01", "version": 2}
    bundles.install("default", skills, [_bundle({"SKILL.md": content}), unused])
    atomic_json(profile_key("default") / "config.json", {
        "user_id": "alice", "features": {"team_skills": {"dests": {"antigravity": str(skills)}}},
    })
    managed = skills / "workflow" / "SKILL.md"
    local = tmp_path / "local" / "skills" / "workflow" / "SKILL.md"
    local.parent.mkdir(parents=True)
    local.write_text("A different local Skill with the same name")
    now = time.time() + 5
    first = Turn("first", now, str(tmp_path), ["first"], "done", completed=now)
    first.call("local", "read_file", {"Path": str(local)})
    first.result("local", local.read_text())
    first.call("partial", "read_file", {"Path": str(managed), "EndLine": 1})
    first.result("partial", "Showing lines 1-1 of 4\n---")
    first.call("failed", "Skill", {"name": "catalog-only"})
    first.result("failed", "not found", True)
    second = Turn("second", now + 1, str(tmp_path), ["second"], "done", completed=now + 1)
    second.call("native", "read_file", {"Path": str(managed)})
    second.result("native", "Showing lines 1-4 of 4\n" + content.decode())
    packet = transcripts.envelope("antigravity", "chat", "alice", [first, second],
                                  **capture.evidence_options("default", "antigravity", "omit"))
    assert "Whole instructions" not in json.dumps(packet)
    old, new = packet["turns"]
    assert old["used_skills"] == new["used_skills"] == ["workflow"]
    assert old["tool_results"][-1]["has_error"] is True
    assert [(ref.get("skill_id"), ref.get("version")) for ref in old["skill_refs"] if ref["used"]] == [
        (None, None), ("skill-01", None),
    ]
    assert next(ref for ref in new["skill_refs"] if ref["used"])["version"] == 1
    meta = session_list_meta(packet)
    assert meta["available_skills"] == ["catalog-only", "workflow"]
    assert {(r["skill_id"], r["version"]) for r in meta["available_skill_versions"]} == {
        ("unused-01", "2"), ("skill-01", "1"),
    }
    assert {(r["skill_id"], r["version"]) for r in meta["used_skill_versions"]} == {
        (None, None), ("skill-01", None), ("skill-01", "1"),
    }


def test_delayed_capture_preserves_team_catalog_and_used_versions_across_sync(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / ".agents" / "skills"
    atomic_json(profile_key("default") / "config.json", {
        "user_id": "alice", "runtimes": ["antigravity"], "features": {"team_skills": {"dest": str(skills)}},
    })
    old = b"---\nname: workflow\n---\nOld private fixture instructions\n"
    new = b"---\nname: workflow\n---\nNew private fixture instructions\n"
    bundles.install("default", skills, [_bundle({"SKILL.md": old})])
    old_at = time.time()
    bundles.install("default", skills, [{**_bundle({"SKILL.md": new}), "version": 2}])
    turns = [Turn(key, at, str(tmp_path), [key], "Done", completed=at) for key, at in (
        ("old", old_at), ("new", time.time()),
    )]
    path = str(skills / "workflow" / "SKILL.md")
    turns[0].call("read-old", "run_command", {"CommandLine": json.dumps(f"cat '{path}'")})
    turns[0].result("read-old", "Command exited with code 0.\n\nCommand output:\n" + old.decode())
    turns[1].call("read-new", "read_file", {"Path": path})
    turns[1].result("read-new", new.decode())
    turns[1].call("stale", "Skill", {"name": "workflow"})
    turns[1].result("stale", old.decode())
    doc = transcripts.envelope("antigravity", "delayed", "alice", turns,
                               **capture.evidence_options("default", "antigravity", "omit"))
    assert "private fixture instructions" not in json.dumps(doc)
    meta = session_list_meta(doc)
    assert {r["version"] for r in meta["available_skill_versions"]} == {"1", "2"}
    assert {r["version"] for r in meta["used_skill_versions"] if r["skill_id"]} == {"1", "2"}
    old_ref, new_ref = [next(ref for ref in t["skill_refs"] if ref.get("skill_id") and ref["used"])
                        for t in doc["turns"]]
    assert (old_ref["version"], new_ref["version"]) == (1, 2)
    ledger = profile_key("default") / "skill-install-history.json"
    assert "private fixture instructions" not in ledger.read_text()


@pytest.mark.parametrize("named", [False, True], ids=["read", "activate"])
@pytest.mark.parametrize("identical_docs", [False, True], ids=["changed", "same-document"])
def test_mid_turn_skill_sync_distinguishes_use_from_catalog(tmp_path, monkeypatch, named, identical_docs):
    from teamevolver.client import skill_evidence

    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / ".agents" / "skills"
    runtime = "opencode"
    atomic_json(profile_key("default") / "config.json", {
        "user_id": "alice", "runtimes": [runtime], "features": {"team_skills": {"dests": {runtime: str(skills)}}},
    })
    before = b"---\nname: workflow\n---\nOld instructions\n"
    after = before if identical_docs else b"---\nname: workflow\n---\nNew instructions\n"
    bundles.install("default", skills, [_bundle({"SKILL.md": before})])
    started = time.time()
    bundles.install("default", skills, [{**_bundle({"SKILL.md": after, "notes.md": b"changed"}), "version": 2}])
    turn = Turn("transition", started, str(tmp_path), ["use after sync"], "Done", completed=time.time())
    path = str(skills / "workflow" / "SKILL.md")
    for call, data in [("old", before), ("new", after)]:
        turn.call(call, "Skill" if named else "Read", {"name": "workflow", "path": path})
        turn.result(call, data.decode())
    packet = transcripts.envelope(runtime, "chat", "alice", [turn], tool_content="omit",
                                  known=skill_evidence.observer("default", runtime),
                                  catalog=skill_evidence.catalog("default", runtime))
    projected, = packet["turns"]
    actual = {ref["event_id"]: ref.get("version") for ref in projected["skill_refs"] if ref["used"]}
    assert actual == ({"old": None, "new": None} if identical_docs else {"old": 1, "new": 2})
    assert [r["version"] for r in projected["skill_refs"] if not r["used"]] == [1]
    assert all("instructions" not in row["content"] for row in projected["tool_results"])


def test_trae_runcommand_hooks_pin_skill_from_successful_shell_read(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    runtime, profile = "trae", "default"
    skills = tmp_path / ".agents/skills"
    content = b"---\nname: workflow\n---\nNative Skill body\n"
    bundles.install(profile, skills, [_bundle({"SKILL.md": content})])
    cfg = {"url": "http://127.0.0.1:52110", "tenant": "test", "user_id": "alice", "runtimes": [runtime],
           "tool_content": "omit", "features": {"capture": {"mode": "auto"},
                                                 "team_skills": {"dests": {runtime: str(skills)}}}}
    atomic_json(profile_key(profile) / "config.json", cfg)
    set_runtime_capture_scope(profile, runtime, scope="project", project=tmp_path)
    event = {"session_id": "local", "cwd": str(tmp_path), "workspace_roots": [str(tmp_path)]}

    def hook(kind, **details):
        return capture.enqueue(profile, runtime, {**event, "hook_event_name": kind, **details})

    assert hook("UserPromptSubmit", prompt="Load the Skill")
    read = {"tool_use_id": "native-terminal", "tool_name": "RunCommand",
            "tool_input": {"command": "cat '.agents/skills/workflow/SKILL.md'"}}
    assert hook("PreToolUse", **read)
    assert hook("PostToolUse", **read, tool_response={"output": content.decode()})
    assert hook("Stop", last_assistant_message="Done")
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "received"})
    assert capture.drain(profile, api, now=time.time() + 10) == {"sent": 1}
    turn, = api.request.call_args.kwargs["body"]["turns"]
    used, = [ref for ref in turn["skill_refs"] if ref["used"]]
    assert (used["skill_id"], used["version"], used["event_id"]) == ("skill-01", 1, "native-terminal")
    assert turn["tool_results"][0]["content"] == "[omitted by local capture policy]"


def test_verified_skill_read_outside_selected_catalog_is_used_not_available(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / "former" / "skills"
    content = b"---\nname: workflow\n---\nInstructions\n"
    bundles.install("default", skills, [_bundle({"SKILL.md": content})])
    atomic_json(profile_key("default") / "config.json", {
        "user_id": "alice", "features": {"team_skills": {"dests": {"codex": str(tmp_path / "new")}}},
    })
    now = time.time() + 2
    turn = Turn("t", now, str(tmp_path), ["Read docs"], "Done", completed=now)
    turn.call("read", "Read", {"file_path": str(skills / "workflow" / "SKILL.md")})
    turn.result("read", content.decode())
    turn.call("empty", "Skill", {"name": "unobserved"})
    turn.result("empty", None)
    turn.activations.append(("event-native", "actually-invoked"))
    doc = transcripts.envelope("codex", "chat", "alice", [turn],
                               **capture.evidence_options("default", "codex", "text"))
    meta = session_list_meta(doc)
    assert meta["available_skill_versions"] == []
    assert meta["used_skills"] == ["workflow", "actually-invoked"]
    assert [(r["name"], r["version"]) for r in meta["used_skill_versions"]] == [
        ("workflow", "1"), ("actually-invoked", None),
    ]


def test_deepseek_native_zstd_capture_and_skill_report_use_same_source(tmp_path, monkeypatch):
    if not (zstd := shutil.which("zstd")):
        pytest.skip("zstd binary is not installed")
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    monkeypatch.setenv("DSH_HOME", str(tmp_path / "dsh"))
    project = tmp_path / "project"
    project.mkdir()
    cfg = {"url": "https://te.example", "tenant": "alpha", "user_id": "alice", "runtimes": ["deepseek-harness"],
           "features": {"capture": {"mode": "auto"}}}
    atomic_json(profile_key("default") / "config.json", cfg)
    set_runtime_capture_scope("default", "deepseek-harness", scope="project", project=project)
    t = int((time.time() + 1) * 1000)
    sid = "session-real-shape"
    plain = tmp_path / "native.jsonl"
    write_jsonl(plain, [
        {"type": "session", "version": 4, "id": sid, "cwd": str(project), "createdAt": t - 7200_000},
        {"seq": 10, "type": "turn/start", "time": t, "data": {"turn": 2}},
        {"seq": 11, "type": "user/message", "time": t, "data": {"content": "New prompt"}},
        {"seq": 12, "type": "request/context", "time": t, "data": {"model": "DeepSeek-Test"}},
        {"seq": 13, "type": "user/message", "time": t, "data": {
            "source": {"kind": "skill-invocation", "name": "runtime-skill"}, "content": "HIDDEN_CONTEXT",
        }},
        {"seq": 14, "type": "tool/call", "time": t, "data": {"callId": "c1", "name": "bash", "arguments": "{}"}},
        {"seq": 15, "type": "tool/result", "time": t, "data": {
            "message": {"toolCallId": "c1", "content": [{"type": "text", "text": "ok"}]},
            "meta": {"cwd": str(project)},
        }},
        {"seq": 16, "type": "assistant/message", "time": t,
         "data": {"message": {"content": [{"type": "text", "text": "Done"}]}}},
        {"seq": 17, "type": "turn/end", "time": t + 1, "data": {"reason": {"kind": "completed"}}},
    ])
    source = tmp_path / "dsh/sessions/project" / sid / "session.v4.jsonl.zstd"
    source.parent.mkdir(parents=True)
    with source.open("wb") as output:
        subprocess.run([zstd, "-qc", str(plain)], stdout=output, check=True)
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"session_id": sid, "turns": [
        {"prompt_text": "New prompt", "response_text": "Done"},
    ]}))
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    assert reporting.report_session(api, "default", cfg, runtime="deepseek-harness", project=project,
                                    source=report)["capture"] == "native"
    api.request.assert_not_called()
    assert capture.drain("default", api, quiet=0, now=time.time() + 10) == {"sent": 1}
    packet = api.request.call_args.kwargs["body"]
    turn = packet["turns"][0]
    assert turn["models"] == ["DeepSeek-Test"] and turn["used_skills"] == ["runtime-skill"]
    assert turn["tool_results"][0]["content"] == "ok"
    assert "HIDDEN_CONTEXT" not in json.dumps(packet)


def test_capture_shares_tree_verification_and_invalidates_nested_changes(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    skills = tmp_path / "skills"
    atomic_json(profile_key("default") / "config.json", {
        "url": "https://te.example", "tenant": "alpha", "user_id": "alice", "runtime": "codex",
        "features": {"team_skills": {"dests": {"codex": str(skills)}}},
    })
    files = {"SKILL.md": b"Instructions", "refs/file.txt": b"original"}
    bundles.install("default", skills, [_bundle(files)])
    turn = Turn("t1", time.time() + 1, str(tmp_path), ["task"], "done")
    read = {"path": str(skills / "workflow/SKILL.md")}
    monkeypatch.setattr(bundles, "local_hash", counted := Mock(wraps=bundles.local_hash))
    options = capture.evidence_options("default", "codex", "omit")
    for _ in range(40):
        assert options["catalog"](turn)[0]["version"] == 1
        assert options["known"](turn, "Read", read, "Instructions")[0]["version"] == 1
    assert counted.call_count == 1
    (skills / "workflow/refs/file.txt").write_bytes(b"modified")
    assert options["catalog"](turn) == []
    assert not any(r.get("version") for r in options["known"](turn, "Read", read, "Instructions"))
    assert counted.call_count == 2
    (skills / "workflow/refs/file.txt").write_bytes(b"original")
    assert options["catalog"](turn)
    (skills / "workflow/refs/added").write_text("new")
    assert options["catalog"](turn) == []


def test_managed_loop_read_uses_only_delimited_document_and_verified_ledger(tmp_path, monkeypatch):
    from teamevolver.client.skill_evidence import observer

    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / ".agents" / "skills"
    doc = "---\nname: workflow\ndescription: A workflow\n---\nBody\n"
    bundles.install("default", root, [_bundle({"SKILL.md": doc.encode()})])
    observe = observer("default", "codex", managed_only=True)
    turn = Turn("t", time.time() + 1, str(tmp_path))
    target = root / "workflow"
    cmd = f's="{target}"; for p in "$s/SKILL.md" "$s/guide.md"; do printf "--- %s ---" "$p"; cat "$p"; done'
    result = f"--- {target}/SKILL.md ---\n{doc}\n--- {target}/guide.md ---\nmore"
    args = {"cmd": cmd}
    ref, = observe(turn, "exec_command", args, result)
    assert ref == {"name": "workflow", "skill_id": "skill-01", "version": 1, "source": "tool-path"}
    unknown, = observe(turn, "exec_command", args, result.replace("Body", "cut short"))
    assert "version" not in unknown
    assert not observe(turn, "exec_command", args, "Process exited with code 1\n" + result)
    assert not observe(turn, "exec_command", {"cmd": f'echo "{target}/SKILL.md"'}, result)
    assert not observe(turn, "exec_command", args, result.replace("name: workflow", "name: other"))
