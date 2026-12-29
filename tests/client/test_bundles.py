import base64
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from team_skills.library.bundle import bundle_tree_sha256
from team_skills.library.frontmatter import validate_skill_md
from teamevolver.client import bundles
from teamevolver.client.local import ClientError, atomic_json, profile_key
from teamevolver.client.transcripts import Turn


def bundle(files, *, version=1):
    return {"name": "workflow", "skill_id": "skill-01", "version": version, "tree_sha256": bundle_tree_sha256(files),
            "files": [{"path": k, "content_b64": base64.b64encode(v).decode()} for k, v in files.items()]}


def published_workflow(body, *, version=1, skill_id="skill-01"):
    content = b"---\r\nname: 'workflow'\r\ndescription: A workflow\r\nmetadata:\r\n  custom: true\r\n---\r\n" + body
    return {**bundle({"SKILL.md": content, "references/guide.md": b"Original reference"}, version=version),
            "skill_id": skill_id}


def test_install_never_overwrites_unmanaged_and_requires_verified_bytes(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    existing = root / "workflow"
    existing.mkdir(parents=True)
    (existing / "SKILL.md").write_text("handwritten")
    with pytest.raises(ClientError, match="unmanaged"):
        bundles.install("default", root, [bundle({"SKILL.md": b"published"})])
    root = tmp_path / "other"
    invalid = bundle({"SKILL.md": b"published"})
    invalid["tree_sha256"] = "no"
    with pytest.raises(ClientError, match="hash mismatch"):
        bundles.install("default", root, [invalid])
    assert not root.exists()


def test_observed_skill_version_needs_matching_read_and_no_silent_update(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    path = root / "workflow" / "SKILL.md"
    v1 = bundle({"SKILL.md": b"version 1\n", "references/check.md": b"check"})
    assert bundles.install("default", root, [v1], preview=True)[0]["state"] == "planned"
    assert not path.exists()
    assert bundles.install("default", root, [v1])[0]["state"] == "installed"
    assert bundles.install("default", root, [v1])[0]["state"] == "unchanged"
    lookup = bundles.skill_observer("default")
    turn = Turn("t1", time.time() + 1, str(tmp_path))
    assert lookup(turn, "Read", {"file_path": str(path)}, "     1\tversion 1")["version"] == 1
    assert lookup(turn, "Read", {"file_path": str(path)}, "1\tversion 1\n2\t")["version"] == 1
    wrapper = (f"<path>{path}</path>\n<type>file</type>\n<content>\n"
               "1: version 1\n\n(End of file - total 1 line)\n</content>")
    assert lookup(turn, "read", {"file_path": str(path)}, wrapper)["version"] == 1
    assert "version" not in lookup(turn, "Read", {"file_path": str(path)}, "part of SKILL.md")
    assert lookup(turn, "Bash", {"command": f"echo {path}"}, "version 1") is None
    path.write_text("edited")
    with pytest.raises(ClientError, match="locally changed"):
        bundles.install("default", root, [bundle({"SKILL.md": b"version 2"}, version=2)])
    assert path.read_text() == "edited"


def test_invalid_bundle_path_is_rejected_before_writing():
    malformed = {"files": [{"path": "../outside", "content_b64": "YQ=="}]}
    with pytest.raises(ClientError, match="Invalid file path"):
        bundles.unpack(malformed)


def test_two_connections_sync_and_retire_same_named_skills_independently(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    first, second = tmp_path / "one", tmp_path / "two"
    for profile in ("default", "other"):
        atomic_json(profile_key(profile) / "config.json", {"user_id": "alice"})
    original = published_workflow(b"First")
    bundles.install("default", first, [original])
    v2 = published_workflow(b"Second", version=2, skill_id="from-other")
    another = {**bundle({"SKILL.md": b"Another"}), "name": "other-skill", "skill_id": "skill-02"}
    rows = bundles.install("other", first, [v2, another])
    assert [(r["name"], r["state"]) for r in rows] == [
        ("other-skill", "installed"), ("workflow", "installed"),
    ]
    alias = first / "workflow-other"
    assert rows[1]["local_name"] == alias.name
    assert rows[1]["tree_sha256"] == v2["tree_sha256"]
    parsed = validate_skill_md((alias / "SKILL.md").read_bytes(), expected_name=alias.name)
    assert parsed["body"] == "Second"
    assert parsed["frontmatter"]["metadata"] == {"custom": True}
    assert (alias / "references/guide.md").read_bytes() == b"Original reference"
    assert bundles.installed_skills("other")[1]["local_name"] == alias.name
    assert bundles.install("other", first, [v2])[0]["state"] == "unchanged"
    v3 = published_workflow(b"Second updated", version=3, skill_id="from-other")
    assert bundles.install("other", first, [v3])[0]["local_name"] == alias.name
    path = alias / "SKILL.md"
    turn = Turn("t1", time.time() + 1, str(tmp_path))
    assert bundles.skill_observer("other")(turn, "Read", {"path": str(path)}, path.read_text()) == {
        "name": "workflow", "skill_id": "from-other", "version": 3,
    }
    assert bundles.skill_observer("default")(turn, "Read", {"path": str(path)}, path.read_text()) is None
    rows = bundles.install("other", first, [another], retired=[{
        "reason": "deleted", "name": "workflow", "version": 4, "skill_id": v2["skill_id"],
    }])
    assert rows[-1]["state"] == "retired" and rows[-1]["local_name"] == alias.name
    assert not alias.exists()
    assert (first / "other-skill" / "SKILL.md").read_text() == "Another"
    bundles.install("other", second, [v2])
    assert bundles.local_hash(first / "workflow") == original["tree_sha256"]
    assert bundles.local_hash(second / "workflow") == v2["tree_sha256"]


def test_background_sync_records_local_alias_without_overwriting_taken_alias(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    bundles.install("default", root, [published_workflow(b"First")])
    taken = root / "workflow-other"
    taken.mkdir()
    (taken / "SKILL.md").write_text("Hand-written Skill")
    atomic_json(profile_key("other") / "config.json", {
        "user_id": "bob", "features": {"team_skills": {"mode": "auto", "dests": {"codex": str(root)}}},
    })
    api = Mock()
    api.request.return_value = (200, {}, {"skills": [published_workflow(b"Second", skill_id="from-other")]})
    state = bundles.sync_configured("other", api, now=400)
    assert state["last_success"] == 400
    installed = state["dests"]["codex"][0]
    assert installed["state"] == "installed" and installed["local_name"].startswith("workflow-other-")
    assert (taken / "SKILL.md").read_text() == "Hand-written Skill"
    assert (root / installed["local_name"] / "SKILL.md").is_file()


def test_full_sync_does_not_lose_unrelated_team_skills_to_one_local_conflict(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "state"))
    atomic_json(profile_key("default") / "config.json", {"user_id": "alice"})
    root = tmp_path / "skills"
    reserved = root / "workflow" / "SKILL.md"
    reserved.parent.mkdir(parents=True)
    reserved.write_text("Handwritten local workflow")
    api = Mock()
    first = published_workflow(b"Team workflow")
    second = {**bundle({"SKILL.md": b"Team article Skill"}), "name": "article", "skill_id": "article-id"}
    api.request.return_value = 200, {}, {"skills": [first, second]}
    out = bundles.fetch(api, "default", root)
    assert {row["name"]: row["state"] for row in out} == {"article": "installed", "workflow": "unmanaged"}
    assert reserved.read_text() == "Handwritten local workflow"
    assert (root / "article" / "SKILL.md").read_bytes() == b"Team article Skill"
    with pytest.raises(ClientError, match="unmanaged"):
        bundles.fetch(api, "default", root, names=["workflow"])


@pytest.mark.parametrize("managed", [False, True])
def test_explicit_local_replacement_backs_up_and_tracks_team_version(tmp_path, monkeypatch, managed):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    target = root / "workflow"
    if managed:
        bundles.install("default", root, [published_workflow(b"Version one")])
    target.mkdir(parents=True, exist_ok=True)
    (target / "SKILL.md").write_text("Local edit")
    (target / "notes.txt").write_text("Original notes")
    incoming = published_workflow(b"Version two", version=2)
    before = bundles.local_files(target)
    plan, = bundles.install("default", root, [incoming], preview=True, replace_local=True)
    assert plan["state"] == "would_replace_local" and bundles.local_files(target) == before
    assert not (profile_key("default") / "skill-backups").exists()
    row, = bundles.install("default", root, [incoming], replace_local=True)
    assert row["state"] == "replaced_local"
    assert bundles.local_files(Path(row["backup"])) == before
    assert bundles.local_files(target) == bundles.unpack(incoming)
    assert bundles.installed_skills("default")[0]["version"] == 2
    assert list(bundles.skill_history.closed_installs("default")) == []  # Edits aren't release evidence.
    assert bundles.install("default", root, [incoming])[0]["state"] == "unchanged"
    assert bundles.install("default", root, [published_workflow(b"Next", version=3)])[0]["state"] == "installed"


@pytest.mark.parametrize("replace_local", [False, True])
def test_reconnect_adopts_identical_tree_without_rewriting_or_backup(tmp_path, monkeypatch, replace_local):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    target = root / "workflow"
    incoming = published_workflow(b"Team content", version=2)
    bundles.install("default", root, [incoming])
    bundles.index_path("default").unlink()  # Local files remain after a connection reset.
    stat = (target / "SKILL.md").stat()
    plan, = bundles.install("default", root, [incoming], preview=True, replace_local=replace_local)
    assert plan["state"] == "would_adopt" and not bundles.index_path("default").exists()
    since = time.time()
    adopted, = bundles.install("default", root, [incoming], replace_local=replace_local)
    assert adopted["state"] == "adopted" and "backup" not in adopted
    assert not (profile_key("default") / "skill-backups").exists()
    after = (target / "SKILL.md").stat()
    assert (after.st_ino, after.st_mtime_ns) == (stat.st_ino, stat.st_mtime_ns)
    receipt = bundles.read_json(bundles.index_path("default"), {})[str(target)]
    assert receipt["installed_at"] >= since  # Do not retroactively claim use or availability.
    assert bundles.installed_skills("default")[0]["version"] == 2
    assert bundles.install("default", root, [incoming])[0]["state"] == "unchanged"
    assert bundles.install("default", root, [published_workflow(b"Next", version=3)])[0]["state"] == "installed"


def test_adoption_defers_while_waiting_for_session_receipt(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    incoming = published_workflow(b"Team content")
    bundles.install("default", root, [incoming])
    bundles.index_path("default").unlink()
    profile = profile_key("default")
    pending = profile / "capture-pending" / "session.json"
    atomic_json(pending, {})
    atomic_json(profile / "capture-inbox" / "session.stop.json", {})
    assert bundles.install("default", root, [incoming], continue_on_conflict=True)[0]["state"] == "unmanaged"
    assert not bundles.index_path("default").exists()
    pending.unlink()
    assert bundles.install("default", root, [incoming], continue_on_conflict=True)[0]["state"] == "adopted"


def test_identical_skill_document_alone_does_not_restore_management(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    incoming = published_workflow(b"Team content")
    bundles.install("default", root, [incoming])
    bundles.index_path("default").unlink()
    reference = root / "workflow/references/guide.md"
    reference.write_bytes(b"Local reference")
    row, = bundles.install("default", root, [incoming], continue_on_conflict=True)
    assert row["state"] == "unmanaged" and reference.read_bytes() == b"Local reference"
    assert not bundles.index_path("default").exists()


def test_replace_local_never_replaces_symlinks_or_other_profile_skills(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    old, new = published_workflow(b"First"), published_workflow(b"Second", version=2, skill_id="another")
    bundles.install("first", root, [old])
    row, = bundles.install("second", root, [new], replace_local=True)
    assert row["local_name"] != "workflow" and bundles.local_files(root / "workflow") == bundles.unpack(old)
    shared = tmp_path / "other-skills"
    shared.mkdir()
    (shared / "workflow").symlink_to(root / "workflow", target_is_directory=True)
    with pytest.raises(ClientError, match="symlink"):
        bundles.install("second", shared, [new], replace_local=True)


@pytest.mark.parametrize("cause", [{"reason": "deleted"}, {"reason": "merged", "target": "delivery"}])
def test_full_sync_retires_only_explicit_matching_receipts(tmp_path, monkeypatch, cause):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "skills"
    original = bundle({"SKILL.md": b"published"})
    bundles.install("default", root, [original])
    row = {"name": "workflow", "skill_id": original["skill_id"], "version": 2, **cause}
    tombstone = [row]
    path = root / "workflow" / "SKILL.md"
    bundles.install("default", root, [])
    assert path.exists()
    for mismatch in ({"skill_id": "different"}, {"version": 1}, {"reason": "unknown"}):
        assert not bundles.install("default", root, [], retired=[row | mismatch])
        assert path.exists()
    assert bundles.install("default", root, [], retired=tombstone, preview=True)[0]["state"] == "would_retire"
    path.write_text("my local edit")
    assert bundles.install("default", root, [], retired=tombstone)[0]["state"] == "locally_modified"
    assert path.read_text() == "my local edit"
    path.write_bytes(b"published")
    assert bundles.install("default", root, [], retired=tombstone)[0]["state"] == "retired"
    assert not path.parent.exists()
    path.parent.mkdir()
    path.write_text("now unmanaged")
    assert not bundles.install("default", root, [], retired=tombstone)
    assert path.read_text() == "now unmanaged"


def test_new_client_handles_old_manifest_without_inferring_deletion(tmp_path, monkeypatch):
    from teamevolver.client.local import atomic_json, profile_key

    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    atomic_json(profile_key("default") / "config.json", {"user_id": "alice"})
    root = tmp_path / "skills"
    item = bundle({"SKILL.md": b"approved"})
    bundles.install("default", root, [item])
    api = Mock()
    api.request.return_value = (200, {}, {"skills": []})
    assert bundles.fetch(api, "default", root) == []
    assert (root / "workflow").is_dir()
    api.request.return_value = (200, {}, {"skills": [], "retired_by_merge": [{
        "skill_id": item["skill_id"], "version": 2, "name": "workflow", "target": "successor"}]})
    assert bundles.fetch(api, "default", root)[0]["state"] == "retired"
    assert not (root / "workflow").exists()


def test_entrypoint_install_replaces_previous_te_connect_copy_only(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "trae-skills"
    old = root / "te-connect"
    old.mkdir(parents=True)
    (old / "SKILL.md").write_text("---\nname: te-connect\ndescription: old\n---\n", encoding="utf-8")
    installed = bundles.install_entrypoint("default", "trae", root)
    assert installed[0]["state"] == "installed"
    assert "Task completion reporting" in (old / "SKILL.md").read_text(encoding="utf-8")
    other = root / "te-connect-manual" / "te-connect"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: workflow\n---\n", encoding="utf-8")
    with pytest.raises(ClientError, match="unmanaged"):
        bundles.install_entrypoint("default", "trae", root / "te-connect-manual")


def test_installed_skills_lists_verified_team_skills_except_entrypoint(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "trae-skills"
    bundles.install_entrypoint("default", "trae", root)
    bundles.install("default", root, [bundle({"SKILL.md": b"version 1\n"})])
    listed = bundles.installed_skills("default")
    assert listed == [{
        "name": "workflow", "version": 1, "skill_id": "skill-01",
        "path": str((root / "workflow").resolve()),
    }]
    (root / "workflow" / "SKILL.md").write_text("locally edited", encoding="utf-8")
    assert bundles.installed_skills("default") == []


def test_pull_and_status_use_the_selected_runtime_destination(tmp_path, monkeypatch):
    from teamevolver.client import __main__ as cli

    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    agy, codex = tmp_path / "agy-skills", tmp_path / "codex-skills"
    cfg = {"user_id": "alice", "runtimes": ["codex", "antigravity"], "runtime": "codex",
           "features": {"team_skills": {"dests": {"antigravity": str(agy), "codex": str(codex)}}}}
    atomic_json(profile_key("default") / "config.json", cfg)
    api = Mock()
    api.request.return_value = (200, {}, {"skills": [bundle({"SKILL.md": b"team instructions"})]})
    monkeypatch.setattr(cli, "service_api", lambda *_: api)
    parser = cli.build_parser()
    cli.skills(parser.parse_args(["skills", "pull", "--runtime", "antigravity", "--name", "workflow"]), cfg)
    assert (agy / "workflow" / "SKILL.md").is_file() and not codex.exists()
    assert cli.status(parser.parse_args(["status", "--runtime", "codex"]))["installed_team_skills"] == []
    assert cli.status(parser.parse_args(["status", "--runtime", "antigravity"]))["installed_team_skills"][0][
        "name"] == "workflow"


def test_trae_skill_tool_and_shell_reads_count_as_used_and_injected(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "client"))
    root = tmp_path / "trae-skills"
    bundles.install("default", root, [bundle({"SKILL.md": b"version 1\n"})])
    path = root / "workflow" / "SKILL.md"
    lookup = bundles.skill_observer("default")
    turn = Turn("t1", time.time() + 1, str(tmp_path))
    assert lookup(turn, "Skill", {"name": "workflow", "args": "run"}, "loaded") == {
        "name": "workflow", "skill_id": "skill-01", "version": 1,
    }
    assert lookup(turn, "functions.Skill", {"name": "workflow"}, "") == {
        "name": "workflow", "skill_id": "skill-01", "version": 1,
    }
    assert lookup(turn, "Skill", {"name": "unknown"}, "loaded") is None
    assert lookup(turn, "Shell", {"command": f"sed -n '1,40p' {path}"}, "version 1")["name"] == "workflow"
    assert lookup(turn, "Shell", {"command": f"cat {path}; ls"}, "version 1")["name"] == "workflow"
    assert lookup(turn, "Shell", {"command": f"echo {path}"}, "version 1") is None
    assert bundles.injected_skills("default", "trae", skill_root=root)(turn) == ["workflow"]
    before = Turn("t0", time.time() - 10_000, str(tmp_path))
    assert bundles.injected_skills("default", "trae", skill_root=root)(before) == []
