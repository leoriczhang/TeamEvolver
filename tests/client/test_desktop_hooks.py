import json
import threading
import time
from http.server import ThreadingHTTPServer
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, build_opener

import pytest

from session_ingestion.projections import session_list_meta
from session_ingestion.push.protocol import client_session_envelope, normalize_session_envelope
from teamevolver.client import capture, desktop_hooks, qwenwork_hooks, reporting
from teamevolver.client.local import atomic_json, config, profile_key, set_runtime_capture_scope
from tests.support.client import write_jsonl


@pytest.fixture
def connection(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "state"))
    project = tmp_path / "project"
    project.mkdir()
    cfg = {"url": "http://127.0.0.1:52110", "tenant": "test", "user_id": "alice", "runtimes": ["trae", "qwenwork"],
           "features": {"capture": {"mode": "auto"}}}
    atomic_json(profile_key("default") / "config.json", cfg)
    for rt in cfg["runtimes"]:
        set_runtime_capture_scope("default", rt, scope="project", project=project)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    return project, api


def event(project, kind, ident="chat", turn=None, **extra):
    return {"hook_event_name": kind, "session_id": ident, "cwd": str(project),
            **({"turn_id": turn} if turn else {}), **extra}


def test_trae_native_callback_keeps_tool_success_failure_models_and_peer_hooks(tmp_path, connection):
    project, api = connection
    settings = tmp_path / "hooks.json"
    other = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "existing"}]}]}}
    atomic_json(settings, other)
    capture.install_hooks("trae", "default", scope=settings)
    assert desktop_hooks.hook_present(settings, capture.hook_config("trae", profile="default", scope=settings)[1])
    capture.install_hooks("trae", "default", scope=settings, remove=True)
    assert json.loads(settings.read_text()) == other

    def hook(kind, **extra):
        return capture.enqueue("default", "trae", event(project, kind, turn="t1", **extra))

    assert not hook("Stop", last_assistant_message="No prompt")
    assert hook("SessionStart", model="trae-model")
    assert hook("UserPromptSubmit", prompt="Read fixture")
    assert hook("PreToolUse", tool_use_id="use", tool_name="Skill", tool_input={"name": "demo"})
    assert hook("PostToolUse", tool_use_id="use", tool_name="Skill", tool_response={"content": "skill instructions"})
    assert hook("PreToolUse", tool_use_id="failed", tool_name="Read", tool_input={"path": "missing"})
    assert hook("PostToolUseFailure", tool_use_id="failed", tool_name="Read", error="file not found")
    assert hook("Stop", last_assistant_message="Read complete")
    captured = capture.drain("default", api, now=time.time() + 10)
    assert captured == {"sent": 1}
    body = client_session_envelope(normalize_session_envelope(api.request.call_args.kwargs["body"]))
    turn = body["turns"][0]
    assert turn["models"] == ["trae-model"] and turn["used_skills"] == ["demo"]
    assert turn["capture"] == {"source": "trae-hooks", "status": "native", "unpaired_tool_calls": 0}
    assert {(r["tool_call_id"], r["has_error"]) for r in turn["tool_results"]} == {("use", False), ("failed", True)}
    assert session_list_meta(body)["capture"]["partial_turns"] == 0


def test_transport_preserves_qwenwork_turn_header_and_ignores_external_identity(connection):
    project, api = connection
    qwenwork_hooks.configuration("default", 17644)
    base = profile_key("default")
    setup = json.loads((base / "qwenwork-hook.json").read_text())
    saved = (base / "qwenwork-enterprise-hooks.json")
    assert saved.stat().st_mode & 0o777 == 0o600
    with ThreadingHTTPServer(("127.0.0.1", 0), qwenwork_hooks._handler("default", setup)) as server:
        service = threading.Thread(target=server.serve_forever)
        service.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/qwenwork/hooks"

            def post(kind, turn, *, key=setup["secret"], **extra):
                payload = json.dumps(event(project, kind, **extra)).encode()
                request = Request(endpoint, data=payload, headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + key, "Turn-Id": turn,
                                   "Third-Party-User-Id": "not-alice"})
                with build_opener().open(request, timeout=3) as resp:
                    assert resp.read() == b"{}"

            with pytest.raises(HTTPError) as unauthorized:
                post("UserPromptSubmit", "bad", key="incorrect", prompt="Unauthorized")
            assert unauthorized.value.code == 401
            post("UserPromptSubmit", "a", prompt="First")
            post("UserPromptSubmit", "b", prompt="Second")
            post("PreToolUse", "a", tool_name="Read", tool_use_id="c1", tool_input={"path": "test.txt"})
            post("Stop", "b", last_assistant_message="Second answer")
            post("PostToolUse", "a", tool_name="Read", tool_use_id="c1", tool_response={"text": "content"})
            post("Stop", "a", last_assistant_message="First answer")
        finally:
            server.shutdown()
            service.join()
    assert capture.drain("default", api, now=time.time() + 10) == {"sent": 2}
    bodies = [call.kwargs["body"] for call in api.request.call_args_list]
    assert {b["runtime_context"]["user_id"] for b in bodies} == {"alice"}
    observed = {b["turns"][0]["prompt_text"]: b["turns"][0] for b in bodies}
    assert observed["First"]["tool_results"][0]["tool_call_id"] == "c1"
    assert observed["Second"]["tool_results"] == []


def test_desktop_hook_stops_do_not_guess_missing_tools_or_duplicate_skill_reports(connection, tmp_path):
    project, api = connection
    rt = "qwenwork"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Inspect test", turn="native"))
    raw = {"session_id": "chat", "turns": [
        {"turn_id": "native", "prompt_text": "Inspect test", "response_text": "Done"},
    ]}
    report = tmp_path / "report.json"
    report.write_text(json.dumps(raw))
    cfg = config("default")
    assert reporting.report_session(api, "default", cfg, runtime=rt, project=project, source=report)["delegated"]
    api.request.assert_not_called()
    assert capture.enqueue("default", rt, event(project, "PreToolUse", turn="native", tool_name="Read",
                                               tool_use_id="c1", tool_input={"path": "missing"}))
    assert capture.enqueue("default", rt, event(project, "Stop", turn="native", last_assistant_message="Done"))
    assert capture.drain("default", api, now=time.time() + 10) == {"waiting": 1, "report_waiting": 1}
    assert capture.drain("default", api, now=time.time() + 40) == {"sent": 1, "report_waiting": 1}
    body = client_session_envelope(normalize_session_envelope(api.request.call_args.kwargs["body"]))
    turn = body["turns"][0]
    assert turn["capture"] == {"source": "qwenwork-hooks", "status": "partial", "unpaired_tool_calls": 1}
    assert turn["tool_results"] == [] and len(turn["tool_calls"]) == 1
    assert session_list_meta(body)["capture"]["partial_turns"] == 1
    assert capture.drain("default", api, now=time.time() + 41) == {"report_delegated": 1}
    api.request.assert_called_once()


def test_desktop_result_callback_without_body_is_not_a_successful_skill_receipt(connection):
    from argparse import Namespace

    from teamevolver.client import __main__ as cli

    project, api = connection
    rt = "qwenwork"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Use a Skill", turn="native"))
    assert capture.enqueue("default", rt, event(project, "PostToolUse", turn="native", tool_name="Skill",
                                               tool_use_id="c1", tool_input={"name": "example"}))
    assert capture.enqueue("default", rt, event(project, "Stop", turn="native", last_assistant_message="Done"))
    assert capture.drain("default", api, now=time.time() + 40) == {"sent": 1}
    turn, = api.request.call_args.kwargs["body"]["turns"]
    assert "used_skills" not in turn and turn["tool_results"] == []
    assert turn["capture"]["status"] == "partial" and turn["capture"]["unpaired_tool_calls"] == 1
    receipt, = cli.project_capture(Namespace(action="recent", profile="default"))["receipts"]
    assert receipt["partial_turns"] == receipt["unpaired_tool_calls"] == 1


def test_trae_runcommand_completed_status_preserves_nonzero_exit_as_error(connection):
    project, api = connection
    rt = "trae"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Run a failing command"))
    args = {"tool_use_id": "command", "tool_name": "RunCommand", "tool_input": {"command": "false"}}
    assert capture.enqueue("default", rt, event(project, "PreToolUse", **args))
    assert capture.enqueue("default", rt, event(project, "PostToolUse", **args,
                                               tool_response={"status": "completed", "exit_code": 1, "stdout": ""}))
    assert capture.enqueue("default", rt, event(project, "Stop", last_assistant_message="Exited with 1"))
    assert capture.drain("default", api, now=time.time() + 10) == {"sent": 1}
    turn, = api.request.call_args.kwargs["body"]["turns"]
    result, = turn["tool_results"]
    assert result["tool_call_id"] == "command" and result["has_error"] is True
    assert turn["capture"]["status"] == "native"


@pytest.mark.parametrize("fault", ["none", "offline", "projection-race", "ambiguous-id", "out-of-scope"])
def test_trae_late_tool_receipt_is_bound_to_the_original_generation(connection, tmp_path, monkeypatch, fault):
    project, api = connection
    rt = "trae"

    def hook(kind, **params):
        return capture.enqueue("default", rt, event(project, kind, agent_id="solo_agent", **params))

    assert hook("UserPromptSubmit", prompt="First turn")
    assert hook("PreToolUse", tool_name="Read", tool_use_id="original", tool_input={"file_path": "missing.txt"})
    assert hook("Stop", last_assistant_message="Attempt completed")
    assert hook("UserPromptSubmit", prompt="Second turn")
    if fault == "ambiguous-id":
        assert hook("PreToolUse", tool_name="Read", tool_use_id="original", tool_input={"file_path": "other.txt"})
    assert hook("Stop", last_assistant_message="Second answer")

    def late_result():
        return hook("PostToolUse", tool_name="Read", tool_use_id="original", tool_success=False,
                    tool_response={"status": "failed", "message": "File not found"})

    if fault == "offline":
        assert capture.drain("default", None, now=time.time() + 40) == {"queued": 2}
    if fault == "out-of-scope":
        # Another tenant takes ownership of the workspace before the callback.
        other = tmp_path / "other-workspace"
        other.mkdir()
        assert not capture.enqueue("default", rt, event(other, "PostToolUse", tool_name="Read",
                                                        tool_use_id="original", tool_response="Unrelated file"))
        set_runtime_capture_scope("default", rt, scope="off")
        assert not late_result()
        assert capture.drain("default", api, now=time.time() + 40) == {"disabled": 2}
        api.request.assert_not_called()
        return
    if fault == "projection-race":
        from teamevolver.client import receipts

        real = receipts.pin_hook_packet

        def arrive_during_projection(base, source, stamp, pending_path, packet):
            if packet["payload"]["turns"][0]["prompt_text"] == "First turn":
                assert late_result()
            return real(base, source, stamp, pending_path, packet)

        with monkeypatch.context() as patch:
            patch.setattr(receipts, "pin_hook_packet", arrive_during_projection)
            assert capture.drain("default", api, now=time.time() + 40) == {"waiting": 1, "sent": 1}
    elif fault == "ambiguous-id":
        assert not late_result()
    else:
        assert late_result()

    assert capture.drain("default", api, now=time.time() + 45) == {"sent": 1 if fault == "projection-race" else 2}
    assert capture.drain("default", api, now=time.time() + 46) == {}
    rows = {t["prompt_text"]: t for p in api.request.call_args_list for t in p.kwargs["body"]["turns"]}
    assert len(rows) == api.request.call_count == 2
    assert rows["Second turn"]["tool_results"] == []
    first = rows["First turn"]
    if fault == "ambiguous-id":
        assert first["capture"]["status"] == "partial" and first["tool_results"] == []
    else:
        result, = first["tool_results"]
        assert result["tool_call_id"] == "original" and result["has_error"] is True
        assert first["capture"]["status"] == "native"


def test_trae_late_result_does_not_rewrite_an_uncertain_upload(connection):
    from teamevolver.client.http import ApiError

    project, api = connection

    def hook(kind, **params):
        return capture.enqueue("default", "trae", event(project, kind, **params))

    assert hook("UserPromptSubmit", prompt="First question")
    assert hook("PreToolUse", tool_name="Read", tool_use_id="pending")
    assert hook("Stop", last_assistant_message="First answer")
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("default", api, now=time.time() + 40) == {"TE_UNREACHABLE": 1, "queued": 1}
    attempted = api.request.call_args.kwargs["body"]
    assert attempted["turns"][0]["capture"]["unpaired_tool_calls"] == 1
    assert hook("UserPromptSubmit", prompt="Follow-up")
    assert hook("PostToolUse", tool_name="Read", tool_use_id="pending", tool_response={"text": "Observed late"})
    assert hook("Stop", last_assistant_message="Second answer")
    api.request.side_effect = None
    now = time.time() + 50
    capture.drain("default", api, now=now)
    capture.drain("default", api, now=now + 1)
    submitted = [call.kwargs["body"] for call in api.request.call_args_list]
    assert [body for body in submitted if body["turns"][0]["prompt_text"] == "First question"] == [attempted] * 2
    followup, = [body for body in submitted if body["turns"][0]["prompt_text"] == "Follow-up"]
    assert followup["turns"][0]["tool_results"] == []
    assert capture.drain("default", api, now=now + 2) == {}


def test_mixed_multiturn_fallback_does_not_resend_hook_covered_turn(connection, tmp_path):
    project, api = connection
    rt = "qwenwork"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Use a Skill", turn="native"))
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"session_id": "chat", "turns": [
        {"turn_id": "earlier", "prompt_text": "Earlier work", "response_text": "Earlier answer"},
        {"turn_id": "native", "prompt_text": "Use a Skill", "response_text": "Done"},
    ]}))
    outcome = reporting.report_session(api, "default", config("default"), runtime=rt, project=project, source=report)
    assert outcome["queued"] and outcome["delegated"]
    api.request.assert_not_called()
    assert capture.enqueue("default", rt, event(project, "Stop", turn="native", last_assistant_message="Done"))
    assert capture.drain("default", api, now=time.time() + 5) == {"sent": 1, "report_waiting": 1}
    assert capture.drain("default", api, now=time.time() + 40) == {"report_sent": 1}
    assert api.request.call_args.kwargs["body"]["turns"][0]["prompt_text"] == "Earlier work"


def test_missing_desktop_stop_uses_durable_skill_fallback_and_late_stop_does_not_duplicate(connection, tmp_path):
    project, api = connection
    rt = "trae"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="A real question", turn="native"))
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"session_id": "chat", "turns": [
        {"turn_id": "native", "prompt_text": "A real question", "response_text": "The observed reply"},
    ]}))
    result = reporting.report_session(api, "default", config("default"), runtime=rt, project=project, source=report)
    assert result["queued"] and result["delegated"]
    report.unlink()
    api.request.assert_not_called()
    assert capture.drain("default", api, now=time.time() + 5) == {"report_waiting": 1}
    assert capture.drain("default", api, now=time.time() + 40) == {"report_sent": 1}
    turn, = api.request.call_args.kwargs["body"]["turns"]
    assert turn["response_text"] == "The observed reply" and turn["capture"]["status"] == "partial"
    assert capture.enqueue("default", rt, event(project, "Stop", turn="native", last_assistant_message="Late reply"))
    assert capture.drain("default", api, now=time.time() + 45) == {"empty": 1}
    api.request.assert_called_once()


def test_trae_ide_history_deduplicates_completed_turns_when_hooks_have_no_native_turn_id(connection, tmp_path):
    project, api = connection
    rt = "trae"
    for answer in ("First answer", "Second answer"):
        assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Repeated question"))
        assert capture.enqueue("default", rt, event(project, "Stop", last_assistant_message=answer))
    cfg = config("default")
    report = tmp_path / "report.json"
    rows = [
        {"turn_id": f"native-{i}", "prompt_text": "Repeated question", "response_text": answer}
        for i, answer in enumerate(("First answer", "Second answer"))
    ]
    report.write_text(json.dumps({"session_id": "chat", "turns": rows}))
    result = reporting.report_session(api, "default", cfg, runtime=rt, project=project, source=report)
    assert result["queued"] and result["capture"] == "native-hooks-pending"
    api.request.assert_not_called()
    assert capture.drain("default", api, now=time.time() + 40) == {"sent": 2, "report_waiting": 1}
    assert capture.drain("default", api, now=time.time() + 41) == {"report_delegated": 1}
    assert reporting.report_session(api, "default", cfg, runtime=rt, project=project, source=report)["delegated"]
    api.request.reset_mock()
    report.write_text(json.dumps({"session_id": "chat", "turns": [*rows, {
        "turn_id": "other", "prompt_text": "Repeated question", "response_text": "Different answer",
    }]}))
    assert reporting.report_session(api, "default", cfg, runtime=rt, project=project, source=report)["reported"]
    assert [t["response_text"] for t in api.request.call_args.kwargs["body"]["turns"]] == ["Different answer"]


def test_uncertain_fallback_receipt_does_not_let_late_native_stop_send_twice(connection, tmp_path):
    project, api = connection
    rt = "trae"
    assert capture.enqueue("default", rt, event(project, "UserPromptSubmit", prompt="Question", turn="native"))
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"session_id": "chat", "turns": [
        {"turn_id": "native", "prompt_text": "Question", "response_text": "Answer"},
    ]}))
    assert reporting.report_session(api, "default", config("default"), runtime=rt, project=project,
                                    source=report)["queued"]
    api.request.return_value = (202, {}, {})
    assert capture.drain("default", api, now=time.time() + 40) == {"report_receipt_unconfirmed": 1}
    first = api.request.call_args.kwargs["body"]
    assert capture.enqueue("default", rt, event(project, "Stop", turn="native", last_assistant_message="Answer"))
    assert capture.drain("default", api, now=time.time() + 45) == {"report_receipt_unconfirmed": 1, "waiting": 1}
    assert api.request.call_count == 2 and api.request.call_args.kwargs["body"] == first
    api.request.return_value = (202, {}, {"ingestion_id": "delivered"})
    assert capture.drain("default", api, now=time.time() + 48) == {"report_sent": 1, "empty": 1}
    assert api.request.call_count == 3 and api.request.call_args.kwargs["body"] == first


def test_trae_cli_uses_native_rollout_without_hook_and_drops_injected_instructions(tmp_path, connection):
    project, api = connection
    root = tmp_path / "cli" / "sessions"
    cfg = config("default")
    cfg["transcript_roots"] = {"trae": str(root)}
    atomic_json(profile_key("default") / "config.json", cfg)
    ident = "01a2b8a1-aa07-76a3-9efb-3f07b4846f98"
    since = time.time() + 1
    rows = [{"type": "session_meta", "payload": {"id": ident, "cli_version": "0.226.0", "cwd": str(project),
                                                "source": "exec", "runtime_workspace_roots": [str(project)]}}]
    for at, key, prompt in [(since - 600, "old", "OLD"), (since, "new", "Read fixture")]:
        def row(kind, **payload):
            return {"type": kind, "timestamp": at, "payload": payload}

        rows.extend([
            row("event_msg", type="task_started", turn_id=key),
            row("turn_context", turn_id=key, cwd=str(project), model="trae-fixture"),
            row("response_item", type="message", role="user", content=[{"type": "input_text", "text": "PRIVATE"}]),
            row("event_msg", type="item_completed", turn_id=key,
                item={"type": "UserMessage", "content": [{"type": "text", "text": prompt}]}),
            row("response_item", type="function_call", name="Skill", call_id="native", arguments={"name": "demo"}),
            row("response_item", type="function_call_output", call_id="native", output="Skill instructions"),
            row("event_msg", type="task_complete", turn_id=key, last_agent_message="Done"),
        ])
    write_jsonl(root / "2026/12/28" / f"rollout-2026-12-28T01-00-00-{ident}.jsonl", rows)
    assert capture.drain("default", api, now=since + 10, quiet=0) == {"sent": 1}
    body = client_session_envelope(normalize_session_envelope(api.request.call_args.kwargs["body"]))
    turn, = body["turns"]
    assert turn["prompt_text"] == "Read fixture" and turn["used_skills"] == ["demo"]
    assert turn["capture"] == {"source": "trae-rollout", "status": "native", "unpaired_tool_calls": 0}
    assert turn["tool_results"][0]["tool_call_id"] == "native"
    assert "PRIVATE" not in json.dumps(body) and "OLD" not in json.dumps(body)
