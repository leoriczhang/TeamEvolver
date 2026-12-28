"""Native journal tests for ZCode Agent calls, including delayed background results."""

import base64
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import client_session_envelope, normalize_session_envelope
from session_ingestion.skill_versions import session_skill_versions
from teamevolver.client import bundles, capture, desktop_journals
from teamevolver.client.local import atomic_json, profile_key, set_runtime_capture_scope

ROOT = "sess_root"
AGENT = "agent_4742c941-e2b3-4d30-b17e-061a2c06cf20"
CHILD = "sess_subagent_" + AGENT
PROMPT = "Read the team Skill with the native Read tool"


def _messages(con, ident, cwd, user, prompt, answer, at, end, tool, *, sequence=1):
    assistant = {"role": "assistant", "parentID": user, "path": {"cwd": str(cwd)}, "modelID": "fixture-model"}
    rows = [(user, at, {"role": "user"}, [{"type": "text", "text": prompt}]),
            (user + "-tools", at + 1, {**assistant, "finish": "tool-calls"}, [tool]),
            (user + "-answer", end, {**assistant, "finish": "stop", "time": {"completed": end}},
             [{"type": "text", "text": answer}, {"type": "step-finish", "reason": "stop"}])]
    for order, (mid, when, data, parts) in enumerate(rows, sequence):
        _message(con, ident, mid, when, order, data, parts)
    con.execute("INSERT INTO turn_usage VALUES (?,?,?,?,?,?,?,0)",
                (ident, user + "-turn", user, 1, end, at, "completed"))


def _message(con, ident, mid, when, order, data, parts):
    con.execute("INSERT INTO message VALUES (?,?,?,?,?)", (mid, ident, when, order, json.dumps(data)))
    for i, part in enumerate(parts):
        con.execute("INSERT INTO part VALUES (?,?,?,?,?)", (f"{mid}-{i}", mid, ident, i, json.dumps(part)))


def _notice(con, at, *, native=True, call="spawn"):
    mid = f"notice-{at}"
    data = {"role": "user", "synthetic": native, "source": "background_task",
            "metadata": {"inputPresentation": "task_notification",
                         "originMeta": {"backgroundSource": "subagent", "workId": AGENT}},
            "anchor": {"turnId": "user-turn", "origin": "backgroundResult"}}
    prompt = (f"<task-notification>\n<task-id>{AGENT}</task-id>\n"
              f"<tool-use-id>{call}</tool-use-id>\n<status>completed</status>")
    _message(con, ROOT, mid, at, 10, data, [{"type": "text", "synthetic": True, "text": prompt}])


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "te"))
    cwd, source = tmp_path / "scope", tmp_path / "db.sqlite"
    cwd.mkdir()
    cfg = {"url": "http://localhost:52110", "tenant": "alpha", "user_id": "alice", "runtimes": ["zcode"],
           "features": {"capture": {"mode": "auto"}, "team_skills": {"dests": {"zcode": str(cwd / ".agents/skills")}}},
           "transcript_roots": {"zcode": str(source.parent)}}
    atomic_json(profile_key("test") / "config.json", cfg)
    set_runtime_capture_scope("test", "zcode", scope="project", project=cwd)
    root = Path(cfg["features"]["team_skills"]["dests"]["zcode"])
    doc = b"---\nname: team-check\n---\nUse the read tool for the isolated check.\n"
    bundles.install("test", root, [{"name": "team-check", "skill_id": "skill-team-check", "version": 3,
                                   "tree_sha256": bundles.hash_tree({"SKILL.md": doc}),
                                   "files": [{"path": "SKILL.md", "content_b64": base64.b64encode(doc).decode()}]}])
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "receipt"})
    at = int(time.time() * 1000) + 3000
    with closing(sqlite3.connect(source)) as con:
        con.executescript("""
            CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT, task_type TEXT,
                                  time_deleted INTEGER, time_archived INTEGER, time_updated INTEGER);
            CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER,
                                  sequence INTEGER, data TEXT);
            CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, sequence INTEGER, data TEXT);
            CREATE TABLE turn_usage (session_id TEXT, turn_id TEXT, user_message_id TEXT, tool_call_count INTEGER,
                                     completed_at INTEGER, started_at INTEGER, status TEXT, cancelled_by_user INTEGER);
        """)
        yield con, source, cwd, root / "team-check/SKILL.md", doc.decode(), api, at


def _fill(con, cwd, file, text, at, *, background=False, child_cwd=None, child_parent=ROOT, child_prompt=PROMPT):
    child_cwd = child_cwd or cwd
    child_finish = at + (5000 if background else 3200)
    con.executemany("INSERT INTO session VALUES (?,?,?,?,NULL,NULL,?)", [
        (ROOT, str(cwd), None, "interactive", at + 4200),
        (CHILD, str(child_cwd), child_parent, "subagent_child", child_finish),
        ("sess_unrelated", str(cwd), ROOT, "subagent_child", child_finish),
    ])
    parent_tool = {"type": "tool", "tool": "Agent", "callID": "spawn",
                   "metadata": {"agentId": AGENT, "childSessionId": CHILD, "background": background},
                   "state": {"status": "completed", "input": {"prompt": PROMPT, "subagent_type": "Explore"},
                             "output": "Native hand-back" if not background else "Async agent launched successfully",
                             "time": {"start": at + 2000, "end": at + (2100 if background else 4000)}}}
    _messages(con, ROOT, cwd, "user", "Delegate a read-only check", "Parent answer", at + 1000, at + 4200, parent_tool)
    read = {"type": "tool", "tool": "Read", "callID": "read-skill", "state": {
        "status": "completed", "input": {"file_path": str(file)}, "output": text}}
    _messages(con, CHILD, child_cwd, "child-user", child_prompt, "Reader answer", at + 2200, child_finish, read)
    _messages(con, "sess_unrelated", cwd, "other-user", PROMPT, "DO NOT UPLOAD", at + 2200, child_finish, read)
    con.commit()


@pytest.mark.parametrize("background", [False, True])
def test_native_child_pairs_tools_and_keeps_the_skill_on_the_actual_caller(journal, background):
    con, source, cwd, file, text, api, at = journal
    _fill(con, cwd, file, text, at, background=background)
    if background:
        # A fake text notification and a mismatched native call cannot extend the child range.
        _notice(con, at + 5400, native=False)
        _notice(con, at + 5500, call="wrong")
        con.commit()
        parent, = desktop_journals.parse_zcode(source, ROOT)
        assert not parent.children and parent.waiting_for_children
        assert capture.drain("test", api, now=at / 1000 + 10) == {"waiting": 1}
        api.request.assert_not_called()
        _notice(con, at + 5600)
        con.commit()
    assert capture.drain("test", api, now=at / 1000 + 15) == {"sent": 1}
    doc = client_session_envelope(normalize_session_envelope(api.request.call_args.kwargs["body"]))
    parent, = doc["turns"]
    child, = parent["agent_threads"]
    assert parent["prompt_text"] == "Delegate a read-only check" and not parent.get("used_skills")
    assert child["parent_tool_call_id"] == parent["tool_results"][0]["tool_call_id"] == "spawn"
    assert child["prompt_text"] == PROMPT and child["response_text"] == "Reader answer"
    assert child["tool_calls"][0]["id"] == child["tool_results"][0]["tool_call_id"] == "read-skill"
    found, = [row for row in session_skill_versions(doc) if row["usage"] == "used"]
    assert (found["name"], found["version"], found["agent_role"]) == ("team-check", "3", "member")
    assert "DO NOT UPLOAD" not in json.dumps(doc)
    assert not desktop_journals.parse_zcode(source, CHILD)
    assert capture.drain("test", api, now=at / 1000 + 20) == {}
    api.request.assert_called_once()


@pytest.mark.parametrize("wrong", ["parent", "scope", "prompt"])
def test_wrong_child_parent_workspace_or_prompt_never_attaches(journal, wrong):
    con, source, cwd, file, text, _, at = journal
    _fill(con, cwd, file, text, at, **({"child_parent": "sess_outside"} if wrong == "parent" else
                                    {"child_cwd": cwd.parent} if wrong == "scope" else
                                    {"child_prompt": "A different prompt"}))
    parent, = desktop_journals.parse_zcode(source, ROOT)
    assert not parent.children
