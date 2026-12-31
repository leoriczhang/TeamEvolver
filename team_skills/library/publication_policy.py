"""Classify the actual changed bytes, independent of a proposal's label."""

import re

EXPERIENCE_PREFIX = "experience/"
_INPUT_PREFIX = re.compile(r"^(?:references?/)?experience/", re.I)
SCENE_INDEX_HEADING = "## 经验库｜按适用场景读正文"
EXPERIENCE_ENTRY = re.compile(
    r"(?im)^(?=[^\n]*(?:\boptional\b|可选|按需|如需|参考))[^\n]*(?<![\w/.-])experience/"
)
_SCENE_INDEX_ENTRY = re.compile(
    rf"(?ms)^{re.escape(SCENE_INDEX_HEADING)}[ \t]*\n(?:(?!^#{{1,2}}[ \t]).)*?(?<![\w/.-])experience/"
)
REPLAY_REQUIRED = "Skill changes outside experience/ require full A/B replay before publication"
_CREDENTIAL = re.compile(
    r"(?im)\b(?:authorization\s*:\s*bearer\s+\S+|eyJ[\w-]+\.[\w-]+\.[\w-]+|"
    r"(?:api[_-]?key|access[_-]?token|password|secret)\s*[:=]\s*['\"]?[\w+/.-]{12,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:X-Amz-Signature|X-Tos-Signature)=)"
)


def changed_paths(baseline, candidate):
    return {path for path in baseline.keys() | candidate.keys() if baseline.get(path) != candidate.get(path)}


def experience_directory(path):
    return path.startswith(EXPERIENCE_PREFIX)


def experience_path(path):
    return (experience_directory(path) and path.endswith(".md")
            and all(part not in {"", ".", ".."} for part in path.split("/")))


def canonical_experience_path(path):
    """Normalize input only. Routing and validation use the root directory."""
    return _INPUT_PREFIX.sub(EXPERIENCE_PREFIX, path, count=1)


def experience_only(baseline, candidate):
    paths = changed_paths(baseline, candidate)
    return bool(paths) and all(map(experience_path, paths))


def full_ab_passed(evaluation):
    # Also protect confirmation of evaluations produced before the
    # per-Case rule violation gate was introduced.
    if evaluation.get("issues") or (evaluation.get("basic_validation") or {}).get("issues"):
        return False
    return (evaluation.get("validation_method") == "full_ab" and evaluation.get("verdict") == "accept"
            and evaluation.get("ab_verdict") == "accept"
            and type(evaluation.get("ab_completed")) is int and evaluation["ab_completed"] > 0
            and (evaluation.get("runtime_gate") or {}).get("status") == "passed")


def has_experience_entry(bundle):
    content = bundle.get("SKILL.md", b"").decode("utf-8", errors="replace")
    return bool(EXPERIENCE_ENTRY.search(content) or _SCENE_INDEX_ENTRY.search(content))


def safe_experience_markdown(body):
    return bool(body.strip() and "\0" not in body and not _CREDENTIAL.search(body))


def experience_review_errors(baseline, candidate):
    """Check the fixed entry and the Markdown notes from the actual package."""
    errors = []
    changed = changed_paths(baseline, candidate)
    for path in changed & candidate.keys():
        if canonical_experience_path(path) != path:
            errors.append(f"Use the canonical experience directory: {path}")
    changed_notes = {path for path in changed if experience_directory(path)}
    if not changed_notes:
        return errors
    if not has_experience_entry(candidate):
        errors.append("Add the optional experience/ entry to SKILL.md in a full A/B Candidate first")
    seen = {}
    for path in sorted(candidate):
        if not experience_directory(path):
            continue
        if not experience_path(path):
            if path in changed:
                errors.append(f"Experience directory accepts Markdown notes only: {path}")
            continue
        try:
            body = candidate[path].decode("utf-8").strip()
        except UnicodeDecodeError:
            body = ""
        if path in changed and not safe_experience_markdown(body):
            errors.append(f"Experience must be nonempty UTF-8 Markdown without credentials: {path}")
        if body in seen and (path in changed or seen[body] in changed):
            errors.append(f"Duplicate experience file: {path}")
        seen[body] = path
    return errors


def formal_bundle_allowed(before, after, published):
    """Formal planning may delete a published note as part of its promotion."""
    changed = changed_paths(before, after)
    experience_changes = {path for path in changed if experience_directory(path)}
    return not experience_changes or (
        bool(changed - experience_changes)
        and before.get("SKILL.md") != after.get("SKILL.md")
        and all(experience_path(path) and path not in after and path in published
                for path in experience_changes)
    )
