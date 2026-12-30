"""Review pending changes independently, including archives without declarations."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from team_skills.candidates.change_selection import compile_groups
from team_skills.candidates.repository import CandidateRepository, CandidateStateError
from team_skills.config import BundleLimits
from team_skills.evolution.change_review import candidate_review_groups, prepare_selection
from team_skills.evolution.experience.distillation import distill
from team_skills.library.bundle import bundle_tree_sha256
from team_skills.library.experience_index import sync_experience_index
from team_skills.library.repository import SkillLibraryError, SkillLibraryRepository
from tests.support.app import H, _login, _pod
from tests.support.postgres import _run
from tests.support.skills import _skill_md

ENTRY = "SKILL.md"
NOTE = "experience/quality.md"
EXTRA = "experience/scope.md"


def prepare(base, candidate, ids, *, edits=None, reasons=None, detail=None):
    item = {"skill_name": "demo", "revision": 7, "tree_sha256": bundle_tree_sha256(candidate), "detail": detail or {}}
    return prepare_selection(item, base, candidate, ids, BundleLimits(), edits, reasons)


def test_points_preserve_insertion_order_duplicates_and_reject_unselected_edits():
    base = {ENTRY: _skill_md("demo", "Intro.\n\nEnd.")}
    proposed = {ENTRY: _skill_md("demo", "Intro.\n\n- Compare.\n- Compare.\n- Omit.\n\nEnd.")}
    first, second, last = candidate_review_groups({}, base, proposed)
    assert first["id"] != second["id"]
    edited = {second["fragments"][0]["id"]: "- List exceptions."}
    ids = [second["id"], first["id"]]
    result, update = prepare(base, proposed, ids, edits=edited, reasons={last["id"]: "Test output only"})
    assert result[ENTRY] == _skill_md("demo", "Intro.\n\n- Compare.\n- List exceptions.\nEnd.")
    assert update["change_selection"]["excluded"][0]["rejection_reason"] == "Test output only"
    assert update["change_selection"]["edited"][0]["id"] == second["id"]
    with pytest.raises(SkillLibraryError):
        prepare(base, proposed, [first["id"]], edits=edited)
    with pytest.raises(SkillLibraryError):
        prepare(base, proposed, ids, reasons={first["id"]: "Kept item"})
    with pytest.raises(CandidateStateError):
        prepare(base, proposed, [])
    with pytest.raises(CandidateStateError):
        prepare(base, proposed, ["unknown"])


def test_edit_a_single_markdown_change_reject_credential_or_package_edits():
    base = {ENTRY: _skill_md("demo", "Before.")}
    candidate = {ENTRY: _skill_md("demo", "After."), "process.py": b"print(123)"}
    [group] = candidate_review_groups({}, base, candidate)
    text, code = group["fragments"]
    assert text["text"].strip() == "After." and "text" not in code
    ids = [group["id"]]
    result, update = prepare(base, candidate, ids, edits={text["id"]: "Reviewed."})
    assert result["process.py"] == candidate["process.py"]
    assert b"Reviewed." in result[ENTRY]
    assert update["change_selection"]["edited"]
    for edits in [{code["id"]: "code"}, {text["id"]: " "}, {text["id"]: "password=abcdefghijklmn"}]:
        with pytest.raises(SkillLibraryError):
            prepare(base, candidate, ids, edits=edits)


def test_point_title_highlights_the_new_instruction():
    before = {ENTRY: _skill_md("demo", "先看原始资料。")}
    after = {ENTRY: _skill_md("demo", "先看原始资料。对照汇总值和明细。")}
    [row] = candidate_review_groups({}, before, after)
    assert row["title"] == "对照汇总值和明细"


def test_grouped_links_and_code_fences_are_not_split():
    base = {ENTRY: _skill_md("demo", "Start.\n\nEnd.")}
    proposed = {ENTRY: _skill_md("demo", "Start.\n\n```txt\n- one\n- two\n```\n\nEnd.")}
    [group] = candidate_review_groups({}, base, proposed)
    assert "- one\n- two" in group["fragments"][0]["text"]
    linked = sync_experience_index({
        **base, NOTE: b"# Quality\n\nUse [Scope](scope.md).", EXTRA: b"# Scope\n\nOnly blueprints.",
    }, base)
    [group] = candidate_review_groups({}, base, linked)
    assert {NOTE, EXTRA} <= set(group["paths"])


def test_new_candidate_keeps_frontmatter_and_deletion_rolls_back_original():
    created = {ENTRY: _skill_md("demo", "Start.\n\nCheck.\n\nFinish.")}
    groups = candidate_review_groups({}, {}, created)
    assert len(groups) == 3
    result, _ = prepare({}, created, [groups[0]["id"], groups[2]["id"]])
    assert result[ENTRY] == _skill_md("demo", "Start.\n\nFinish.")
    after = {ENTRY: _skill_md("demo", "Start.\n\nFinish.\n\nMore.")}
    groups = candidate_review_groups({}, created, after)
    added = [g["id"] for g in groups if g["fragments"][0]["status"] == "added"]
    result, _ = prepare(created, after, added)
    assert b"Check." in result[ENTRY] and b"More." in result[ENTRY]
    deleted = next(g for g in groups if g["fragments"][0]["status"] == "deleted")
    result, _ = prepare(created, after, [deleted["id"]], edits={deleted["fragments"][0]["id"]: "Check dates."})
    assert result[ENTRY] == _skill_md("demo", "Start.\n\nCheck dates.\n\nFinish.")


def test_declared_dependency_takes_precedence_and_preserves_untouched_bytes():
    original = {ENTRY: _skill_md("demo", "Before.\r\n\r\nHeader.\r\n\r\nEnd.")}
    proposed = {ENTRY: _skill_md("demo", "Changed.\r\n\r\nHeader.\r\n\r\nAnother."),
                "helper.py": b"print('sample')\n"}
    manifest = compile_groups(original, proposed, [
        {"title": "One", "reason": "Shared", "changes": [{"path": ENTRY, "excerpt": "Changed"},
                                                          {"path": "helper.py"}]},
        {"title": "Two", "reason": "", "changes": [{"path": ENTRY, "excerpt": "Another"}]},
    ])
    detail = {"change_group_manifest": manifest}
    group, other = candidate_review_groups(detail, original, proposed)
    assert group["title"] == "One" and other["title"] == "Two"
    result, _ = prepare(original, proposed, [group["id"]], edits={group["fragments"][0]["id"]: "Revised."},
                        detail=detail)
    assert result == {ENTRY: original[ENTRY].replace(b"Before.", b"Revised."), "helper.py": proposed["helper.py"]}


@pytest.mark.postgres
def test_point_review_uses_revision_preview_and_feedback_without_rejecting_package(pg_env, tmp_path, monkeypatch):
    tenant = "default"
    repo, library = CandidateRepository(pg_env.tx), SkillLibraryRepository(pg_env.tx)
    base = {ENTRY: _skill_md("demo", "Original.")}
    proposed = sync_experience_index({
        ENTRY: _skill_md("demo", "Revised."), NOTE: b"# Quality\n\nWhen to use: Spreadsheets\n\nCompare cells.",
        EXTRA: b"# Scope\n\nUse an exact length.",
    }, base)
    sources = [{"path": path, "sources": [{"session_id": sid, "turn": 1}]} for path, sid in
               [(NOTE, "valid"), (EXTRA, "discard")]]
    detail = {"session_ids": ["primary"],
              "experience_batch": {"sources": sources, "incorporated": {"keep": NOTE, "drop": EXTRA}}}

    async def seed(conn):
        await library.commit_bundle(conn, tenant_id=tenant, name="demo", bundle=base,
                                    mutation_id="init", limits=BundleLimits())
        return await repo.create(conn, tenant_id=tenant, skill_name="demo", bundle=proposed,
                                 limits=BundleLimits(), base_version=1, detail=detail)

    item = _run(pg_env, tenant, seed)
    url = f"/api/skill-candidates/{item['candidate_id']}"
    with _pod(pg_env, tmp_path, monkeypatch, pod="points") as client:
        _login(client, bootstrap=True)
        changes = client.get(url + "/detail?include_replay=false", headers=H).json()["change_groups"]
        kept = next(g for g in changes if g["paths"] == [ENTRY])
        edited = next(g for g in changes if NOTE in g["paths"])
        rejected = next(g for g in changes if EXTRA in g["paths"])
        key = edited["fragments"][0]["id"]
        request = {"candidate_revision": 1, "selected_change_ids": [kept["id"], edited["id"]],
                   "rejection_reasons": {rejected["id"]: "A one-off requirement."},
                   "edits": {key: "# Quality\n\nWhen to use: Ledgers\n\nMatch entries first."}}
        for bad in [{"edits": []}, {"edits": {"unknown": "text"}}, {"rejection_reasons": {kept["id"]: "oops"}},
                    {"edits": {key: " "}}, {"rejection_reasons": {rejected["id"]: "x" * 2001}}]:
            assert client.post(url + "/changes/preview", headers=H, json={**request, **bad}).status_code == 400
        preview = client.post(url + "/changes/preview", headers=H, json=request)
        assert preview.status_code == 200, preview.text
        assert _run(pg_env, tenant, lambda c: repo.read_bundle(c, item["candidate_id"])) == proposed
        body = {**request, "preview_tree_sha256": preview.json()["bundle_diff"]["after_tree_sha256"]}
        stale = client.put(url + "/changes", headers=H, json={**body, "edits": {key: "Changed after preview"}})
        assert stale.status_code == 409
        applied = client.put(url + "/changes", headers=H, json=body)
        assert applied.status_code == 200, applied.text
        assert client.put(url + "/changes", headers=H, json=body).status_code == 409
        updated = client.get(url + "/detail", headers=H).json()
        assert updated["review_status"] == "open" and updated["candidate_revision"] == 2
        assert updated["session_ids"] == ["primary"]
        assert updated["experience_batch"]["sources"] == sources[:1]
        assert updated["experience_batch"]["incorporated"] == {"keep": NOTE}
        assert "Ledgers" in updated["candidate_skill_md"] and EXTRA not in updated["candidate_skill_md"]
        assert "Revised." in updated["candidate_skill_md"] and not updated["evaluation"]
        assert updated["change_selections"][0]["edited"][0]["id"] == edited["id"]
        assert _run(pg_env, tenant, lambda c: library.read_current_bundle(c, "demo"))[1] == base
        [feedback] = _run(pg_env, tenant, lambda c: repo.recent_rejections(c, "demo"))
        assert feedback["scope"] == "change" and feedback["rejection"]["reason"] == "A one-off requirement."
        assert "Scope" in feedback["diff"] and "Quality" not in feedback["diff"]


@pytest.mark.asyncio
async def test_point_feedback_is_context_only_for_experience_learning():
    client = SimpleNamespace(chat=AsyncMock(return_value='{"notes":[]}'))
    feedback = [{"scope": "change", "rejection": {"reason": "Only used in a trial"}}]
    await distill(client, name="demo", sessions=[{"session_id": "a", "turns": [
        {"prompt_text": "Write an abstract", "response_text": "The material emphasizes scope."},
    ]}], published={ENTRY: b"# Demo"}, rejected_points=feedback)
    assert '"rejected_points"' in client.chat.await_args.args[0][1]["content"]


def test_rejected_note_cannot_be_reintroduced_as_a_broken_link_or_keep_its_evidence():
    base = {ENTRY: _skill_md("demo", "Original.")}
    proposal = sync_experience_index({
        ENTRY: _skill_md("demo", "Revised."), NOTE: b"# Quality\n\nCheck records.",
    }, base)
    groups = candidate_review_groups({}, base, proposal)
    body = next(g for g in groups if g["paths"] == [ENTRY])
    fragment = body["fragments"][0]["id"]
    with pytest.raises(SkillLibraryError, match="未保留"):
        prepare(base, proposal, [body["id"]], edits={fragment: "Read [checks](" + NOTE + ")."})
    result, update = prepare(base, proposal, [body["id"]], detail={
        "session_ids": ["direct"],
        "experience_batch": {"sources": [{"path": NOTE, "sources": [{"session_id": "removed", "turn": 1}]}]},
    })
    assert result == {ENTRY: _skill_md("demo", "Revised.")}
    assert update.get("session_ids", ["direct"]) == ["direct"] and update["experience"]["sources"] == []


def test_split_inside_an_unchanged_list_does_not_offer_the_blank_separator_for_review():
    base = {ENTRY: _skill_md("demo", "## Draft\n\n- Keep.\n\n## End\n\nClose.")}
    candidate = {ENTRY: _skill_md("demo", "## Draft\n\n- Keep.\n- First.\n- Second.\n\n## End\n\nClose.")}
    groups = candidate_review_groups({}, base, candidate)
    assert [g["title"] for g in groups] == ["First.", "Second."]
    assert sum("text" in f for g in groups for f in g["fragments"]) == 2


def test_research_in_legacy_indexed_candidate_preserves_each_prior_note_and_can_be_rejected():
    from team_skills.candidates.research_edits import insert_edits, link_review_points, reconcile
    from team_skills.library.experience_index import HEADING

    old, new = "references/experience/old.md", "references/experience/new.md"
    index = f"{HEADING}\n\n- [{old}]({old})　适用场景：初版\n"
    base = {ENTRY: _skill_md("demo", "Intro.\n\n" + index), old: b"# Existing"}
    pending = {**base, ENTRY: _skill_md("demo", "Intro.\n\n" + index + f"- [{new}]({new})　适用场景：修订\n"),
               new: b"# Added"}
    edits = [{"title": "对照", "text": "在同一视角下比较前后结果。", "ids": [1, 2]}]
    files, links = insert_edits(pending, [{}, {}], report_id="research:one", session_ids=["s1"], edits=edits)
    detail = reconcile({"research_links": links}, files)
    groups = link_review_points(candidate_review_groups(detail, base, files), detail)
    changes = [g for g in groups if g.get("research")]
    assert len(changes) == 1 and changes[0]["research"][0]["ids"] == [1, 2]
    assert changes[0]["fragments"][0]["sources"] == [{"session_id": "s1"}]
    original, _ = prepare(base, files, [g["id"] for g in groups if not g.get("research")], detail=detail)
    assert original == pending
    assert not reconcile({}, original, detail)["research_summary"]
