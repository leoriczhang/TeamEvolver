import base64
import json
import sqlite3
import time
from contextlib import closing
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import normalize_session_envelope
from teamevolver.client import bundles, capture, desktop_journals, qwenwork_hooks, reporting, transcripts, zcode_session
from teamevolver.client.local import atomic_json, profile_key, set_runtime_capture_scope


@pytest.fixture
def journal(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "te"))
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "flash-cli"
    root.mkdir()
    path = root / "qwenwork.db"
    cfg = {"url": "http://localhost:52110", "user_id": "alice", "tenant": "alpha", "runtimes": ["qwenwork"],
           "features": {"capture": {"mode": "auto"}}, "transcript_roots": {"qwenwork": str(root)}}
    atomic_json(profile_key("test") / "config.json", cfg)
    set_runtime_capture_scope("test", "qwenwork", scope="project", project=project)
    api = Mock()
    api.request.return_value = (202, {}, {"ingestion_id": "received"})
    start = int((time.time() + 3) * 1000)
    with closing(sqlite3.connect(path)) as con:
        con.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, parent_id TEXT, time_archived INTEGER,
                                time_updated INTEGER);
          CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
          CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT);
        """)
    return project, path, start, api, cfg


def _seed(con, cwd, at, ident="ses_root", *, parent=None):
    con.execute("INSERT INTO session VALUES (?,?,?,NULL,?)", (ident, str(cwd), parent, at + 5000))


def _row(con, cwd, at, i, ident="ses_root", *, text=None, wrong_parent=False, skill_path=None):
    prefix = f"{ident}-{i}"
    original = text or f"Question {i}"
    rows = [("user", {"role": "user"}, [{"type": "text", "text": original}])]
    executed = []
    if skill_path:
        executed = [{"type": "tool", "callID": "c1", "tool": "read", "state": {
            "input": {"file_path": str(skill_path)}, "status": "completed", "output": "VERIFIED"}}]
    if executed:
        rows.append(("tool", {"role": "assistant", "finish": "tool-calls"}, executed))
    rows.append(("assistant", {"role": "assistant", "finish": "stop", "time": {"completed": at + 500}}, [
        {"type": "reasoning", "text": "PRIVATE"}, {"type": "text", "text": f"Answer {i}"},
        {"type": "step-finish", "reason": "stop"},
    ]))
    for n, (suffix, msg, parts) in enumerate(rows):
        mid = f"{prefix}-{suffix}"
        if msg["role"] == "assistant":
            msg.update(parentID="not-this-turn" if wrong_parent else prefix + "-user", mode="qwenwork",
                       path={"cwd": str(cwd), "root": "/"}, modelID="flash")
        con.execute("INSERT INTO message VALUES (?,?,?,?)", (mid, ident, at + n, json.dumps(msg)))
        for j, part in enumerate(parts):
            con.execute("INSERT INTO part VALUES (?,?,?,?)", (f"{mid}-{j}", mid, ident, json.dumps(part)))


def test_live_wal_scope_and_incremental_completed_turns(journal):
    cwd, path, at, api, _ = journal
    local = cwd / ".agents/skills/verify/SKILL.md"
    local.parent.mkdir(parents=True)
    local.write_text("VERIFIED")
    with closing(sqlite3.connect(path)) as con:
        _seed(con, cwd, at)
        _seed(con, cwd.parent, at, "ses_outside")
        _seed(con, cwd, at, "ses_unlinked", parent="ses_root")
        _row(con, cwd, at - 90_000, 0, text="NOT AUTHORIZED")
        _row(con, cwd.parent, at, 1, "ses_outside", text="NOT AUTHORIZED")
        _row(con, cwd, at, 1, "ses_unlinked", text="NOT A ROOT")
        _row(con, cwd, at, 1, skill_path=local)
        _row(con, cwd, at + 1000, 2, wrong_parent=True)
        con.commit()
        assert capture.drain("test", api, quiet=0, now=at / 1000 + 10) == {"sent": 1}
        doc = normalize_session_envelope(api.request.call_args.kwargs["body"])
        turn, = doc["turns"]
        assert turn["prompt_text"] == "Question 1" and turn["response_text"] == "Answer 1"
        assert turn["used_skills"] == ["verify"] and turn["models"] == ["flash"]
        assert turn["tool_calls"][0]["id"] == turn["tool_results"][0]["tool_call_id"] == "c1"
        assert turn["capture"]["source"] == "qwenwork-journal"
        assert "PRIVATE" not in json.dumps(doc) and "NOT AUTHORIZED" not in json.dumps(doc)
        _row(con, cwd, at + 1400, 3)
        con.execute("UPDATE session SET time_updated=? WHERE id='ses_root'", (at + 9000,))
        con.commit()
        assert capture.drain("test", api, quiet=0, now=at / 1000 + 14) == {"sent": 1}
        follow = api.request.call_args.kwargs["body"]
        assert follow["runtime_context"] == doc["runtime_context"]
        assert [t["prompt_text"] for t in follow["turns"]] == ["Question 3"]
        assert capture.drain("test", api, quiet=0, now=at / 1000 + 20) == {}


def test_qwenwork_native_session_takes_precedence_over_desktop_fallback(journal, tmp_path):
    cwd, path, at, api, cfg = journal
    with closing(sqlite3.connect(path)) as con:
        _seed(con, cwd, at)
        _row(con, cwd, at, 1, text='<host_context>\n<system-reminder>\nDO NOT UPLOAD\n'
             '<user-input-ref value="1df40d9f-518d-48f9-910d-047955f5c12a" />\n'
             '</system-reminder>\n</host_context>\n\nQuestion 1')
        _row(con, cwd, at + 800, 2, text='<host_context>\nMalformed host context')
        _seed(con, cwd, at, "ses_other")
        _row(con, cwd, at + 500, 3, "ses_other")
        con.commit()
    turns = desktop_journals.parse(path, "ses_root", str(cwd))
    assert [turn.prompts[0] for turn in turns] == ["Question 1"]
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"session_id": "different-desktop-id", "turns": [
        {"prompt_text": "Question 1", "response_text": "Answer 1"},
    ]}))
    observed = reporting.report_session(api, "test", cfg, runtime="qwenwork", project=cwd, source=report,
                                        now=at / 1000 + 6)
    assert observed["delegated"] and observed["capture"] == "native-journal"
    api.request.assert_not_called()
    qwenwork_hooks.configuration("test", 17644)
    assert capture.drain("test", api, quiet=0, now=at / 1000 + 15) == {}
    api.request.assert_not_called()
    assert not desktop_journals.database(path.with_name("wrong.db"))


def test_qwenwork_mixed_fallback_never_resubmits_native_turns(journal, tmp_path):
    cwd, path, at, api, cfg = journal
    with closing(sqlite3.connect(path)) as con:
        _seed(con, cwd, at)
        _row(con, cwd, at, 1)
        _seed(con, cwd, at, "ses_other")
        _row(con, cwd, at, 2, "ses_other")
        con.commit()
    report = tmp_path / "mixed.json"
    atomic_json(report, {"session_id": "desktop-native-id", "turns": [
        {"prompt_text": "Question 1", "response_text": "Answer 1"},
        {"prompt_text": "Question 2", "response_text": "Answer 2"},
        {"prompt_text": "Older no-journal task", "response_text": "Only the visible reply"},
    ]})
    result = reporting.report_session(api, "test", cfg, runtime="qwenwork", project=cwd, source=report,
                                      now=at / 1000 + 9)
    assert result["reported"] and result["turns"] == 1
    turn, = api.request.call_args.kwargs["body"]["turns"]
    assert turn["prompt_text"] == "Older no-journal task" and turn["capture"]["status"] == "partial"
    api.reset_mock()
    atomic_json(report, {"session_id": "ses_other", "turns": [
        {"prompt_text": "Question 2", "response_text": "Answer 2"},
    ]})
    assert reporting.report_session(api, "test", cfg, runtime="qwenwork", project=cwd, source=report,
                                    now=at / 1000 + 9)["delegated"]
    api.request.assert_not_called()


def test_temporary_database_lock_keeps_the_watcher_marker(journal):
    cwd, path, at, api, _ = journal
    with closing(sqlite3.connect(path)) as con:
        con.execute("PRAGMA journal_mode=DELETE")
        _seed(con, cwd, at)
        _row(con, cwd, at, 1)
        con.commit()
        assert capture.drain("test", api) == {"waiting": 1}  # Persist discovery before the journal locks.
        con.execute("BEGIN EXCLUSIVE")
        assert capture.drain("test", api, now=at / 1000 + 10) == {"qwenwork_journal_unavailable": 1, "waiting": 1}
        api.request.assert_not_called()
        con.rollback()
    assert capture.drain("test", api, now=at / 1000 + 15) == {"sent": 1}
    api.request.assert_called_once()


@pytest.mark.parametrize("message,is_retryable", [("database is locked", True), ("interrupted", True),
                                                  ("file is not a database", False)])
def test_legacy_sqlite_exceptions_without_result_codes(journal, monkeypatch, message, is_retryable):
    _, path, _, _, _ = journal
    error = sqlite3.OperationalError(message)
    assert not hasattr(error, "sqlite_errorcode")
    error_type = desktop_journals.JournalBusy if is_retryable else desktop_journals.ClientError
    monkeypatch.setattr(sqlite3, "connect", Mock(side_effect=error))
    with pytest.raises(error_type) as raised, desktop_journals._reader(path):
        pytest.fail("journal should not open")
    assert type(raised.value) is error_type


def test_qwenwork_reads_delegated_mode_without_replacing_the_child_prompt(journal):
    cwd, path, at, api, _ = journal
    local = cwd / ".agents/skills/verify/SKILL.md"
    local.parent.mkdir(parents=True)
    local.write_text("VERIFIED")
    with closing(sqlite3.connect(path)) as con:
        child = "ses_native_child"
        _seed(con, cwd, at)
        _seed(con, cwd, at, child, parent="ses_root")
        _row(con, cwd, at, 1, skill_path=local)
        _row(con, cwd, at + 100, 1, child, text="Check the Skill", skill_path=local)
        task = {"type": "tool", "tool": "task", "callID": "task-1", "state": {
            "status": "completed", "input": {"subagent_type": "general", "prompt": "Check the Skill"},
            "output": "Native child result", "time": {"start": at + 50, "end": at + 350},
            "metadata": {"sessionId": child, "parentSessionId": "ses_root"}}}
        con.execute("UPDATE part SET data=? WHERE message_id='ses_root-1-tool'", (json.dumps(task),))
        con.execute("UPDATE message SET data=json_set(data, '$.mode', 'general', '$.time.completed', ?) "
                    "WHERE session_id=? AND json_extract(data, '$.role')='assistant'", (at + 250, child))
        con.commit()
        assert capture.drain("test", api, now=at / 1000 + 10) == {"sent": 1}
        parent, = normalize_session_envelope(api.request.call_args.kwargs["body"])["turns"]
        traced, = parent["agent_threads"]
        assert traced["used_skills"] == ["verify"] and traced["agent_name"] == "general"
        assert traced["prompt_text"] == "Check the Skill" and traced["parent_tool_call_id"] == "task-1"
        con.execute("UPDATE part SET data=json_set(data,'$.text','Unrelated prompt') WHERE message_id=?",
                    (f"{child}-1-user",))
        con.commit()
        assert not desktop_journals.parse(path, "ses_root")[0].children


def test_zcode_turn_usage_binds_the_native_turn_and_works_with_default_hooks(journal, monkeypatch):
    cwd, path, at, api, cfg = journal
    monkeypatch.setenv("HOME", str(path.parent))
    conn_path = path.with_name("db.sqlite")
    path.rename(conn_path)
    ident = "sess_native"
    with closing(sqlite3.connect(conn_path)) as con:
        for statement in ["ALTER TABLE session ADD time_deleted INTEGER", "ALTER TABLE session ADD task_type TEXT",
                          "ALTER TABLE message ADD sequence INTEGER", "ALTER TABLE part ADD sequence INTEGER",
                          "CREATE TABLE turn_usage (session_id TEXT,turn_id TEXT,user_message_id TEXT,"
                          "tool_call_count INTEGER,completed_at INTEGER,started_at INTEGER,status TEXT,"
                          "cancelled_by_user INTEGER)"]:
            con.execute(statement)
        con.execute("INSERT INTO session (id,directory,time_updated,task_type) VALUES (?,?,?,?)",
                    (ident, str(cwd), at + 5000, "interactive"))
        con.execute("INSERT INTO message (id,session_id,time_created,data) VALUES (?,?,?,?)",
                    ("synthetic", ident, at, json.dumps({"role": "user"})))
        con.execute("INSERT INTO part (id,message_id,session_id,data) VALUES (?,?,?,?)",
                    ("synthetic", "synthetic", ident, json.dumps({"type": "text", "text": "PRIVATE",
                                                                 "synthetic": True})))
        # Simulate a new row without a corresponding completed turn reservation.
        for i in (1, 2):
            for suffix, msg, parts in [
                ("u", {"role": "user"}, [{"type": "text", "text": f"Question {i}"}]),
                ("a", {"role": "assistant", "parentID": f"u{i}", "modelId": "observed",
                       "path": {"cwd": str(cwd)}, "finish": "stop", "time": {"completed": at + 3000}},
                 [{"type": "text", "text": f"Answer {i}"}, {"type": "step-finish", "reason": "stop"}]),
            ]:
                mid = f"{suffix}{i}"
                con.execute("INSERT INTO message VALUES (?,?,?,?,?)", (mid, ident, at + 1000, json.dumps(msg),
                            i * 3 + (suffix == "a")))
                for n, part in enumerate(parts):
                    con.execute("INSERT INTO part VALUES (?,?,?,?,?)", (f"{mid}-{n}", mid, ident, json.dumps(part), n))
        con.execute("INSERT INTO turn_usage VALUES (?,?,?,?,?,?,?,?)",
                    (ident, "turn-1", "u1", 0, at + 3000, at + 1000, "completed", 0))
        con.commit()
    cfg["runtimes"].append("zcode")
    cfg["transcript_roots"].update(zcode=str(conn_path.parent))
    atomic_json(profile_key("test") / "config.json", cfg)
    set_runtime_capture_scope("test", "zcode", scope="project", project=cwd)
    capture.install_hooks("zcode", "test")
    assert desktop_journals.zcode_owns(cfg, ident, str(cwd))
    assert not capture.enqueue("test", "zcode", {"hook_event_name": "UserPromptSubmit", "session_id": ident,
                              "turnId": "turn-1", "prompt": "Question 1", "cwd": str(cwd), "timestamp": at / 1000})
    assert capture.drain("test", api, quiet=0, now=at / 1000 + 10) == {"sent": 1}
    doc = normalize_session_envelope(api.request.call_args.kwargs["body"])
    turn, = doc["turns"]
    assert turn["capture"]["source"] == "zcode-journal" and turn["prompt_text"] == "Question 1"
    assert turn["models"] == ["observed"] and "PRIVATE" not in json.dumps(doc) and "Question 2" not in json.dumps(doc)
    with closing(sqlite3.connect(conn_path)) as con:
        # The UI's session.updated stamp does not change when turn_usage arrives later.
        con.execute("INSERT INTO turn_usage VALUES (?,?,?,?,?,?,?,?)",
                    (ident, "turn-2", "u2", 0, at + 3000, at + 1000, "completed", 0))
        con.commit()
    assert capture.drain("test", api, quiet=0, now=at / 1000 + 15) == {"sent": 1}
    second, = api.request.call_args.kwargs["body"]["turns"]
    assert second["prompt_text"] == "Question 2" and second["client_turn_id"] != turn["client_turn_id"]
    assert capture.drain("test", api, quiet=0, now=at / 1000 + 20) == {}
    assert api.request.call_count == 2


def test_zcode_repeat_read_uses_native_file_witness_without_changing_receipt(journal):
    cwd, _, at, _, cfg = journal
    location = cwd / ".agents/skills"
    doc = b"---\nname: verify\n---\nExact document\n"
    bundles.install("test", location, [{"name": "verify", "skill_id": "team-verify", "version": 2,
                    "tree_sha256": bundles.hash_tree({"SKILL.md": doc}),
                    "files": [{"path": "SKILL.md", "content_b64": base64.b64encode(doc).decode()}]}])
    cfg["features"]["team_skills"] = {"dests": {"zcode": str(location)}}
    atomic_json(profile_key("test") / "config.json", cfg)
    skill = str(location / "verify/SKILL.md")
    previous = {"path": skill, "tool": "Read", "schemaVersion": 1, "isPartialView": False}
    inputs = {"file_path": skill}
    args = {"type": "tool", "tool": "Read", "callID": "read"}
    rows = []
    for i, output in enumerate((doc.decode(), zcode_session.UNCHANGED_READ)):
        bot = {"role": "assistant", "parentID": f"u{i}", "path": {"cwd": str(cwd)}}
        rows.extend([(f"u{i}", at / 1000 + i * 4, {"role": "user"}, [("p", {"type": "text", "text": "Check"})]),
                     (f"t{i}", at / 1000 + i * 4 + 1, {**bot, "finish": "tool-calls"}, [("call", {**args,
                        "state": {"input": inputs, "status": "completed", "output": output,
                                  "metadata": {"readFileState": previous if not i else {},
                                               "serialization": {"truncated": False}}}})]),
                     (f"a{i}", at / 1000 + i * 4 + 2, {**bot, "finish": "stop",
                        "time": {"completed": at + (i * 4 + 2) * 1000}}, [
                        ("answer", {"type": "text", "text": "Done"}),
                        ("stop", {"type": "step-finish", "reason": "stop"})])])
    turns = desktop_journals._turns(rows, str(cwd), runtime="zcode")
    payload = transcripts.envelope("zcode", "sess_witness", "alice", turns,
                                   **capture.evidence_options("test", "zcode", "text"))
    fresh, repeated = payload["turns"]
    assert fresh["tool_results"][0]["content"] == doc.decode()
    assert repeated["tool_results"][0]["content"] == zcode_session.UNCHANGED_READ
    assert [ref["version"] for ref in repeated["skill_refs"] if ref["used"]] == [2]
    previous["isPartialView"] = True
    assert not desktop_journals._turns(rows, str(cwd), runtime="zcode")[1].skill_read_witnesses
