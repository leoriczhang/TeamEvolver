"""Only the root experience directory is operational; aliases are input formats."""
import pytest

from team_skills.candidates.experience_layout import normalize_candidate
from team_skills.config import BundleLimits
from team_skills.evolution.experience.notes import normalize_experience_paths
from team_skills.evolution.experience.staging import add_notes, experience_batch
from team_skills.library.bundle import encode_bundle_payload
from team_skills.library.publication_policy import experience_only, experience_path, has_experience_entry
from team_skills.library.repository import SkillLibraryError
from tests.support.skills import _skill_md


@pytest.mark.parametrize("prefix", ["References/Experience/", "reference/experience/", "EXPERIENCE/"])
def test_relocate_before_staging_and_resolve_relative_links(prefix):
    path = prefix + "notes/核验 要点.md"
    new = "experience/notes/核验 要点.md"
    entry = _skill_md("demo", f"Optional: [check]({prefix}notes/核验%20要点.md#verify)")
    up = "../" * (path.count("/"))
    source = {
        "SKILL.md": entry,
        "references/check.md": f"[check](../{prefix}notes/核验%20要点.md#verify)".encode(),
        "assets/source.csv": b"source",
        path: f"# Verify\n[asset]({up}assets/source.csv)\n[remote](https://example.org/{prefix}notes/test.md)".encode(),
    }
    final, renamed = normalize_experience_paths(source)
    assert renamed == {path: new}
    assert final["SKILL.md"] == entry.replace(prefix.encode(), b"experience/")
    assert final["references/check.md"] == "[check](../experience/notes/核验%20要点.md#verify)".encode()
    assert b"[asset](../../assets/source.csv)" in final[new]
    assert f"https://example.org/{prefix}notes/test.md".encode() in final[new]
    assert normalize_experience_paths(final) == (final, {})
    assert experience_path(new) and not experience_path(path)
    assert has_experience_entry(final) and not experience_only(source, final)


def test_same_target_different_bytes_is_not_silently_overwritten():
    files = {"SKILL.md": _skill_md("demo"), "experience/tip.md": b"# New",
             "references/experience/tip.md": b"# Old"}
    with pytest.raises(SkillLibraryError, match="Conflicting experience paths"):
        normalize_candidate("demo", files, BundleLimits(), None)
    assert files["experience/tip.md"] == b"# New"


def test_new_candidate_rebuilds_live_paths_but_never_rewrites_published_snapshot():
    path, new = "references/experience/Tip.md", "experience/Tip.md"
    source = {"session_id": "example", "turn": 2}
    base = {"SKILL.md": _skill_md("demo", "Optional: references/experience/")}
    files = {**base, path: b"# Tip\n\nCheck scope."}
    refs = [{"path": path, "sources": [source]}]
    detail = {"baseline_bundle": encode_bundle_payload(base), "experience": {"sources": refs},
              "experience_batch": {"sources": refs, "topic_paths": [path], "incorporated": {"note": path}}}
    clean, update = normalize_candidate("demo", files, BundleLimits(), detail, base_version=1)
    assert set(clean) == {"SKILL.md", new} and b"references/" not in clean["SKILL.md"]
    assert update["baseline_bundle"] == detail["baseline_bundle"]
    assert update["experience"]["sources"] == [{"path": new, "sources": [source]}]
    assert update["experience_batch"]["topic_paths"] == [new]
    assert update["experience_batch"]["incorporated"] == {"note": new}
    assert {row["path"] for row in update["bundle_diff"]["files"]} == {"SKILL.md", new}
    assert refs[0]["path"] == path
    assert normalize_candidate("demo", clean, BundleLimits(), update) == (clean, update)


def test_automatic_addition_moves_old_notes_preserving_both_source_sets():
    old = "references/experience/Old.md"
    base = {"SKILL.md": _skill_md("demo", "Optional: references/experience/"), old: b"# Old\nCheck one."}
    note = {"path": "reference/experience/New.md", "markdown": "# New\nCheck two.",
            "sources": [{"session_id": "b", "turn": 1}]}
    bundle, adds, _ = add_notes(base, [note], BundleLimits())
    assert set(bundle) == {"SKILL.md", "experience/Old.md", "experience/New.md"}
    assert b"references/experience" not in bundle["SKILL.md"]
    prior = {"sources": [{"path": old, "sources": [{"session_id": "a", "turn": 1}]}]}
    batch = experience_batch(None, base, bundle, adds, prior)
    assert {row["path"]: row["sources"][0]["session_id"] for row in batch["sources"]} == {
        "experience/Old.md": "a", "experience/New.md": "b",
    }


def test_normalization_does_not_rewrite_remote_examples_or_other_directories():
    text = ("Optional: reference/experience/\n"
            "https://example.org/?path=reference/experience/tip.md\n"
            "[unrelated](other/references/experience/tip.md)\n"
            "[template](references/templates/tip.md)\n")
    bundle, _ = normalize_experience_paths({"SKILL.md": text.encode(), "references/templates/tip.md": b"# Keep"})
    assert bundle["SKILL.md"].decode() == text.replace("Optional: reference/", "Optional: ")
    assert bundle["references/templates/tip.md"] == b"# Keep"
    assert not has_experience_entry({"SKILL.md": b"Optional: other/experience/"})


@pytest.mark.postgres
def test_candidate_ingest_and_revision_normalize_paths_before_the_review_freezes(pg_env):
    from team_skills.candidates.repository import CandidateRepository
    from tests.support.postgres import _run

    async def run(conn):
        repo = CandidateRepository(pg_env.tx)
        raw = {"SKILL.md": _skill_md("demo", "Optional: [tip](reference/experience/test.md)"),
               "reference/experience/test.md": b"# Test"}
        item = await repo.create(conn, tenant_id="default", skill_name="demo", bundle=raw, limits=BundleLimits())
        files = await repo.read_bundle(conn, item["candidate_id"])
        assert set(files) == {"SKILL.md", "experience/test.md"}
        assert b"(experience/test.md)" in files["SKILL.md"]
        raw["reference/experience/test.md"] = b"# Updated"
        updated = await repo.revise_content(conn, tenant_id="default", candidate_id=item["candidate_id"],
                                            bundle=raw, actor="reviewer", limits=BundleLimits(), expected_revision=1)
        assert updated["revision"] == 2 and updated["status"] == "open"
        assert (await repo.read_bundle(conn, item["candidate_id"]))["experience/test.md"] == b"# Updated"

    _run(pg_env, "default", run)


def test_encoded_note_keeps_clickable_index_and_turn_when_the_directory_moves():
    from team_skills.evolution.change_review import candidate_review_groups
    from team_skills.library.experience_index import sync_experience_index

    base = {"SKILL.md": _skill_md("demo", "Compare records.")}
    path = "experience/明细 (对照).md"
    note = "# 核对明细\n\n适用情形：比较两列。".encode()
    expected = sync_experience_index({**base, path: note}, base)
    legacy = {p.replace("experience/", "references/experience/"):
              data.replace(b"experience/", b"references/experience/") for p, data in expected.items()}
    detail = {"experience_batch": {"sources": [
        {"path": "references/" + path, "sources": [{"session_id": "a", "turn": 2}]},
    ]}}
    moved, update = normalize_candidate("demo", legacy, BundleLimits(), detail)
    assert moved == expected
    [point] = candidate_review_groups(update, base, moved)
    [fragment] = point["fragments"]
    assert fragment["path"] == path and fragment["index_line"] > 0
    assert fragment["sources"] == [{"session_id": "a", "turn": 2}]


def test_directory_only_change_does_not_take_credit_for_the_original_revision():
    from team_skills.evolution.change_review import candidate_review_groups

    earlier = "Consult `references/experience/` for specific guidance. " + "details " * 60
    current = earlier.replace("references/", "")
    events = [{"kind": "revised", "revision": revision, "detail": {
        "layout_only": moved, "report_source_ids": [sid],
        "previous_revision_changes": {"files": [{"path": "SKILL.md", "excerpt": ["+" + text[:299]]}]},
    }} for revision, sid, text, moved in [(3, "original", earlier, False), (6, "other", current, True)]]
    [group] = candidate_review_groups({}, {"SKILL.md": _skill_md("demo", "Before.")},
                                      {"SKILL.md": _skill_md("demo", current)}, events)
    [part] = group["fragments"]
    assert part["source_revision"] == 3
    assert part["sources"] == [{"session_id": "original"}]


def test_layout_only_revision_does_not_change_the_content_author():
    from team_skills.evolution.publication_records import content_origin

    actor = {"kind": "revised", "actor": "admin", "detail": {"layout_only": True}}
    assert content_origin({"detail": {}}, [actor]) == "te_original"
    assert content_origin({"detail": {}}, [actor, {**actor, "detail": {}}]) == "human_revised"
