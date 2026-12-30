"""Read-only locations and provenance for the exact reviewed Candidate revision."""
from __future__ import annotations

from collections import defaultdict

from team_skills.candidates.change_selection import MAX_GROUPS, MAX_PARTS, manifest_for
from team_skills.library.experience_index import experience_link_target
from team_skills.library.experience_paths import normalize_pointers

ENTRY = "SKILL.md"


def _span(lines, start, value):
    """Return inclusive, one-based, non-padding lines only after a byte comparison."""
    if not value or not value.strip():
        return None
    block = value.splitlines()
    lo, hi = 0, len(block)
    while lo < hi and not block[lo].strip():
        lo += 1
    while hi > lo and not block[hi - 1].strip():
        hi -= 1
    if lo == hi or lines[start + lo:start + hi] != block[lo:hi]:
        return None
    return [start + lo + 1, start + hi]


def fragment_locations(plan):
    """Follow recompose's stable document order, including equal-position inserts."""
    before = plan.base.get(ENTRY, b"").splitlines()
    after = plan.candidate[ENTRY].splitlines()
    locations, delta = {}, 0
    for key, part in plan.parts.items():
        if part.path != ENTRY:
            if plan.indexed:
                marker = ("- [`" + experience_link_target(part.path) + "`]").encode()
                line = next((i for i, text in enumerate(after, 1) if text.startswith(marker)), None)
                if line:
                    locations[key] = {"index_line": line}
            continue
        start = part.start or 0
        spans = {}
        if old := _span(before, start, part.old):
            spans["baseline_lines"] = old
        if new := _span(after, start + delta, part.new):
            spans["candidate_lines"] = new
        locations[key] = spans
        delta += len((part.new or b"").splitlines()) - len((part.old or b"").splitlines())
    return locations


def _source_ids(values):
    return dict.fromkeys(s for s in values or () if isinstance(s, str) and s.strip())


def _refs(rows):
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        sid, turn = row.get("session_id"), row.get("turn")
        if not isinstance(sid, str) or not sid.strip():
            continue
        if type(turn) is not int or turn <= 0:
            turn = None
        result[sid, turn] = {"session_id": sid, **({"turn": turn} if turn else {})}
    return list(result.values())


def bind_group_sources(manifest, declarations, claims, provenance, base, bundle):
    """A generated point may cite only observed Sessions also cited by a team claim."""
    if not isinstance(declarations, list) or len(declarations) > MAX_GROUPS:
        return manifest
    observed = {row.get("session_id") for row in provenance if isinstance(row, dict)}
    supported = {sid for claim in claims if isinstance(claim, dict)
                 for sid in _source_ids(claim.get("supporting_session_ids"))} & observed
    checked = {}
    for i, declaration in enumerate(declarations):
        ids = declaration.get("supporting_session_ids") if isinstance(declaration, dict) else None
        if isinstance(ids, list) and ids and all(isinstance(s, str) and s in supported for s in ids):
            checked[i] = list(dict.fromkeys(ids))
    if manifest:
        for i, ids in checked.items():
            manifest["groups"][i]["supporting_session_ids"] = ids
        return manifest
    if not checked:
        return {}

    # A mixed package may not have a complete partition. An explicit,
    # unambiguous excerpt can still identify a single actual changed block.
    from team_skills.candidates.review_points import review_plan
    plan = review_plan(base, bundle, {})
    if not plan:
        return {}
    links = {}
    for i, ids in checked.items():
        selectors = declarations[i].get("changes")
        if not isinstance(selectors, list) or len(selectors) > MAX_PARTS:
            continue
        for selector in selectors:
            if not isinstance(selector, dict) or selector.get("path") != ENTRY:
                continue
            quote = selector.get("excerpt")
            if not isinstance(quote, str) or not quote.strip() or len(quote) > 1000:
                continue
            needle = quote.strip().replace("\r\n", "\n").encode("utf-8", errors="replace")
            matches = [p for p in plan.parts.values() if p.path == ENTRY and
                       ((needle in (p.old or b"").replace(b"\r\n", b"\n")) !=
                        (needle in (p.new or b"").replace(b"\r\n", b"\n")))]
            if len(matches) == 1:
                links.setdefault(matches[0].key, {}).update(dict.fromkeys(ids))
    if not links:
        return {}
    return {**manifest_for(base, bundle, []),
            "point_sources": [{"key": list(key), "ids": list(ids)} for key, ids in links.items()]}


def _revision_sources(plan, events):
    """Find related revisions by unique *changed* lines, never by point title or ordinal.

    Events record a bounded diff and the Sessions of the entire revision. Even
    a unique match is only revision-level evidence, never a point citation.
    """
    lines = defaultdict(set)
    for key, part in plan.parts.items():
        if part.path != ENTRY:
            continue
        old = set((part.old or b"").decode(errors="replace").splitlines())
        for line in (part.new or b"").decode(errors="replace").splitlines():
            if line not in old and len(line.strip()) >= 12:
                lines["+" + line[:299]].add(key)
    related = {}
    for event in events:
        detail = event.get("detail") or {}
        if (event.get("kind") not in {"created", "revised"}
                or detail.get("change_selection") or detail.get("layout_only")):
            continue
        changes = detail.get("prompt_changes" if event["kind"] == "created" else "previous_revision_changes")
        if not changes or not detail.get("report_source_ids"):
            continue
        for file in changes.get("files", []):
            if file.get("path") != ENTRY:
                continue
            for excerpt in file.get("excerpt") or ():
                if not isinstance(excerpt, str) or not excerpt.startswith("+"):
                    continue
                normalized = normalize_pointers(excerpt)
                keys = lines.get(normalized, set())
                # A stored excerpt is capped at 300 characters *before*
                # shortening directory names. Require a unique exact prefix.
                if normalized != excerpt and len(excerpt) == 300 and len(normalized) >= 13:
                    keys = {key for text, owners in lines.items() if text.startswith(normalized) for key in owners}
                if len(keys) == 1:
                    key = next(iter(keys))
                    related[key] = (event["revision"], detail["report_source_ids"])
    return related


def link_sources(rows, plan, detail, events):
    notes = defaultdict(list)
    for data in (detail.get("experience_batch"), detail.get("experience")):
        for record in (data or {}).get("sources", []):
            if isinstance(record, dict) and isinstance(record.get("path"), str):
                notes[record["path"]].extend(record.get("sources") or [])
    revisions = _revision_sources(plan, events)
    links = {tuple(v["key"]): v["ids"] for v in
             (detail.get("change_group_manifest") or {}).get("point_sources", [])}
    for row, group in zip(rows, plan.groups, strict=True):
        parts = {ident: (key, part) for ident, key, part in plan.fragments(group)}
        for fragment in row["fragments"]:
            key, part = parts[fragment["id"]]
            if refs := _refs(notes.get(part.path, ())):
                fragment.update(source_scope="experience", sources=refs)
            elif ids := _source_ids(group.get("supporting_session_ids") or links.get(part.key)):
                fragment.update(source_scope="point", sources=[{"session_id": sid} for sid in ids])
            elif key in revisions:
                rev, ids = revisions[key]
                fragment.update(source_scope="revision", source_revision=rev,
                                sources=[{"session_id": sid} for sid in _source_ids(ids)])
    return rows


def review_session_ids(groups, detail):
    ids = _source_ids(ref["session_id"] for group in groups for fragment in group["fragments"]
                      for ref in fragment.get("sources", ()))
    ids.update(_source_ids(detail.get("session_ids")))
    ids.update(_source_ids(s.get("session_id") for s in detail.get("execution_provenance", []) if isinstance(s, dict)))
    return list(ids)
