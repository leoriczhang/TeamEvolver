"""Read completed TRAE CLI turns from the local native rollout store."""

import json
import re
from itertools import islice
from pathlib import Path

from . import desktop_hooks
from . import transcripts as tx
from .local import atomic_json, capture_global_policy, capture_policy, profile_key, read_json

_UUID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_ROLLOUT = re.compile(rf"rollout-.*-({_UUID})\.jsonl")
_MAX_FILES = 3500


def root():
    return desktop_hooks.trae_cli_path().parent / "sessions"


def paths(cfg):
    configured = (cfg.get("transcript_roots") or {}).get("trae")
    return [Path(configured).expanduser()] if configured else [root()]


def identifier(path):
    name = _ROLLOUT.fullmatch(path.name)
    return name[1] if name else None


def header(path):
    with path.open("rb") as stream:
        line = stream.readline(256 * 1024)
    if not line.endswith(b"\n"):
        return {}
    row = tx.obj(json.loads(line))
    return tx.obj(row.get("payload")) if row.get("type") == "session_meta" else {}


def _normalize(text):
    return " ".join(text.split())


def covered_rows(cfg, ident, project, rows, since):
    if not isinstance(ident, str) or not re.fullmatch(_UUID, ident) or not isinstance(rows, list) or not rows:
        return set()
    for directory in paths(cfg):
        for path in islice(directory.glob(f"*/*/*/rollout-*-{ident}.jsonl"), 4):
            try:
                if (path.is_symlink() or not path.resolve().is_relative_to(directory.resolve())
                        or (stat := path.stat()).st_nlink != 1 or stat.st_mtime < since):
                    continue
                info = header(path)
                if info.get("id") != ident or not info.get("cli_version") or not info.get("cwd"):
                    continue
                if Path(info["cwd"]).resolve() != project:
                    continue
                turns = tx.project_turns(parse(tx.source_records(path), ident), str(project), since)
                covered = set()
                for i, row in enumerate(rows):
                    row = tx.obj(row)
                    prompt, answer = row.get("prompt_text"), row.get("response_text")
                    if not isinstance(prompt, str) or not isinstance(answer, str):
                        continue
                    matches = [t for t in turns if row.get("turn_id") in (None, t.key)
                               and _normalize("\n".join(t.prompts)) == _normalize(prompt)
                               and _normalize(t.response) == _normalize(answer)]
                    if len(matches) == 1:
                        turns.remove(matches[0])
                        covered.add(i)
                if covered:
                    return covered
            except (OSError, ValueError, TypeError):
                continue
    return set()


def parse(rows, ident):
    info = next((tx.obj(row.get("payload")) for row in rows if row.get("type") == "session_meta"), {})
    if (info.get("id") != ident or not info.get("cli_version") or info.get("parent_session_id")
            or info.get("forked_from_id") or info.get("parent_thread_id") or isinstance(info.get("source"), dict)):
        return []
    roots = info.get("runtime_workspace_roots") or []
    if not isinstance(roots, list) or not all(isinstance(root, str) and Path(root).is_absolute() for root in roots):
        return []
    good = []
    for turn in tx.codex(rows, ident):
        turn.paths.update(roots)
        turn.capture_source = "trae-rollout"
        good.append(turn)
    return good


def discover(profile, cfg, now, *, authorize, queue, start, max_age):
    cutoffs = list(capture_policy(profile, runtime="trae").values())
    global_since = capture_global_policy(profile).get("trae")
    if global_since is not None:
        cutoffs.append(global_since)
    if not cutoffs:
        return {}
    since = max(min(cutoffs), start, now - max_age)
    state = profile_key(profile) / "trae-cli-watch.json"
    prior, touched = read_json(state, {}), {}
    scanned = skipped = 0
    for directory in paths(cfg):
        if not directory.is_dir():
            continue
        try:
            files = list(islice(directory.glob("*/*/*/rollout-*.jsonl"), _MAX_FILES + 1))
        except OSError:
            skipped += 1
            continue
        for path in files:
            scanned += 1
            if scanned > _MAX_FILES:
                break
            if not (ident := identifier(path)) or path.is_symlink() or not path.resolve().is_relative_to(
                    directory.resolve()):
                continue
            try:
                stat = path.stat()
                if stat.st_mtime < since or stat.st_nlink != 1 or not path.is_file():
                    continue
                key, sig = str(path.resolve()), [stat.st_mtime_ns, stat.st_size]
                if prior.get(key) == sig:
                    touched[key] = sig
                    continue
                info = header(path)
                if info.get("id") != ident or not info.get("cli_version") or isinstance(info.get("source"), dict):
                    continue
                if (rule := authorize(info.get("cwd"))) and queue(path, ident, rule):
                    touched[key] = sig
            except (OSError, ValueError, TypeError):
                skipped += 1
    if touched != prior:
        atomic_json(state, touched)
    return {k: v for k, v in {"trae_cli_scan_limited": int(scanned > _MAX_FILES),
                              "trae_cli_headers_skipped": skipped}.items() if v}
