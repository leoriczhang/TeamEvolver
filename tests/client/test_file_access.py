"""File evidence is scoped to verified installs, a specific tool call and a version window."""
import base64
import hashlib
import json
import time

import pytest

from session_ingestion.push.protocol import AgentProtocolError, client_session_envelope, normalize_session_envelope
from team_skills.library.bundle import bundle_tree_sha256
from teamevolver.client import bundles, skill_evidence, transcripts
from teamevolver.client.file_access import accesses
from teamevolver.client.transcripts import Turn
from teamevolver.skill_files import session_events

NOTE = "experience/旁白 同步.md"
REF = "references/audio/subtitles.md"
FILES = {"SKILL.md": b"# Sample", NOTE: b"Keep in sync\n", REF: b"Title\nCaption\n",
         "scripts/render.py": b"print(5)", "assets/board.json": b"{}"}


def install(root, files=FILES, version=1):
    bundle = {"name": "workflow", "skill_id": "skill-01", "version": version,
              "tree_sha256": bundle_tree_sha256(files),
              "files": [{"path": k, "content_b64": base64.b64encode(v).decode()} for k, v in files.items()]}
    bundles.install("default", root.parent, [bundle])


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    path = tmp_path / "my skills" / "workflow"
    install(path)
    return path


def report(*turns):
    doc = transcripts.envelope("codex", "native", "user", turns,
                               known=skill_evidence.observer("default"), tool_content="omit")
    packet = client_session_envelope(normalize_session_envelope(doc))
    return packet, list(session_events(packet))


def test_search_then_read_then_execute_and_do_not_expose_private_text(root):
    t = Turn("turn", time.time(), str(root), ["render"], "ok")
    t.call("a", "exec_command", {"cmd": 'rg -n "secret phrase" experience/'})
    t.result("a", f"{NOTE}:1:secret phrase")
    t.call("b", "Read", {"file_path": str(root / NOTE)})
    t.result("b", "1\tKeep in sync")
    t.call("c", "Bash", {"command": "sed -n '2,3p' references/audio/subtitles.md"})
    t.result("c", "Caption")
    t.call("d", "shell", {"command": "python3 scripts/render.py --src assets/board.json"})
    t.result("d", "5")
    t.call("e", "read_file", {"path": "assets/board.json"})
    t.result("e", "{}")
    t.completed = time.time()
    doc, events = report(t)
    assert [(r["path"], r["action"], r["scope"]) for r in events] == [
        (NOTE, "search", "match"), (NOTE, "read", "full"), (REF, "read", "excerpt"),
        ("scripts/render.py", "execute", "process"), ("assets/board.json", "read", "full")]
    assert events[0]["line"] == 1 and events[0]["unit_id"] == events[1]["unit_id"]
    assert events[1]["file_sha256"] == hashlib.sha256(FILES[NOTE]).hexdigest()
    assert all(row["version"] == 1 for row in events)
    assert not any(s in json.dumps(doc) for s in ("secret phrase", "Keep in sync", str(root)))
    assert [r["event_id"] for r in doc["turns"][0]["skill_refs"]] == list("bcde")
    assert all(row["turn"] == 1 for row in events)


@pytest.mark.parametrize("command,output", [
    ("echo references/audio/subtitles.md", "references/audio/subtitles.md"),
    ("cat references/audio/subtitles.md | wc -l", "2"),
    ("grep -q hi references/audio/subtitles.md", "no matches"),
    ("cat references/audio/subtitles.md", "Process exited with code 1\nOutput:\nTitle"),
    ("cat references/audio/subtitles.md", "[omitted]"),
    ("cat references/audio/subtitles.md", "cat: cannot read"),
    ("python -c 'print(1)' scripts/render.py", "1"),
    ("python scripts/render.py && true", "5"),
    ("rg 'references/audio/subtitles.md' /tmp", "references/audio/subtitles.md:1:text"),
    ("cat experience/../SKILL.md", "# Sample"),
    ("sed -i s/a/b/ references/audio/subtitles.md", "Title"),
    ("cat $DIR/references/audio/subtitles.md", "Title"),
])
def test_unsupported_shell_ambiguous_failure_or_search_pattern_is_not_a_receipt(command, output, root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("a", "Bash", {"command": command})
    t.result("a", output)
    t.completed = time.time()
    assert not report(t)[1]


def test_grep_does_not_establish_use_and_unmanaged_changed_file_is_not_reported(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("a", "Grep", {"path": "references", "pattern": "Caption"})
    t.result("a", f"{REF}:2:Caption")
    t.call("b", "read_file", {"path": REF})
    t.result("b", "missing", True)
    t.completed = time.time()
    doc, events = report(t)
    assert len(events) == 1 and "used_skills" not in doc["turns"][0]
    (root / REF).write_text("local")
    assert not report(t)[1]


def test_delayed_read_version_ambiguity_and_move_lineage(root):
    def read(path, text, start=None):
        turn = Turn("turn", start or time.time(), str(root), ["task"], "ok")
        turn.call("call", "read_file", {"path": path})
        turn.result("call", text)
        turn.completed = time.time()
        return turn
    before = read(REF, FILES[REF].decode())
    start = time.time()
    install(root, {**FILES, REF: b"updated ref"}, 2)
    during = read(REF, "updated ref", start)
    ambiguous = read(REF, "partial", start)
    dest = "references/renamed.md"
    install(root, {**{k: v for k, v in FILES.items() if k != REF}, dest: b"updated ref"}, 3)
    after = read(dest, "updated ref")
    _, events = report(before, during, ambiguous, after)
    assert [r["version"] for r in events] == [1, 2, None, 3]
    assert "file_sha256" not in events[2]
    assert len({r["unit_id"] for r in events if r.get("version")}) == 1


def test_reject_unpaired_privileged_or_host_path_receipts(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("a", "Read", {"path": NOTE})
    t.result("a", "Keep in sync")
    t.completed = time.time()
    packet, _ = report(t)
    for patch in ({"event_id": "absent"}, {"path": "/private/token"}, {"path": "experience/../key"},
                  {"action": "applied"}, {"applied": True}, {"kind": "reference"}, {"file_sha256": "invalid"}):
        doc = json.loads(json.dumps(packet))
        doc["turns"][0]["skill_file_events"][0].update(patch)
        with pytest.raises(AgentProtocolError):
            normalize_session_envelope(doc)


def test_cd_and_only_real_grep_hits():
    result = list(accesses("Bash", {"command": "cd '/mnt/skills/video' && rg -n 'color' references/"},
                           "references/colors.md:10:red\nexperience/no.md:1:blue"))
    assert result == [("/mnt/skills/video/references/colors.md", "search", "match", 10, "")]


def test_loop_and_search_keep_access_scope_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills" / "workflow"
    install(root)
    t = Turn("turn", time.time(), str(tmp_path), ["task"], "ok")
    cmd = f's="{root}"; for p in "$s/{REF}" "$s/{NOTE}"; do printf "--- %s ---" "$p"; cat "$p"; done'
    t.call("loop", "Bash", {"command": cmd})
    t.result("loop", f"--- {root}/{REF} ---\nTitle\nCaption\n--- {root}/{NOTE} ---\nKeep in sync")
    t.call("grep", "Bash", {"command": f"rg Sample {root}/SKILL.md | head -n 1"})
    t.result("grep", "# Sample")
    t.completed = time.time()
    packet, data = report(t)
    assert [(r["path"], r["scope"]) for r in data] == [(REF, "full"), (NOTE, "full"), ("SKILL.md", "match")]
    assert [r["event_id"] for r in packet["turns"][0]["skill_refs"]] == ["loop"]


def test_many_matches_cannot_hide_a_subsequent_read(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("find", "rg", {"path": "references"})
    t.result("find", "\n".join(f"{REF}:{n}:example" for n in range(1, 150)))
    t.call("open", "Read", {"path": REF})
    t.result("open", FILES[REF].decode())
    t.completed = time.time()
    _, events = report(t)
    assert len(events) == 128 and events[-1]["action"] == "read"


def test_grep_many_roots_and_stale_content_cannot_pin_release(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("grep", "Bash", {"command": "rg -n 'Caption$' experience references"})
    t.result("grep", f"{REF}:2:Caption")
    t.call("other", "Read", {"path": NOTE})
    t.result("other", "This version is not installed.")
    t.completed = time.time()
    packet, events = report(t)
    assert [row["path"] for row in events] == [REF, NOTE]
    assert events[0]["line"] == 2 and events[1]["version"] is None and "file_sha256" not in events[1]
    assert not packet["turns"][0].get("used_skills")


def test_ambiguous_tool_pair_is_rejected(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    t.call("read", "Read", {"path": NOTE})
    t.result("read", FILES[NOTE].decode())
    t.completed = time.time()
    packet, _ = report(t)
    turn = packet["turns"][0]
    turn["tool_calls"].append({**turn["tool_calls"][0]})
    with pytest.raises(AgentProtocolError, match="unpaired"):
        normalize_session_envelope(packet)


def test_named_activation_only_counts_document_witness_as_read(root):
    t = Turn("turn", time.time(), str(root), ["task"], "ok")
    for key, result in [("status", "loaded"), ("document", FILES["SKILL.md"].decode())]:
        t.call(key, "Skill", {"name": "workflow"})
        t.result(key, result)
    t.completed = time.time()
    _, events = report(t)
    assert [(e["path"], e["event_id"]) for e in events] == [("SKILL.md", "document")]


def test_optional_version_and_legacy_reference_folders():
    from teamevolver.client.file_access import file_kind
    from teamevolver.skill_files import access_hints
    assert file_kind("templates/BRIEF.md") == "asset"
    for path in ("reference/timing.md", "references/timing.md", "refs/timing.md"):
        event = {"name": "video", "skill_id": "id", "action": "read", "scope": "excerpt",
                 "basis": "unknown", "kind": "reference", "event_id": "call", "path": path}
        hints = access_hints({"turns": [{"skill_file_events": [event]}]})
        assert len(hints) == 1 and "version" not in hints[0]
