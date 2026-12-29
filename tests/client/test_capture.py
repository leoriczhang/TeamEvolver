import json
import time
from unittest.mock import Mock

import pytest

from team_skills.evolution.session_processing import independent_session_id
from teamevolver.client import capture, transcripts
from teamevolver.client.http import ApiError
from teamevolver.client.local import atomic_json, authorize_project, profile_key
from tests.support.client import write_jsonl


@pytest.fixture
def local_capture(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project = tmp_path / "work"
    project.mkdir()
    root = tmp_path / "transcripts"
    root.mkdir()
    profile = profile_key("test")
    atomic_json(profile / "config.json", {"url": "https://te.example", "tenant": "alpha", "user_id": "alice",
                                          "transcript_roots": {"codex": str(root)}})
    return profile, project, root


def event(source, project, kind="SessionEnd", ident="abc123"):
    return {"session_id": ident, "transcript_path": str(source), "hook_event_name": kind, "cwd": str(project)}


def log_rows(project, start, number):
    rows = [{"type": "session_meta", "payload": {"id": "abc123", "cwd": str(project)}}]
    for i in range(number):
        for k, data in [("task_started", {"turn_id": f"t{i}"}), ("user_message", {"message": f"Prompt {i}"}),
                        ("task_complete", {"turn_id": f"t{i}", "last_agent_message": "Done"})]:
            rows.append({"type": "event_msg", "timestamp": start + i, "payload": {"type": k, **data}})
    return rows


def test_only_new_allowed_project_sessions_and_exact_retry(local_capture):
    profile, project, root = local_capture
    source = root / "rollout.jsonl"
    assert not capture.enqueue("test", "codex", event(source, project))
    authorize_project("test", project, True)
    assert not capture.enqueue("test", "codex", event(source, project.parent))
    assert not capture.enqueue("test", "codex", event(project / "file.jsonl", project))
    start = time.time() + 1
    write_jsonl(source, log_rows(project, start, 1))
    assert capture.enqueue("test", "codex", event(source, project, "Stop"))
    api = Mock()
    assert capture.drain("test", api, now=start) == {"waiting": 1}
    assert capture.enqueue("test", "codex", event(source, project))
    api.request.side_effect = ApiError(0, None)
    counts = capture.drain("test", api, now=start + 30)
    assert counts["TE_UNREACHABLE"] == 1
    first = api.request.call_args.kwargs["body"]
    write_jsonl(source, log_rows(project, start, 2))
    api.request.side_effect = None
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    capture.drain("test", api, now=start + 31)
    assert api.request.call_args.kwargs["body"] == first
    capture.drain("test", api, now=start + 32)
    second = api.request.call_args.kwargs["body"]
    assert second["session_id"] != first["session_id"]
    assert second["turns"][0]["prompt_text"] == "Prompt 1"
    assert independent_session_id(first) == independent_session_id(second)
    assert not list((profile / "capture-inbox").glob("*.json"))


def test_revoke_capture_before_processing_and_no_history(local_capture):
    _, project, root = local_capture
    authorize_project("test", project, True)
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, time.time() - 3600, 1))
    capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    assert capture.drain("test", api, now=time.time() + 100) == {"empty": 1}
    capture.enqueue("test", "codex", event(source, project))
    authorize_project("test", project, False)
    assert capture.drain("test", api, now=time.time() + 100) == {"disabled": 1}
    api.request.assert_not_called()


def test_capture_opt_out_keeps_all_turns_under_one_session(local_capture):
    profile, project, root = local_capture
    cfg = capture.config("test")
    cfg["features"] = {"evolution": {"contribute": False}}
    atomic_json(profile / "config.json", cfg)
    authorize_project("test", project, True)
    start = time.time() + 2
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, start, 2))
    assert capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    assert capture.drain("test", api, now=start + 15)["sent"] == 1
    payload = api.request.call_args.kwargs["body"]
    assert [turn["prompt_text"] for turn in payload["turns"]] == ["Prompt 0", "Prompt 1"]
    assert all(turn["evolution_eligible"] is False for turn in payload["turns"])
    assert str(project) not in json.dumps(payload)


def test_pending_capture_does_not_retry_with_outdated_evolution_consent(local_capture):
    profile, project, root = local_capture
    authorize_project("test", project, True)
    start = time.time() + 2
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, start, 1))
    assert capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("test", api, now=start + 15)["TE_UNREACHABLE"] == 1
    outbound, = list((profile / "capture-pending").glob("*.json"))
    original = outbound.read_bytes()
    cfg = capture.config("test")
    cfg["features"] = {"evolution": {"contribute": False}}
    atomic_json(profile / "config.json", cfg)
    api.reset_mock()
    assert capture.drain("test", api, now=start + 20) == {"consent_changed": 1}
    assert outbound.read_bytes() == original
    assert list((profile / "capture-inbox").glob("*.json"))
    api.request.assert_not_called()


def test_large_batch_is_split_by_turn_and_exact_retry_survives_enrichment_change(local_capture, monkeypatch):
    profile, project, root = local_capture
    authorize_project("test", project, True)
    start = time.time() + 2
    rows = log_rows(project, start, 4)
    for row in rows:
        if row["payload"].get("type") == "user_message":
            row["payload"]["message"] += "x" * 900
    source = write_jsonl(root / "rollout.jsonl", rows)
    monkeypatch.setattr(transcripts, "MAX_PAYLOAD", 2200)
    assert capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("test", api, now=start + 10)["TE_UNREACHABLE"] == 1
    initial = api.request.call_args.kwargs["body"]
    assert len(initial["turns"]) == 1
    api.request.side_effect = None
    api.request.return_value = 202, {}, {"ingestion_id": "accepted"}
    remaining = [capture.drain("test", api, now=start + 20) for _ in range(4)]
    accepted = [call.kwargs["body"] for call in api.request.call_args_list[1:]]
    assert accepted[0] == initial and len(accepted) == 4
    assert len({body["turns"][0]["client_turn_id"] for body in accepted}) == 4
    assert remaining[-1] == {"sent": 1} and not list((profile / "capture-inbox").glob("*.json"))


def test_large_single_turn_keeps_all_tool_result_ids_instead_of_dropping_the_turn(local_capture, monkeypatch):
    _, project, root = local_capture
    authorize_project("test", project, True)
    at = time.time() + 2
    rows = log_rows(project, at, 1)
    for i in range(10):
        rows[-1:-1] = [{"type": "response_item", "timestamp": at, "payload": {
            "type": "function_call", "call_id": f"c-{i}", "name": "Read", "arguments": {"path": "example"},
        }}, {"type": "response_item", "timestamp": at, "payload": {
            "type": "function_call_output", "call_id": f"c-{i}", "output": "body\n" * 500,
        }}]
    source = write_jsonl(root / "long.jsonl", rows)
    assert capture.enqueue("test", "codex", event(source, project))
    monkeypatch.setattr(transcripts, "MAX_PAYLOAD", 6000)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    assert capture.drain("test", api, quiet=0, now=at + 10) == {"sent": 1}
    turn, = api.request.call_args.kwargs["body"]["turns"]
    assert len(turn["tool_calls"]) == len(turn["tool_results"]) == 10
    assert {c["id"] for c in turn["tool_calls"]} == {r["tool_call_id"] for r in turn["tool_results"]}
    assert turn["capture"]["gaps"] == ["tool-content-truncated"]


def test_pinned_packet_survives_native_log_rotation_during_outage(local_capture):
    _, project, root = local_capture
    authorize_project("test", project, True)
    start = time.time() + 2
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, start, 1))
    assert capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("test", api, now=start + 10)["TE_UNREACHABLE"] == 1
    exact = api.request.call_args.kwargs["body"]
    source.rename(root / "rotated.jsonl")
    api.request.side_effect = None
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    assert capture.drain("test", api, now=start + 20) == {"sent": 1}
    assert api.request.call_args.kwargs["body"] == exact


def test_hooks_install_preserves_other_hooks_and_removes_only_owned(local_capture, tmp_path, monkeypatch):
    _, _, _ = local_capture
    settings = tmp_path / "settings.json"
    original = {"permissions": {"allow": []}, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}}
    atomic_json(settings, original)
    monkeypatch.setattr(capture.sys, "argv", [str(tmp_path / "te.pyz")])
    capture.install_hooks("claude-code", "test", scope=settings)
    capture.install_hooks("claude-code", "test", scope=settings)
    updated = json.loads(settings.read_text())
    assert len(updated["hooks"]["Stop"]) == 2
    assert len(updated["hooks"]["SessionEnd"]) == 1
    capture.install_hooks("claude-code", "test", scope=settings, remove=True)
    assert json.loads(settings.read_text()) == original


def test_codex_reconnect_replaces_only_duplicate_generated_stop_hooks(local_capture, tmp_path, monkeypatch):
    monkeypatch.setattr(capture.sys, "argv", [str(tmp_path / "te.pyz")])
    monkeypatch.setattr(capture.sys, "executable", "/old/bin/python3")
    settings = tmp_path / "hooks.json"
    other = {"matcher": "manual", "hooks": [{"type": "command", "command": "other"}]}
    capture.install_hooks("codex", "test", scope=settings)
    capture.install_hooks("codex", "different", scope=settings)
    doc = json.loads(settings.read_text())
    old, different = doc["hooks"]["Stop"]
    doc["hooks"]["Stop"].extend([old, other])
    atomic_json(settings, doc)

    monkeypatch.setattr(capture.sys, "executable", "/new/bin/python3.12")
    capture.install_hooks("codex", "test", scope=settings)
    capture.install_hooks("codex", "test", scope=settings)
    _, expected = capture.hook_config("codex", profile="test", scope=settings)
    assert json.loads(settings.read_text())["hooks"]["Stop"] == [
        {"hooks": [{"type": "command", "command": expected}]}, different, other,
    ]
    capture.install_hooks("codex", "test", scope=settings, remove=True)
    assert json.loads(settings.read_text())["hooks"]["Stop"] == [different, other]


@pytest.mark.parametrize("scope", ["project", "global"])
def test_harness_watch_uses_only_authorized_turns_even_when_resuming_old_session(local_capture, scope):
    profile, project, root = local_capture
    from teamevolver.client.local import config, set_runtime_capture_scope

    set_runtime_capture_scope("test", "deepseek-harness", scope=scope, project=project)

    cfg = config("test")
    cfg["transcript_roots"]["deepseek-harness"] = str(root)
    cfg["harness_watch_since"] = time.time()
    atomic_json(profile / "config.json", cfg)
    start = int((time.time() + 1) * 1000)
    old = start - 3600_000
    rows = [{"type": "session", "version": 4, "id": "resumed", "cwd": str(project), "createdAt": old}]
    for seq, at, prompt in [(0, old, "Do not backfill"), (4, start, "Task")]:
        rows.extend([
            {"seq": seq, "type": "turn/start", "time": at, "data": {"turn": 1}},
            {"seq": seq + 1, "type": "user/message", "time": at, "data": {"content": prompt}},
            {"seq": seq + 2, "type": "assistant/message", "time": at,
             "data": {"message": {"content": [{"type": "text", "text": "Done"}]}}},
            {"seq": seq + 3, "type": "turn/end", "time": at + 1, "data": {"reason": {"kind": "completed"}}},
        ])
    write_jsonl(root / "project" / "resumed" / "session.v4.jsonl", rows)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("test", api, quiet=0, now=time.time() + 10)["TE_UNREACHABLE"] == 1
    first = api.request.call_args.kwargs["body"]
    assert [turn["prompt_text"] for turn in first["turns"]] == ["Task"]
    api.request.side_effect = None
    assert capture.drain("test", api, quiet=0, now=time.time() + 4 * 86400) == {"sent": 1}
    assert api.request.call_args.kwargs["body"] == first
    assert api.request.call_args.kwargs["body"]["runtime"] == {"type": "deepseek-harness"}
    assert capture.drain("test", api, quiet=0, now=time.time() + 4 * 86400 + 20) == {}
    assert api.request.call_count == 2


def test_a_resumed_session_stop_is_not_lost_to_older_end_marker(local_capture):
    _, project, root = local_capture
    authorize_project("test", project, True)
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, time.time() + 1, 1))
    capture.enqueue("test", "codex", event(source, project))
    capture.enqueue("test", "codex", event(source, project, "Stop"))
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "accepted"})
    assert capture.drain("test", api, quiet=0, now=time.time() + 30) == {"superseded": 1, "sent": 1}
    assert api.request.call_count == 1



def test_runtime_specific_opt_in_does_not_enable_other_collectors(local_capture, tmp_path):
    _, project, root = local_capture
    older = tmp_path / "also-allowed"
    older.mkdir()
    authorize_project("test", older, True)
    authorize_project("test", project, True, runtime="codex")
    source = write_jsonl(root / "rollout.jsonl", log_rows(project, time.time() - 3600, 1))
    assert capture.enqueue("test", "codex", event(source, project))
    api = Mock()
    assert capture.drain("test", api, now=time.time() + 100) == {"empty": 1}
    api.request.assert_not_called()
    cfg = capture.config("test")
    cfg["transcript_roots"]["claude-code"] = str(root)
    atomic_json(profile_key("test") / "config.json", cfg)
    assert not capture.enqueue("test", "claude-code", event(source, project))
    assert capture.enqueue("test", "claude-code", event(source, older))
    assert capture.project_rule("test", str(older), runtime="claude-code") is not None
    assert capture.project_rule("test", str(older), runtime="deepseek-harness") is not None
