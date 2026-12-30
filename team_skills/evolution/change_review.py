"""Build an auditable Candidate revision from an administrator's selection."""

import asyncio

from team_skills.candidates.change_selection import (
    compile_groups,
    experience_addition_groups,
    manifest_for,
    parts_for,
    projected_groups,
    resolve_groups,
)
from team_skills.candidates.point_context import bind_group_sources, link_sources
from team_skills.candidates.repository import CandidateStateError
from team_skills.candidates.review_points import review_plan
from team_skills.evolution.experience.notes import experience_title
from team_skills.library.bundle import diff_skill_bundles
from team_skills.library.publication_policy import (
    canonical_experience_path,
    changed_paths,
    experience_directory,
    experience_review_errors,
)
from team_skills.library.repository import SkillLibraryError, validate_bundle


async def plan_change_groups(conn, library, *, head, base, bundle, proposal, claims=(), provenance=()):
    declarations = (proposal or {}).get("change_groups")
    if not head or not declarations:
        return {}
    if base is None:
        base = await library.read_version_bundle(conn, head["name"], head["version"])
    # Promotions can transfer note attribution. Keep the existing automatic
    # partition for mixed packages, but retain verified point citations.
    manifest = {}
    if not any(map(experience_directory, changed_paths(base, bundle))):
        manifest = await asyncio.to_thread(compile_groups, base, bundle, declarations)
    return await asyncio.to_thread(bind_group_sources, manifest, declarations, claims, provenance, base, bundle)


def candidate_group_manifest(detail, baseline, candidate):
    manifest = detail.get("change_group_manifest")
    if manifest and resolve_groups(baseline, candidate, manifest)[0]:
        return manifest
    notes = (detail.get("experience_batch") or {}).get("sources") or []
    titles = {row["path"]: experience_title(candidate[row["path"]].decode("utf-8", errors="replace"))
              for row in notes if row.get("sources") and row["path"] in candidate and row["path"] not in baseline}
    return experience_addition_groups(baseline, candidate, titles) if titles else {}


def candidate_review_groups(detail, baseline, candidate, events=()):
    plan = review_plan(baseline, candidate, candidate_group_manifest(detail, baseline, candidate))
    return link_sources(plan.review(), plan, detail, events) if plan else []


def prepare_selection(item, baseline, candidate, selected_ids, limits, edits=None, rejection_reasons=None):
    detail = item["detail"]
    current_manifest = candidate_group_manifest(detail, baseline, candidate)
    plan = review_plan(baseline, candidate, current_manifest)
    if not plan:
        raise CandidateStateError("此候选的改动无法独立采纳，请重新加载候选")
    edits, rejection_reasons = edits or {}, rejection_reasons or {}
    known, chosen = {group["id"] for group in plan.groups}, set(selected_ids)
    if not chosen or not chosen <= known or len(chosen) != len(selected_ids):
        raise CandidateStateError("请选择当前候选中要保留的改动")
    if not rejection_reasons.keys() <= known - chosen:
        raise SkillLibraryError("只能为本次驳回的要点填写原因")
    selected = [group for group in plan.groups if group["id"] in chosen]
    excluded = [group for group in plan.groups if group["id"] not in chosen]
    bundle = validate_bundle(item["skill_name"], plan.compose(selected, edits), limits)
    plan.check_links(bundle)
    if bundle == candidate:
        raise CandidateStateError("请至少修改或驳回一项，全部采纳可直接验证原候选")
    # Existing pinned drafts may predate the root experience directory. Selecting
    # only SKILL.md points must not require a hidden move of those untouched files.
    # Publication still validates the complete diff against the published version.
    policy_base = baseline
    if detail.get("research_links") and changed_paths(candidate, bundle) == {"SKILL.md"}:
        policy_base = {**baseline, **{p: b for p, b in candidate.items() if canonical_experience_path(p) != p}}
    if errors := experience_review_errors(policy_base, bundle):
        raise SkillLibraryError("；".join(errors))
    diff = diff_skill_bundles(baseline, bundle)
    paths = changed_paths(baseline, bundle)
    if not paths:
        raise CandidateStateError("所选改动没有产生任何文件变化")
    reasons = {path: "；".join(group["reason"] for group in selected if path in group["paths"] and group["reason"])
               for path in paths}
    manifest = {}
    if not plan.automatic:
        # Preserve declared cross-file dependencies on later rounds of review.
        # Recompute keys from the actual edited bytes at the same baseline spans.
        by_span = {p.key[:3]: list(p.key) for values in parts_for(baseline, bundle).values() for p in values}
        remapped = [{**g, "parts": [by_span.get(tuple(k[:3]), k) for k in g["parts"]]} for g in selected]
        manifest = manifest_for(baseline, bundle, remapped)
        if not resolve_groups(baseline, bundle, manifest)[0]:
            manifest = compile_groups(baseline, bundle, [{
                "title": "关联改动", "reason": "重新编辑后需一起审阅",
                "changes": [{"path": p} for p in sorted(paths)],
            }])
    elif links := (detail.get("change_group_manifest") or {}).get("point_sources"):
        # Do not attach an earlier citation to a different, edited paragraph.
        keys = {part.key for g in selected for ident, _, part in plan.fragments(g) if ident not in edits}
        manifest = {**manifest_for(baseline, bundle, []),
                    "point_sources": [link for link in links if tuple(link["key"]) in keys]}
    edited = [g for g in selected if any(ident in edits for ident, _, _ in plan.fragments(g))]
    rejected = projected_groups(excluded)
    for group, row in zip(excluded, rejected, strict=True):
        if reason := rejection_reasons.get(row["id"], "").strip():
            row["rejection_reason"] = reason
            row["excerpt"] = "\n".join(
                (part.new or part.old or b"")[:1200].decode(errors="replace")
                for _, _, part in plan.fragments(group) if part.path.endswith(".md")
            )[:600]
    record = {"from_revision": item["revision"], "selected": projected_groups(selected),
              "excluded": rejected, "edited": projected_groups(edited), "source_tree_sha256": item["tree_sha256"]}
    update = {
        "change_group_manifest": manifest, "change_selection": record, "bundle_diff": diff, "static_validation": {},
        "edit_summary": {}, "replay_preparation": {},
        "file_changes": [{"path": path, "operation": "upsert" if path in bundle else "delete", "reason": reasons[path]}
                         for path in sorted(paths)],
    }
    if batch := detail.get("experience_batch"):
        # A rejected edit can restore a baseline note at the very same
        # path. Do not attribute the rejected evidence to the restored bytes.
        kept = set(bundle) - {p for g in excluded for p in g["paths"] if experience_directory(p)}
        batch = {**batch, "sources": [row for row in batch.get("sources", []) if row["path"] in kept],
                 "incorporated": {key: path for key, path in batch.get("incorporated", {}).items() if path in kept}}
        if "topic_paths" in batch:
            batch["topic_paths"] = [path for path in batch["topic_paths"] if path in kept]
        update.update(experience_batch=batch, experience={"sources": batch["sources"]})
        notes_only = all(experience_directory(part.path) for g in selected for _, _, part in plan.fragments(g))
        if notes_only:
            update["session_ids"] = sorted({ref["session_id"] for row in batch["sources"] if row["path"] in paths
                                            for ref in row["sources"]})
    return bundle, update
