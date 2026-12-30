"""Line anchors come from package edits. Source labels reflect recorded evidence."""
import json

import pytest

from team_skills.candidates.repository import CandidateRepository
from team_skills.config import BundleLimits
from team_skills.evolution.change_review import candidate_review_groups, plan_change_groups, prepare_selection
from team_skills.library.bundle import bundle_tree_sha256, diff_skill_bundles
from team_skills.library.experience_index import sync_experience_index
from team_skills.library.repository import SkillLibraryRepository
from tests.support.app import H, _login, _pod
from tests.support.postgres import _run
from tests.support.skills import _skill_md

ENTRY = "SKILL.md"
NOTE = "references/experience/measurement.md"


def doc(text):
    return {ENTRY: _skill_md("demo", text)}


def span(data, lines):
    return b"\n".join(data.splitlines()[lines[0] - 1:lines[1]]).decode()


def test_identical_insertions_have_distinct_line_ranges_even_with_crlf():
    before = doc("Intro.\r\n\r\nEnd.")
    after = doc("Intro.\r\n\r\n- Check twice.\r\n- Check twice.\r\n\r\nEnd.")
    first, second = [g["fragments"][0] for g in candidate_review_groups({}, before, after)]
    assert first["candidate_lines"][1] + 1 == second["candidate_lines"][0]
    for fragment in (first, second):
        assert span(after[ENTRY], fragment["candidate_lines"]) == "- Check twice."
        assert "baseline_lines" not in fragment


def test_modified_and_removed_blocks_have_correct_baseline_and_candidate_positions():
    before = doc("Before.\n\nUnchanged.\n\nRemove this.\n\nEnding.")
    after = doc("New value.\n\nNew paragraph.\n\nUnchanged.\n\nEnding.")
    rows = candidate_review_groups({}, before, after)
    fragments = [f for r in rows for f in r["fragments"]]
    assert [f["status"] for f in fragments] == ["modified", "added", "deleted"]
    for f in fragments:
        side = "baseline_lines" if f["status"] == "deleted" else "candidate_lines"
        assert span((before if side == "baseline_lines" else after)[ENTRY], f[side]) == f["text"]
    assert span(before[ENTRY], fragments[0]["baseline_lines"]) == "Before."
    assert "candidate_lines" not in fragments[-1]


def test_note_uses_path_and_turn_without_leaking_another_notes_source():
    base = doc("Original.")
    sibling = "references/experience/other.md"
    bundle = sync_experience_index({
        **base, NOTE: b"# Compare\n\nCheck units.", sibling: b"# Review\n\nCheck time.",
    }, base)
    rows = [{"path": path, "sources": [{"session_id": sid, "turn": turn}]} for path, sid, turn in
            [(NOTE, "archive-x", 3), (sibling, "archive-y", 7)]]
    groups = candidate_review_groups({"experience_batch": {"sources": rows},
                                      "experience": {"sources": rows}, "session_ids": ["general"]}, base, bundle)
    assert len(groups) == 2
    for g in groups:
        [part] = g["fragments"]
        assert part["source_scope"] == "experience"
        assert part["sources"] == next(row["sources"] for row in rows if row["path"] == part["path"])
        assert part["path"] in bundle[ENTRY].decode().splitlines()[part["index_line"] - 1]


def test_revision_requires_unique_changed_line_and_does_not_claim_direct_authorship():
    base = doc("Summary unchanged.")
    added = "This requirement identifies the specific change."
    after = doc("Summary unchanged.\n\n" + added)
    event = {"kind": "revised", "revision": 4, "detail": {
        "report_source_ids": ["history-x", "history-y"],
        "previous_revision_changes": {"files": [{"path": ENTRY, "excerpt": ["+" + added]}]},
    }}
    [row] = candidate_review_groups({}, base, after, [event])
    [point] = row["fragments"]
    assert point["source_scope"] == "revision" and point["source_revision"] == 4
    assert point["sources"] == [{"session_id": "history-x"}, {"session_id": "history-y"}]
    ambiguous = doc("Summary unchanged.\n\n" + added + "\n\n" + added)
    for group in candidate_review_groups({}, base, ambiguous, [event]):
        assert "sources" not in group["fragments"][0]
    event["detail"]["change_selection"] = {"edited": []}
    assert "sources" not in candidate_review_groups({}, base, after, [event])[0]["fragments"][0]


@pytest.mark.asyncio
@pytest.mark.parametrize("mixed", [True, False])
async def test_planner_links_require_real_support_in_the_same_input_and_survive_selection(mixed):
    base = doc("First old.\n\nKeep this line.\n\nLast old.")
    bundle = doc("First revised.\n\nKeep this line.\n\nLast revised.")
    if mixed:
        bundle = sync_experience_index({**bundle, NOTE: b"# Measurement\n\nCheck totals."}, base)
    proposal = {"change_groups": [
        {"title": "First", "reason": "", "supporting_session_ids": ["verified"],
         "changes": [{"path": ENTRY, "excerpt": "First revised."}]},
        {"title": "Last", "reason": "", "supporting_session_ids": ["not-observed"],
         "changes": [{"path": ENTRY, "excerpt": "Last revised."}]},
    ]}
    manifest = await plan_change_groups(None, None, head={"name": "demo"}, base=base, bundle=bundle,
                                        proposal=proposal,
                                        claims=[{"supporting_session_ids": ["verified", "not-observed"]}],
                                        provenance=[{"session_id": "verified"}])
    detail = {"change_group_manifest": manifest}
    groups = candidate_review_groups(detail, base, bundle)
    assert groups[0]["fragments"][0]["source_scope"] == "point"
    assert groups[0]["fragments"][0]["sources"] == [{"session_id": "verified"}]
    assert "sources" not in groups[1]["fragments"][0]
    item = {"skill_name": "demo", "revision": 1, "tree_sha256": bundle_tree_sha256(bundle), "detail": detail}
    result, update = prepare_selection(item, base, bundle, [groups[0]["id"]], BundleLimits())
    [retained] = candidate_review_groups(update, base, result)
    assert retained["fragments"][0]["sources"] == [{"session_id": "verified"}]


@pytest.mark.postgres
def test_detail_resolves_tenant_titles_without_loading_archived_bodies(pg_env, tmp_path, monkeypatch):
    base = doc("Original.")
    bundle = sync_experience_index({**base, NOTE: b"# Measurement\n\nCheck totals."}, base)

    async def seed(conn):
        await conn.execute(
            f"INSERT INTO {pg_env.schema}.sessions "
            "(tenant_id,session_id,decision,business_time,content_hash,content_ref,meta) "
            "VALUES ('default','archive-a','valuable',clock_timestamp(),'hash','missing-body',$1::jsonb)",
            json.dumps({"title": "Reconcile totals", "ma_parent_session_id": "sesn-20260101000000-abc"}),
        )
        await SkillLibraryRepository(pg_env.tx).commit_bundle(
            conn, tenant_id="default", name="demo", bundle=base, mutation_id="init", limits=BundleLimits(),
        )
        return await CandidateRepository(pg_env.tx).create(
            conn, tenant_id="default", skill_name="demo", bundle=bundle, limits=BundleLimits(), base_version=1,
            detail={"bundle_diff": diff_skill_bundles(base, bundle), "experience_batch": {
                "sources": [{"path": NOTE, "sources": [{"session_id": "archive-a", "turn": 3}]}],
            }},
        )

    item = _run(pg_env, "default", seed)
    with _pod(pg_env, tmp_path, monkeypatch, pod="links") as client:
        _login(client, bootstrap=True)
        url = f"/api/skill-candidates/{item['candidate_id']}/detail?include_replay=false"
        response = client.get(url, headers=H)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["review_sessions"]["archive-a"]["title"] == "Reconcile totals"
        assert data["change_groups"][0]["fragments"][0]["sources"] == [{"session_id": "archive-a", "turn": 3}]
        assert "missing-body" not in response.text
        listing = client.get("/api/skill-candidates?compact=true", headers=H).json()["candidates"][0]
        assert "review_sessions" not in listing and "change_groups" not in listing
