import base64
import time
from unittest.mock import Mock

import pytest

from session_ingestion.projections import session_list_meta
from session_ingestion.push.protocol import client_session_envelope, normalize_session_envelope
from teamevolver.client import agent_threads, bundles, capture
from teamevolver.client.local import atomic_json, profile_key, set_runtime_capture_scope


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "work"
    root.mkdir()
    managed = root / ".cursor" / "skills"
    skill = b"---\nname: witness\n---\nNative child proof.\n"
    catalog_only = b"---\nname: catalog-only\n---\nNot used.\n"
    bundles.install("test", managed, [{
        "name": name, "skill_id": f"team-{name}", "version": version,
        "tree_sha256": bundles.hash_tree({"SKILL.md": body}),
        "files": [{"path": "SKILL.md", "content_b64": base64.b64encode(body).decode()}],
    } for name, body, version in [("witness", skill, 2), ("catalog-only", catalog_only, 1)]])
    atomic_json(profile_key("test") / "config.json", {
        "url": "http://127.0.0.1:52010", "tenant": "team", "user_id": "tester", "runtimes": ["cursor"],
        "features": {"capture": {"mode": "auto"}, "team_skills": {"dests": {"cursor": str(managed)}}},
    })
    set_runtime_capture_scope("test", "cursor", scope="project", project=root)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "test-only"})
    return root, managed / "witness" / "SKILL.md", skill.decode(), api


def hook(root, generation, name, **fields):
    return capture.enqueue("test", "cursor", {"conversation_id": "parent", "generation_id": generation,
                                              "workspace_roots": [str(root)], "hook_event_name": name, **fields})


def spawn(root, generation):
    assert hook(root, generation, "beforeSubmitPrompt", prompt=f"Delegate {generation}")
    assert hook(root, generation, "subagentStart", subagent_id="child", subagent_type="explore",
                task="Read the team Skill", tool_call_id="shared-id", parent_conversation_id="parent",
                subagent_model="child-model")
    start = {"tool_name": "Task", "tool_use_id": "shared-id", "tool_input": {"task": "Read the team Skill"}}
    assert hook(root, generation, "preToolUse", **start)
    assert hook(root, generation, "postToolUse", tool_output="Parent task returned", **start)


def stop(root, generation, **fields):
    assert hook(root, generation, "afterAgentResponse", text=f"Completed {generation}")
    assert hook(root, generation, "stop", status="completed", **fields)


def test_verified_child_tools_keep_their_own_ids_and_skill_version_across_turns(workspace):
    root, path, skill, api = workspace
    spawn(root, "one")
    stop(root, "one")  # The root may finish while the delegated agent is still completing.
    assert capture.drain("test", api, quiet=0, now=time.time() + 10) == {"waiting": 1}
    call = {"tool_name": "Read", "tool_use_id": "shared-id", "tool_input": {"path": str(path)},
            "agent_id": "child", "parent_tool_call_id": "shared-id"}
    assert not hook(root, "two", "preToolUse", **call)
    assert not hook(root, "one", "preToolUse", cwd=str(root.parent), **call)
    assert hook(root, "one", "preToolUse", **call)
    assert hook(root, "one", "postToolUse", tool_output=skill, **call)
    assert hook(root, "one", "afterAgentResponse", agent_id="child", text="Child actually read the Skill.")
    assert hook(root, "one", "subagentStop", subagent_id="child", parent_conversation_id="parent",
                task="Read the team Skill", status="completed", tool_call_count=1,
                summary="Do not confuse the summary for the original answer")
    assert hook(root, "two", "beforeSubmitPrompt", prompt="Next turn")
    stop(root, "two")
    assert capture.drain("test", api, quiet=0, now=time.time() + 10) == {"sent": 2}
    payloads = [call.kwargs["body"] for call in api.request.call_args_list]
    source, = {body["runtime_context"]["client_source_id"] for body in payloads}
    assert source
    first, = [body for body in payloads if body["turns"][0].get("agent_threads")]
    saved = client_session_envelope(normalize_session_envelope(first))
    turn, = saved["turns"]
    child, = turn["agent_threads"]
    assert turn["tool_results"][0]["content"] == "Parent task returned"
    assert child["parent_tool_call_id"] == child["tool_results"][0]["tool_call_id"] == "shared-id"
    assert child["response_text"] == "Child actually read the Skill." and child["models"] == ["child-model"]
    assert not turn.get("used_skills") and child["used_skills"] == ["witness"]
    versions = session_list_meta(saved)["used_skill_versions"]
    assert [(ref["name"], ref["version"], ref["agent_name"]) for ref in versions] == [("witness", "2", "explore")]
    assert set(session_list_meta(saved)["available_skills"]) == {"witness", "catalog-only"}
    assert capture.drain("test", api, quiet=0, now=time.time() + 20) == {}


def test_child_completion_summary_without_native_answer_marks_partial(workspace):
    root, _, _, api = workspace
    spawn(root, "one")
    assert hook(root, "one", "subagentStop", subagent_id="child", parent_conversation_id="parent",
                status="completed", tool_call_count=0, summary="A summary, not an original response")
    stop(root, "one")
    assert capture.drain("test", api, quiet=0, now=time.time() + agent_threads.GRACE_SECONDS + 15) == {"sent": 1}
    saved = api.request.call_args.kwargs["body"]["turns"][0]
    assert not saved.get("agent_threads") and saved["capture"]["status"] == "partial"
    assert saved["capture"]["gaps"] == ["delegated-trace-unavailable"]
