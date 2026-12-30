"""Normalize experience inputs before freezing a Candidate, never its published baseline."""
from __future__ import annotations

from team_skills.library.bundle import bundle_tree_sha256, decode_bundle_payload, diff_skill_bundles
from team_skills.library.publication_policy import canonical_experience_path
from team_skills.library.repository import SkillLibraryError, validate_bundle


def normalize_candidate(name, files, limits, detail, *, previous=None, base_version=0):
    from team_skills.evolution.experience.notes import normalize_experience_paths

    clean = validate_bundle(name, files, limits)
    try:
        normalized, renamed = normalize_experience_paths(clean)
    except ValueError as exc:
        raise SkillLibraryError(str(exc)) from exc
    if clean == normalized:
        return clean, detail

    normalized = validate_bundle(name, normalized, limits)
    stored = {**(previous or {}), **(detail or {})}
    update = dict(detail or {})
    if previous is not None:
        update["_layout_input_tree"] = bundle_tree_sha256(clean)

    def moved(path):
        return renamed.get(path, canonical_experience_path(path))

    for key in ("experience_batch", "experience"):
        record = stored.get(key)
        if not record:
            continue
        record = dict(record)
        if "sources" in record:
            grouped = {}
            for entry in record["sources"]:
                path = moved(entry["path"])
                dest = grouped.setdefault(path, {**entry, "path": path, "sources": []})
                dest["sources"].extend(s for s in entry["sources"] if s not in dest["sources"])
            record["sources"] = list(grouped.values())
        if "topic_paths" in record:
            record["topic_paths"] = list(dict.fromkeys(map(moved, record["topic_paths"])))
        if "incorporated" in record:
            record["incorporated"] = {k: moved(path) for k, path in record["incorporated"].items()}
        update[key] = record
    if stored.get("file_changes"):
        update["file_changes"] = [
            {**row, "path": moved(row["path"])} if row.get("path") and row.get("operation") != "delete" else row
            for row in stored["file_changes"]
        ]
    baseline = stored.get("baseline_bundle")
    if baseline or not base_version:
        update["bundle_diff"] = diff_skill_bundles(decode_bundle_payload(baseline) if baseline else {}, normalized)
    else:
        # Request-time projection can load the original version from the library.
        update["bundle_diff"] = {}
    update.update(static_validation={}, replay_preparation={}, change_group_manifest={})
    return normalized, update
