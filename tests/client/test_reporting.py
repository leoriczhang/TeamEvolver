import json
import time
from unittest.mock import Mock

import pytest

from teamevolver.client import reporting
from teamevolver.client.local import (
    ClientError,
    atomic_json,
    profile_key,
    set_runtime_capture_scope,
)
from tests.support.client import write_jsonl


@pytest.fixture
def report_env(monkeypatch, tmp_path):
    monkeypatch.setenv("TRAE_CHAT_SESSION_ID", "integration-chat")
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    project = tmp_path / "repo"
    project.mkdir()
    cfg = {
        "url": "http://te.example:52127",
        "tenant": "pilot",
        "user_id": "alice",
        "runtime": "trae",
        "runtimes": ["trae"],
        "features": {"capture": {"mode": "auto", "scope": "project"}},
    }
    atomic_json(profile_key("default") / "config.json", cfg)
    set_runtime_capture_scope("default", "trae", scope="project", project=project)
    return cfg, project


def write_report(path, turns, **extra):
    path.write_text(json.dumps({"turns": turns, **extra}), encoding="utf-8")
    return path


@pytest.mark.parametrize("journal", ["mixed", "complete", "header-only", "unfinished", "damaged", "rotated"])
def test_deepseek_skill_only_delegates_verified_completed_rows(report_env, tmp_path, journal):
    from teamevolver.client import capture

    cfg, project = report_env
    runtime, ident = "deepseek-harness", "ds-session"
    root = tmp_path / "dsh/sessions"
    cfg.update(runtimes=[runtime], transcript_roots={runtime: str(root)})
    base = profile_key("default")
    atomic_json(base / "config.json", cfg)
    set_runtime_capture_scope("default", runtime, scope="project", project=project)
    at = time.time() + 1
    header = {"type": "session", "id": ident, "cwd": str(project)}
    events = [header, {"type": "turn/start", "seq": 10, "time": at},
              {"type": "user/message", "seq": 11, "time": at, "data": {"content": "Native question"}},
              {"type": "assistant/message", "seq": 12, "time": at, "data": {"content": "Native answer"}}]
    if journal not in {"header-only", "unfinished"}:
        events.append({"type": "turn/end", "seq": 13, "time": at, "data": {"reason": "completed"}})
    artifact = write_jsonl(root / "workspace" / ident / "session.v4.jsonl",
                           events if journal != "header-only" else [header])
    if journal == "damaged":
        with artifact.open("a") as stream:
            stream.write("invalid JSONL\n")
    if journal == "rotated":
        write_jsonl(artifact.with_name("session.v5.jsonl"), [header])
    rows = [{"turn_id": "10", "prompt_text": "Native question", "response_text": "Native answer"}]
    if journal == "mixed":
        rows.append({"turn_id": "20", "prompt_text": "Other question", "response_text": "Other answer"})
    report = write_report(tmp_path / "report.json", rows, session_id=ident)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    result = reporting.report_session(api, "default", cfg, runtime=runtime, project=project, source=report, now=at + 1)
    if journal == "complete":
        assert result["queued"] and result["capture"] == "native"
        api.request.assert_not_called()
    else:
        assert result["reported"]
        sent = api.request.call_args.kwargs["body"]["turns"]
        assert [turn["prompt_text"] for turn in sent] == [rows[-1]["prompt_text"]]
        assert sent[0]["capture"]["source"] == "skill-report"
    queued = list((base / "capture-inbox").glob("*.json"))
    if journal in {"complete", "mixed"}:
        assert len(queued) == 1
        calls = api.request.call_count
        assert capture.drain("default", api, quiet=0, now=at + 10) == {"sent": 1}
        assert api.request.call_count == calls + 1
        assert api.request.call_args.kwargs["body"]["turns"][0]["prompt_text"] == "Native question"
        assert capture.drain("default", api, quiet=0, now=at + 11) == {}
    else:
        assert not queued


def test_trae_batches_use_native_identity_and_never_guess(report_env, monkeypatch):
    cfg, project = report_env
    def source(prompt, **extra):
        doc = reporting.build_report(
            {"turns": [{"prompt_text": prompt, "response_text": "ok"}], **extra},
            runtime="trae", project=project, user=cfg["user_id"], since=0,
            known=lambda *args: None, tool_content="omit")
        return doc["runtime_context"]["client_source_id"], doc["session_id"]
    first, second = source("first"), source("follow-up")
    assert first[0] == second[0] and first[1] != second[1]
    monkeypatch.setenv("TRAE_CHAT_SESSION_ID", "other-chat")
    assert source("first")[0] != first[0]
    with pytest.raises(ClientError, match="does not match"):
        source("first", session_id="integration-chat")
    monkeypatch.delenv("TRAE_CHAT_SESSION_ID")
    assert source("third", session_id="integration-chat")[0] == first[0]
    with pytest.raises(ClientError, match="original chat"):
        source("follow-up")


@pytest.mark.parametrize("revoke", [True, False])
def test_worker_retries_exact_skill_report_only_while_authorized(report_env, tmp_path, revoke):
    from teamevolver.client.http import ApiError

    cfg, project = report_env
    source = write_report(tmp_path / "r.json", [{"prompt_text": "Test", "response_text": "Done"}])
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    result = reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)
    assert result["queued"] and not result["reported"]
    first = api.request.call_args.kwargs["body"]
    source.unlink()
    api.reset_mock()
    api.request.side_effect = None
    api.request.return_value = (202, {}, {"ingestion_id": "delivered"})
    if revoke:
        set_runtime_capture_scope("default", "trae", scope="off")
    assert reporting.retry_reports("default", api) == {("report_revoked" if revoke else "report_sent"): 1}
    if revoke:
        api.request.assert_not_called()
    else:
        assert api.request.call_args.kwargs["body"] == first
    assert reporting.retry_reports("default", api) == {}


def test_queued_report_does_not_follow_a_changed_project_owner(report_env, tmp_path):
    from teamevolver.client.http import ApiError

    cfg, project = report_env
    set_runtime_capture_scope("default", "trae", scope="global")
    source = write_report(tmp_path / "r.json", [{"prompt_text": "Test", "response_text": "Done"}])
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)["queued"]
    atomic_json(profile_key("other") / "config.json", {**cfg, "url": "https://other.example", "tenant": "team-b"})
    set_runtime_capture_scope("other", "trae", scope="project", project=project)
    api.reset_mock()
    assert reporting.retry_reports("default", api) == {"report_revoked": 1}
    api.request.assert_not_called()


def test_evolution_opt_out_holds_an_uncertain_upload_without_changing_its_bytes(report_env, tmp_path):
    from teamevolver.client.http import ApiError

    cfg, project = report_env
    source = write_report(tmp_path / "report.json", [{"turn_id": "t1", "prompt_text": "Test", "response_text": "Done"}])
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)["queued"]
    pending, = list((profile_key("default") / "report-outbox").glob("*.json"))
    original = pending.read_bytes()
    cfg["features"]["evolution"] = {"contribute": False}
    atomic_json(profile_key("default") / "config.json", cfg)
    api.reset_mock()
    assert reporting.retry_reports("default", api) == {"report_consent_changed": 1}
    result = reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)
    assert result["queued"] and result["error"] == "EVOLUTION_SCOPE_CHANGED"
    assert pending.read_bytes() == original
    api.request.assert_not_called()


def test_native_turn_report_does_not_duplicate_a_queued_or_accepted_turn(report_env, tmp_path):
    from teamevolver.client.http import ApiError

    cfg, project = report_env
    rows = [{"turn_id": "turn-native", "prompt_text": "Verify", "response_text": "Done"}]
    source = write_report(tmp_path / "r.json", rows)
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)["queued"]
    later = write_report(tmp_path / "repeat.json", [{**rows[0], "response_text": "Done, confirmed"}])
    assert reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=later)["queued"]
    assert api.request.call_count == 1
    api.request.side_effect = None
    api.request.return_value = 202, {}, {"ingestion_id": "delivered"}
    assert reporting.retry_reports("default", api) == {"report_sent": 1}
    result = reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=later)
    assert result["already_received"] and result["receipt"]["ingestion_id"] == "delivered"
    assert api.request.call_count == 2


def test_skill_report_submits_only_authorized_new_turns(report_env, tmp_path):
    cfg, project = report_env
    now = time.time() + 10
    source = write_report(tmp_path / "report.json", [{
        "prompt_text": "Fix the test. TEST_API_KEY=abcd5678",
        "response_text": "Fixed and tests pass.",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "tool_calls": [{"id": "c1", "function": {"name": "exec_command", "arguments": "{\"cmd\":\"pytest\"}"}}],
        "tool_results": [{"tool_call_id": "c1", "content": "secret tool output", "has_error": False}],
    }])
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "ing-1"})
    result = reporting.report_session(
        api, "default", cfg, runtime="trae", project=project, source=source, now=now)
    assert result["reported"] is True and result["receipt"] == {"ingestion_id": "ing-1"}
    body = api.request.call_args.kwargs["body"]
    assert api.request.call_args.args == ("POST", "/ingest_session")
    assert body["runtime"] == {"type": "trae"}
    assert body["runtime_context"]["user_id"] == "alice"
    assert body["session_id"].startswith("te-client-") and result["session_id"] == body["session_id"]
    assert body["turns"][0]["prompt_text"].endswith("[redacted]")
    assert "abcd5678" not in json.dumps(body)
    assert "pytest" in body["turns"][0]["tool_calls"][0]["function"]["arguments"]
    assert body["turns"][0]["tool_results"][0]["content"] == "secret tool output"


def test_skill_report_marks_turns_outside_the_selected_evolution_project(report_env, tmp_path):
    cfg, project = report_env
    cfg["features"]["evolution"] = {"contribute": True, "scope": "project"}
    cfg["setup_project"] = str(tmp_path / "another-project")
    atomic_json(profile_key("default") / "config.json", cfg)
    source = write_report(tmp_path / "report.json", [{"prompt_text": "Ready", "response_text": "Done"}])
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "ing-1"})
    assert reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=source)["reported"]
    row, = api.request.call_args.kwargs["body"]["turns"]
    assert row["evolution_eligible"] is False


def test_skill_report_omits_tool_content_only_when_requested(report_env, tmp_path):
    cfg, project = report_env
    cfg["tool_content"] = "omit"
    atomic_json(profile_key("default") / "config.json", cfg)
    now = time.time() + 10
    source = write_report(tmp_path / "report.json", [{
        "prompt_text": "Fix the test.",
        "response_text": "Fixed and tests pass.",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "tool_calls": [{"id": "c1", "function": {"name": "exec_command", "arguments": "{\"cmd\":\"pytest\"}"}}],
        "tool_results": [{"tool_call_id": "c1", "content": "secret tool output", "has_error": False}],
    }])
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "ing-omit"})
    result = reporting.report_session(
        api, "default", cfg, runtime="trae", project=project, source=source, now=now)
    body = api.request.call_args.kwargs["body"]
    assert result["reported"] is True
    assert body["turns"][0]["tool_results"][0]["content"].startswith("[omitted")
    assert "secret tool output" not in json.dumps(body)
    assert "pytest" not in json.dumps(body)


def test_skill_report_filters_history_and_rejects_invalid_scope_or_runtime(report_env, tmp_path):
    cfg, project = report_env
    now = time.time() + 10
    old = write_report(tmp_path / "old.json", [{
        "prompt_text": "old prompt", "response_text": "old answer",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 7200)),
    }])
    api = Mock()
    with pytest.raises(ClientError, match="after reporting was authorized"):
        reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=old, now=now)
    api.request.assert_not_called()

    new = write_report(tmp_path / "new.json", [{
        "prompt_text": "new prompt", "response_text": "new answer",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }])
    api.request.return_value = (202, {}, {"ingestion_id": "ing-2"})
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(ClientError, match="not authorized"):
        reporting.report_session(api, "default", cfg, runtime="trae", project=other, source=new, now=now)
    with pytest.raises(ClientError, match="not configured"):
        reporting.report_session(api, "default", cfg, runtime="codex", project=project, source=new, now=now)
    cfg["features"]["capture"]["mode"] = "manual"
    with pytest.raises(ClientError, match="requires automatic"):
        reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=new, now=now)
    cfg["features"]["capture"]["mode"] = "auto"
    cfg["tool_content"] = "text"
    atomic_json(profile_key("default") / "config.json", cfg)
    result = reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=new, now=now)
    assert result["turns"] == 1
    assert "new prompt" in json.dumps(api.request.call_args.kwargs["body"])


def test_report_rejects_bad_session_id_and_requires_real_turns(report_env, tmp_path):
    cfg, project = report_env
    now = time.time() + 10
    api = Mock()
    bad = write_report(tmp_path / "bad.json", [{
        "prompt_text": "task", "response_text": "done",
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }], session_id="../bad id")
    with pytest.raises(ClientError, match="session_id"):
        reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=bad, now=now)
    summary = write_report(tmp_path / "summary.json", [{"prompt_text": "task"}])
    with pytest.raises(ClientError, match="prompt_text and response_text"):
        reporting.report_session(api, "default", cfg, runtime="trae", project=project, source=summary, now=now)
