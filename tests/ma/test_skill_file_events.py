import hashlib

from teamevolver.managed_agents.events import turns
from teamevolver.skill_files import bind_native, session_events


def test_native_reads_search_execute_and_ambiguous_children_have_separate_receipts():
    events = [{"type": "user.message", "id": "u", "content": "Edit"}]

    def pair(key, tool, args, result, *, child="", **extra):
        identity = {"session_thread_id": child, "agent_name": "editor" if child else "owner"}
        events.extend([
            {"type": "agent.tool_use", "id": key, "name": tool, "input": args, **identity},
            {"type": "agent.tool_result", "id": key + "-r", "tool_use_id": key, "content": result, **identity, **extra}
        ])

    pair("find", "bash", {"command": "rg -n sync /mnt/skills/video/experience"},
         "/mnt/skills/video/experience/audio.md:2:sync")
    pair("read", "read_file", {"file_path": "/mnt/skills/id1/experience/audio.md"}, "# Audio")
    pair("failed", "bash", {"command": "cat /mnt/skills/video/SKILL.md"}, "err", exit_code=1)
    pair("child", "Read", {"path": "/mnt/skills/video/references/dialog.md"}, "body", child="x")
    pair("run", "Bash", {"command": "python /workspace/project/render.py"}, "ok")
    pair("bad", "Read", {"path": "/mnt/skills/video/experience/unknown.md"}, "NOT IN PACKAGE")
    names = {"id1": "video"}
    graph = {"entry_agent_id": "main", "agents": {
        ident: {"name": label, "skills": [{"skill_id": "id1", "version": version}]}
        for ident, label, version in (("main", "owner", 1), ("a", "editor", 2), ("b", "editor", 3))
    }}
    projection = turns(events, names)
    sha = hashlib.sha256(b"# Audio").hexdigest()
    bind_native(projection, graph, names, mounts={"/workspace/project/": ("video", "scripts/")},
                manifests={("id1", "1"): {"experience/audio.md": {"sha256": sha}, "scripts/render.py": {}}})
    records = list(session_events({"turns": projection}))
    assert [(row["event_id"], row["action"], row["version"], row["thread"]) for row in records] == [
        ("find", "search", "1", ""), ("read", "read", "1", ""), ("run", "execute", "1", ""),
        ("child", "read", None, "x")]
    assert records[1]["basis"] == "content" and records[1]["file_sha256"] == sha
    assert records[-1]["basis"] == "unknown"


def test_search_only_is_not_a_native_invocation():
    events = [{"type": "user.message", "id": "0", "content": "task"},
              {"type": "agent.tool_use", "id": "1", "name": "Bash",
               "input": {"command": "rg test /mnt/skills/demo/experience"}},
              {"type": "agent.tool_result", "id": "2", "tool_use_id": "1",
               "content": "/mnt/skills/demo/experience/a.md:1:test"}]
    records = turns(events, {"demo-id": "demo"})
    bind_native(records, {"entry_agent_id": "m", "agents": {
        "m": {"skills": [{"skill_id": "demo-id", "version": 7}]}}}, {"demo-id": "demo"})
    assert not records[0]["used_skills"]
    assert records[0]["skill_file_events"][0]["action"] == "search"


def test_legacy_archive_projection_does_not_mutate_or_guess_tool_status_content():
    import copy

    from teamevolver.skill_files import display_events
    graph = {"entry_agent_id": "m", "agents": {"m": {"name": "maker", "skills": [
        {"skill_id": "id", "version": "4"}]}}}
    names = {"id": "video"}
    events = [
        {"type": "user.message", "id": "u", "content": "task"},
        {"type": "agent.tool_use", "id": "read", "name": "read_file",
         "input": {"path": "/mnt/skills/video/references/one.md"}},
        {"type": "agent.tool_result", "id": "1", "tool_use_id": "read", "content": "text"},
        {"type": "agent.tool_use", "id": "tool", "name": "skill", "input": {"name": "video"}},
        {"type": "agent.tool_result", "id": "2", "tool_use_id": "tool", "content": "loaded"},
    ]
    archive = {"runtime": {"type": "managed-agents", "agent_graph": graph}, "turns": turns(events, names)}
    before = copy.deepcopy(archive)
    receipt, = display_events(archive, names)
    assert receipt["path"] == "references/one.md" and receipt["version"] == "4"
    assert "file_sha256" not in receipt and archive == before
    archive["meta"] = {"file_evidence_revision": 1}
    assert display_events(archive, names) == []

    events[-1]["content"] = "# The actual document"
    frozen = {("id", "4"): {"SKILL.md": {"sha256": hashlib.sha256(events[-1]["content"].encode()).hexdigest()}}}
    records = turns(events, names)
    bind_native(records, graph, names, manifests=frozen)
    actual, = list(session_events({"turns": records}))
    assert (actual["event_id"], actual["path"], actual["scope"]) == ("tool", "SKILL.md", "full")
