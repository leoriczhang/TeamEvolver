"""Private, bounded install history. Keep identity and digests, not Skill contents."""

import hashlib
from pathlib import Path

from .local import atomic_json, profile_key, read_json

MAX_PER_PATH = 32


def digest(text):
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def document_hashes(raw):
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n").strip()
    except (AttributeError, UnicodeError):
        return {}
    if not text:
        return {}
    hashes = {"document_sha256": digest(text)}
    if text.startswith("---\n") and (body := text.partition("\n---\n")[2].strip()):
        hashes["body_sha256"] = digest(body)
    return hashes


def _path(profile):
    return profile_key(profile) / "skill-install-history.json"


def closed_installs(profile):
    entries = read_json(_path(profile), {})
    if isinstance(entries, dict):
        for path, records in entries.items():
            if isinstance(records, list):
                yield from ((Path(path), ref) for ref in records if isinstance(ref, dict))


def close_install(profile, target, receipt, document, ended):
    """Called only after replacing/retiring a tree that still matched the prior receipt."""
    if (not receipt or receipt.get("name") == "te-connect" or not receipt.get("skill_id")
            or type(start := receipt.get("installed_at")) not in (int, float) or not 0 < start < ended):
        return
    path = _path(profile)
    history = read_json(path, {})
    record = {k: receipt[k] for k in ("skill_id", "name", "local_name", "version", "installed_at") if k in receipt}
    if receipt.get("file_manifest"):
        record["file_manifest"] = receipt["file_manifest"]
    record.update(document_hashes(document), removed_at=ended)
    prior = history.get(str(target), [])
    history[str(target)] = [*prior, record][-MAX_PER_PATH:]
    atomic_json(path, history)


def file_manifest(skill_id, files, previous=None):
    """Carry identity through edits and unambiguous byte-identical moves, never a guessed split."""
    from collections import Counter

    from .file_access import file_kind, unit_id

    previous = previous or {}
    entries = {}
    for path, data in files.items():
        if not file_kind(path):
            continue
        item = {"sha256": hashlib.sha256(data).hexdigest()}
        if len(data) <= 512_000 and b"\x00" not in data:
            item.update(document_hashes(data))
        entries[path] = item
    counts = Counter(item["sha256"] for item in entries.values())
    old_counts = Counter(item["sha256"] for item in previous.values())
    removed = {entry["sha256"]: entry for path, entry in previous.items() if path not in entries}
    retained = set()
    for path, item in entries.items():
        old = previous.get(path)
        sha = item["sha256"]
        if not old and counts[sha] == old_counts[sha] == 1:
            old = removed.get(sha)
        if old and old.get("unit_id"):
            item["unit_id"] = old["unit_id"]
            retained.add(item["unit_id"])
    for path, item in entries.items():
        if "unit_id" not in item:
            value = unit_id(skill_id, path)
            if value in retained:  # The original path has been re-used after a move.
                value = unit_id(skill_id, path + "\0" + item["sha256"])
            item["unit_id"] = value
    return entries
