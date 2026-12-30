"""Derive reviewable Markdown points without trusting a browser-supplied patch."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from team_skills.candidates.change_selection import (
    MAX_GROUPS,
    MAX_PARTS,
    Part,
    projected_groups,
    recompose,
    resolve_groups,
)
from team_skills.candidates.point_context import fragment_locations
from team_skills.library.bundle import diff_skill_bundles
from team_skills.library.experience_index import HEADING, experience_link_target, sync_experience_index
from team_skills.library.experience_paths import relocate_links
from team_skills.library.publication_policy import (
    canonical_experience_path,
    changed_paths,
    experience_path,
    safe_experience_markdown,
)
from team_skills.library.repository import SkillLibraryError

ENTRY = "SKILL.md"
_MAX_TEXT = 128_000
_HEADER = re.compile(rb"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
_SECTION = re.compile(rb"(?m)^" + re.escape(HEADING.encode()) + rb"[ \t]*\r?$")
_LIST = re.compile(rb"^(?:[-+*]|\d+[.)])[ \t]+")
_HEADING = re.compile(rb"^#{1,6}[ \t]+")
_FENCE = re.compile(rb"^ {0,3}(`{3,}|~{3,})")


def _blocks(lines):
    """Split at paragraphs and top-level items, keeping code and tables intact."""
    starts = []
    fence = b""
    for i, line in enumerate(lines):
        if fence:
            if line.strip().rstrip(fence[:1]) == b"" and line.strip().startswith(fence):
                fence = b""
            continue
        opening = _FENCE.match(line)
        if opening:
            fence = opening[1]
        if not line.strip():
            continue
        if not starts:
            starts.append(0)
        elif _HEADING.match(line) or (not line.startswith((b" ", b"\t"))
                                     and (not lines[i - 1].strip() or _LIST.match(line) or opening)):
            starts.append(i)
    return starts + [len(lines)] if starts else ([0, len(lines)] if lines else [0])


def _units(lines):
    positions = _blocks(lines)
    return [(a, b, b"".join(lines[a:b])) for a, b in zip(positions, positions[1:])]


def _anchor(unit):
    # Stable labels let one paragraph change while unrelated additions sit
    # immediately next to it. Do not use blank lines as alignment anchors.
    body = unit[2].strip()
    if _HEADING.match(body):
        return body.splitlines()[0]
    if len(body) >= 26 and not _FENCE.match(body):
        return body[:24]
    return body


def _entry_parts(before, after):
    """Line offsets always address the frozen baseline, including repeated insertions."""
    old, new = _HEADER.match(before), _HEADER.match(after)
    if not old or not new or max(len(before), len(after)) > _MAX_TEXT:
        yield Part(ENTRY, None, None, before, after)
        return
    offset = len(old[0].splitlines())
    if old[0] != new[0]:
        yield Part(ENTRY, 0, offset, old[0], new[0])
    left, right = before[old.end():].splitlines(True), after[new.end():].splitlines(True)
    if max(len(left), len(right)) > 2000:
        yield Part(ENTRY, offset, offset + len(left), b"".join(left), b"".join(right))
        return
    a, b = _units(left), _units(right)
    matcher = SequenceMatcher(None, list(map(_anchor, a)), list(map(_anchor, b)), autojunk=False)
    for tag, i, j, k, end in matcher.get_opcodes():
        if tag == "equal":
            for (lo, hi, old_text), (_, _, new_text) in zip(a[i:j], b[k:end], strict=True):
                if old_text != new_text:
                    yield Part(ENTRY, offset + lo, offset + hi, old_text, new_text)
            continue
        start = a[i][0] if i < len(a) else len(left)
        stop = a[j - 1][1] if j > i else start
        prior, proposed = a[i:j], b[k:end]
        if (len(prior) > 1 and len(proposed) > 1 and prior[0][2].lstrip().startswith(b"# ")
                and proposed[0][2].lstrip().startswith(b"# ")):
            lo, start, text = prior.pop(0)
            yield Part(ENTRY, offset + lo, offset + start, text, proposed.pop(0)[2])
        # Keep rewrites with no intact anchor together. Never pair unrelated
        # sections merely because their positions in the document coincide.
        if len(prior) > 1 and (len(prior) != len(proposed) or not all(
                _LIST.match(x[2]) for x in prior + proposed)):
            # For a rewritten numbered workflow, keep its steps together;
            # independent introductory/appendix sections can still be dropped.
            numbered = [n for n, (_, _, t) in enumerate(proposed)
                        if t.startswith(b"## ") and re.match(rb"^## [^0-9\n]{0,20}[0-9]+", t)]
            lo, hi = 0, len(proposed)
            if len(numbered) >= 2 and any(t.startswith(b"## ") for _, _, t in prior):
                lo = numbered[0]
                hi = next((n for n in range(numbered[-1] + 1, len(proposed))
                           if proposed[n][2].startswith(b"## ")), hi)
            if lo:
                yield Part(ENTRY, offset + start, offset + start, b"", b"".join(x[2] for x in proposed[:lo]))
            yield Part(ENTRY, offset + start, offset + stop, b"".join(left[start:stop]),
                       b"".join(x[2] for x in proposed[lo:hi]))
            if hi < len(proposed):
                yield Part(ENTRY, offset + stop, offset + stop, b"", b"".join(x[2] for x in proposed[hi:]))
            continue
        if not proposed:
            yield Part(ENTRY, offset + start, offset + stop, b"".join(left[start:stop]), b"")
            continue
        # A heading and its newly introduced section have a single owner.
        sections = []
        for _, _, text in proposed:
            if sections and _HEADING.match(sections[-1]) and not _HEADING.match(text):
                sections[-1] += text
            else:
                sections.append(text)
        for idx, text in enumerate(sections):
            lo, hi, original = prior[idx] if idx < len(prior) else (stop, stop, b"")
            yield Part(ENTRY, offset + lo, offset + hi, original, text)


def _title(part):
    if part.path != ENTRY and not part.path.lower().endswith(".md"):
        return part.path
    if part.path == ENTRY and _HEADER.match(part.new or b""):
        return "技能信息与描述"
    text = (part.new or part.old or b"").decode("utf-8", errors="replace")
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if part.path == ENTRY and part.old and part.new:
        # The opening sentence often stays unchanged in an expanded instruction.
        old = part.old.decode("utf-8", errors="replace")
        sentences = re.split(r"(?<=[。！？])|(?<=\.)\s+|\n", text)
        line = next((s.strip() for s in sentences if s.strip() and s.strip() not in old), line)
    line = re.sub(r"^(?:#+|[-*+]|\d+[.)])\s+", "", line)
    line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line).replace("**", "").replace("`", "")
    line = re.split(r"[。！？]|(?<=\.)\s", line, maxsplit=1)[0].strip()
    return (line[:55] + "…" if len(line) > 56 else line) or part.path


def _text(part):
    raw = part.new or part.old
    if not part.path.lower().endswith(".md") or not raw or len(raw) > _MAX_TEXT:
        return None
    if part.path == ENTRY and (part.start in (None, 0) or (part.old or b"").strip() == (part.new or b"").strip()):
        return None
    try:
        value = raw.decode()
    except UnicodeDecodeError:
        return None
    return value.strip("\r\n") if value.strip() and "\0" not in value else None


def _replace_text(part, text):
    if _text(part) is None or not safe_experience_markdown(text):
        raise SkillLibraryError("仅可修改可编辑的 Markdown 段落，内容不能为空或含凭证")
    body = text.replace("\r\n", "\n").strip("\n")
    if part.path == ENTRY and _SECTION.search(body.encode()):
        raise SkillLibraryError("经验索引由系统生成，请直接修改经验正文")
    raw = part.new or part.old
    if b"\r\n" in raw:
        body = body.replace("\n", "\r\n")
    prefix = raw[:len(raw) - len(raw.lstrip(b"\r\n"))]
    ending = raw[len(raw.rstrip(b"\r\n")):]
    data = prefix + relocate_links(body.encode(), part.path, part.path, {}, {}) + ending
    if data in (part.old, part.new):
        raise SkillLibraryError("修改内容与原文或候选相同，请直接驳回或采纳")
    return replace(part, new=data)


def _mentions(data, path):
    name = path.rsplit("/", 1)[-1]
    return any(value.encode() in data for value in (path, name, experience_link_target(name)))


def _groups(parts, indexed):
    """Group explicit references with their targets. Scripts are never split."""
    owners = {key: key for key in parts}

    def join(x, y):
        src, dest = owners[y], owners[x]
        if src != dest:
            for key in owners:
                if owners[key] == src:
                    owners[key] = dest

    for key, part in parts.items():
        if part.path == ENTRY:
            continue
        linked = False
        for other, ref in parts.items():
            if other == key or not ref.path.lower().endswith(".md"):
                continue
            if any(_mentions(value or b"", part.path) for value in (ref.old, ref.new)):
                join(other, key)
                linked = True
        if not linked and not experience_path(part.path):
            # An undeclared asset may support any of the main instructions.
            for other, ref in parts.items():
                if not experience_path(ref.path):
                    join(other, key)
    # A changed blank separator belongs to the neighboring point. It must
    # not look like a change to the otherwise untouched instruction.
    body = [k for k, p in parts.items() if p.path == ENTRY]
    substantive = [k for k in body if (parts[k].old or b"").strip() != (parts[k].new or b"").strip()]
    for k in body:
        if k not in substantive and substantive:
            join(next((x for x in substantive if x > k), substantive[-1]), k)
    members = defaultdict(list)
    for key, owner in owners.items():
        members[owner].append(key)
    result = []
    for index, keys in enumerate(members.values(), 1):
        paths = {parts[key].path for key in keys}
        if indexed and any(map(experience_path, paths)):
            paths.add(ENTRY)
        main = next((k for k in keys if k in substantive), keys[0])
        result.append({"id": f"change-{index}", "title": _title(parts[main]),
                       "reason": "相互依赖的改动一起处理" if len(keys) > 1 and len(paths) > 1 else "",
                       "paths": sorted(paths), "parts": keys})
    return result


@dataclass
class ReviewPlan:
    base: dict
    candidate: dict
    seed: dict
    groups: list
    parts: dict
    indexed: bool = False
    automatic: bool = False

    def fragments(self, group):
        for pos, raw in enumerate(group["parts"], 1):
            key = tuple(raw)
            yield f"{group['id']}-{pos}", key, self.parts[key]

    def compose(self, groups, edits=None):
        edits = dict(edits or {})
        revised = dict(self.parts)
        for group in groups:
            for ident, key, part in self.fragments(group):
                if ident in edits:
                    revised[key] = _replace_text(part, edits.pop(ident))
        if edits:
            raise SkillLibraryError("修改项已变化或不属于采纳范围，请重新加载候选")
        bundle = recompose(self.seed, groups, revised)
        if self.indexed:
            notes_changed = any(map(experience_path, changed_paths(self.base, bundle)))
            template = self.candidate if notes_changed else self.base
            footer = _SECTION.search(template.get(ENTRY, b""))
            if footer:
                bundle[ENTRY] = bundle[ENTRY].rstrip(b"\n") + b"\n\n" + template[ENTRY][footer.start():]
                bundle = sync_experience_index(bundle, self.base)
        return bundle

    def check_links(self, bundle):
        missing = (self.base.keys() | self.candidate.keys()) - bundle.keys()
        for path, content in bundle.items():
            if path.lower().endswith(".md") and any(
                _mentions(content, removed)
                and (removed in self.base or not _mentions(self.base.get(path, b""), removed))
                for removed in missing
            ):
                raise SkillLibraryError(f"{path} 引用了未保留的文件，请一起采纳或修改引用")

    def review(self):
        rows = []
        locations = fragment_locations(self)
        for group, row in zip(self.groups, projected_groups(self.groups), strict=True):
            fragments = []
            for ident, key, part in self.fragments(group):
                if part.path == ENTRY and (part.old or b"").strip() == (part.new or b"").strip():
                    continue
                text = _text(part)
                fragments.append({"id": ident, "path": part.path, **locations.get(key, {}),
                                  "status": "added" if not part.old else "deleted" if not part.new else "modified",
                                  **({"text": text} if text is not None else {})})
            paths = row["paths"]
            after = self.compose([group])
            diff = diff_skill_bundles({p: self.base[p] for p in paths if p in self.base},
                                      {p: after[p] for p in paths if p in after})
            rows.append({**row, "diff": diff, "fragments": fragments})
        return rows


def review_plan(baseline, bundle, manifest):
    groups, parts = resolve_groups(baseline, bundle, manifest)
    if groups and not manifest.get("derived_index"):
        return ReviewPlan(baseline, bundle, baseline, groups, parts)
    # Old and mixed Candidates often have no complete manifest. Derive points
    # on read, without modifying the stored revision or rerunning Evolution.
    seed = dict(baseline)
    target = dict(bundle)
    if ENTRY not in seed:
        header = _HEADER.match(target[ENTRY])
        if not header:
            return None
        seed[ENTRY] = header[0]
    # A legacy snapshot's index references its original paths. Rebuilding it with
    # the root-only indexer would silently drop those references. Review those
    # lines and their linked files together like other ordinary Markdown edits.
    legacy = any(canonical_experience_path(p) != p for p in target)
    indexed = bool(_SECTION.search(target[ENTRY])) and not legacy
    if indexed:
        for files in (seed, target):
            if match := _SECTION.search(files[ENTRY]):
                files[ENTRY] = files[ENTRY][:match.start()].rstrip(b"\n") + b"\n"
        if seed[ENTRY].rstrip(b"\n") == target[ENTRY].rstrip(b"\n"):
            target[ENTRY] = seed[ENTRY]
    elif _SECTION.search(seed[ENTRY]) and not legacy:
        return None
    changes = []
    if seed[ENTRY] != target[ENTRY]:
        changes.extend(_entry_parts(seed[ENTRY], target[ENTRY]))
    for path in sorted(changed_paths(seed, target) - {ENTRY}):
        changes.append(Part(path, None, None, seed.get(path), target.get(path)))
    if not changes or len(changes) > MAX_PARTS:
        return None
    parts = {(index,): part for index, part in enumerate(changes)}
    groups = _groups(parts, indexed)
    if len(groups) > MAX_GROUPS:
        return None
    plan = ReviewPlan(baseline, bundle, seed, groups, parts, indexed, automatic=True)
    if plan.compose(groups) != bundle or plan.compose([]) != (seed | baseline):
        return None
    return plan
