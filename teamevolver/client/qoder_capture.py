"""Capture Qoder Desktop's durable, active-branch transcript without relying on Hooks."""

import json
from itertools import islice
from pathlib import Path

from . import transcripts as tx
from .local import atomic_json, capture_global_policy, capture_policy, fingerprint, profile_key, read_json

RUNTIME = "qoder"
FINAL = {"end_turn", "stop", "stop_sequence"}
MAX_FILES = 4000


def roots():
    from .native_hooks import qoder_home

    paths = [qoder_home() / "projects"]
    return list(dict.fromkeys([*paths, *(Path.home() / name / "projects" for name in (".qoder", ".qoder-cn"))]))


def _branch(rows, ident):
    leaves = [row.get("leafUuid") for row in rows if row.get("type") == "active-leaf" and row.get("sessionId") == ident]
    if not leaves:
        return None  # Older Qoder CLI logs still require the Stop/SessionEnd hook.
    native = [row for row in rows if row.get("sessionId") == ident and isinstance(row.get("uuid"), str)]
    nodes = {row["uuid"]: row for row in native}
    if len(nodes) != len(native):
        return []
    branch, visited = [], set()
    leaf = leaves[-1]
    while isinstance(leaf, str) and leaf in nodes and leaf not in visited:
        row = nodes[leaf]
        visited.add(leaf)
        branch.append(row)
        leaf = row.get("parentUuid")
    return list(reversed(branch)) if leaf is None else []


def _tool_blocks(row, kind):
    content = tx.obj(row.get("message")).get("content")
    return [block for block in content if tx.obj(block).get("type") == kind] if isinstance(content, list) else []


def _with_parallel_results(rows, branch, ident):
    """Qoder joins the branch through one result of a parallel tool batch."""
    positions = {id(row): i for i, row in enumerate(rows)}
    # Track both the next real user boundary and the native prompt IDs.
    owner, parents = {}, {}
    prompt, stop = None, len(rows)
    for row in branch:
        if row.get("type") == "user" and tx.obj(row.get("origin")).get("kind") == "human":
            prompt = row.get("promptId")
        owner[row["uuid"]] = prompt
    for row in reversed(branch):
        if row.get("type") == "user" and tx.obj(row.get("origin")).get("kind") == "human":
            stop = positions[id(row)]
        if row.get("type") == "assistant" and not row.get("isSidechain") and not row.get("isMeta"):
            allowed = {block["id"] for block in _tool_blocks(row, "tool_use") if isinstance(block.get("id"), str)}
            if allowed:
                parents[row["uuid"]] = (row, stop, allowed)
    outcomes = {}
    for row in rows:
        if (row.get("sessionId") != ident or row.get("type") != "user"
                or row.get("isSidechain") or row.get("isMeta")):
            continue
        parent_id = row.get("parentUuid")
        if not isinstance(parent_id, str) or parent_id not in parents:
            continue
        parent, end, allowed = parents[parent_id]
        if parent.get("cwd") != row.get("cwd") or not positions[id(parent)] < positions[id(row)] < end:
            continue
        if (row.get("sourceToolAssistantUUID") not in (None, parent_id)
                or (owner[parent_id] is not None and row.get("promptId") != owner[parent_id])):
            continue
        for block in _tool_blocks(row, "tool_result"):
            call = block.get("tool_use_id")
            if not isinstance(call, str) or call not in allowed:
                continue
            key = (parent_id, call)
            content = (block.get("content"), bool(block.get("is_error")))
            original = outcomes.setdefault(key, content)
            if original != content:
                outcomes[key] = None  # Conflicting results are not proof of use.
    attached = {}
    for (parent_id, call), result in outcomes.items():
        if result is not None:
            attached.setdefault(parent_id, []).append({"type": "tool_result", "tool_use_id": call,
                                                        "content": result[0], "is_error": result[1]})
    for row in branch:
        if row.get("type") == "user" and _tool_blocks(row, "tool_result"):
            continue  # All valid results, active or parallel, are reattached by their native call ID.
        yield row
        if content := attached.get(row["uuid"]):
            yield {**row, "type": "user", "message": {"role": "user", "content": content}}


def parse(rows, ident):
    branch = _branch(rows, ident)
    if branch is None:
        return tx.claude(rows, ident)
    workspace = [row.get("directories") for row in rows if row.get("type") == "workspace-directories"
                 and row.get("sessionId") == ident]
    directories = {p for item in workspace if isinstance(item, list) for p in item if isinstance(p, str)}
    projected = []
    for row in _with_parallel_results(rows, branch, ident):
        kind, msg = row.get("type"), tx.obj(row.get("message"))
        human = tx.obj(row.get("humanInput"))
        content = msg.get("content")
        result = isinstance(content, list) and any(tx.obj(block).get("type") == "tool_result" for block in content)
        if kind == "user" and not result:
            if tx.obj(row.get("origin")).get("kind") != "human" or row.get("isSidechain") or row.get("isMeta"):
                continue
            if isinstance(human.get("text"), str) and human["text"].strip():
                row = {**row, "message": {**msg, "content": human["text"]}}
            else:
                continue
        elif kind == "assistant" and msg.get("stop_reason") not in FINAL:
            if msg.get("stop_reason") != "tool_use":
                row = {**row, "message": {**msg, "stop_reason": "pause_turn"}}
        projected.append(row)
    turns = tx.claude(projected, ident, require_results=False)
    for turn in turns:
        turn.paths.update(directories)
        turn.capture_source = "native-trajectory"
    return turns


def _workspace(path):
    """Only inspect the bounded header for routing before reading transcript records."""
    with path.open("rb") as stream:
        for _ in range(64):
            line = stream.readline(256 * 1024)
            if not line.endswith(b"\n"):
                return None
            row = tx.obj(json.loads(line))
            if row.get("sessionId") != path.stem:
                continue
            if row.get("type") == "workspace-directories":
                dirs = row.get("directories")
                if isinstance(dirs, list) and len(dirs) == 1 and isinstance(dirs[0], str):
                    return dirs[0]
                return None
            if row.get("type") in {"user", "assistant"}:
                return None
    return None


def scan(profile, cfg, now):
    from . import capture

    if not capture._runtime_auto(cfg, RUNTIME):
        return {}
    starts = list(capture_policy(profile, runtime=RUNTIME).values())
    if (start := capture_global_policy(profile).get(RUNTIME)) is not None:
        starts.append(start)
    if not starts:
        return {}
    cutoff = max(min(starts), capture.watch_start(cfg, RUNTIME), now - capture.MAX_WAIT_SECONDS)
    state = profile_key(profile) / "qoder-watch.json"
    prior, current = read_json(state, {}), {}
    scanned = 0
    for root in capture.source_roots(RUNTIME, cfg):
        for path in islice(root.glob("*/*.jsonl"), MAX_FILES + 1):
            scanned += 1
            if scanned > MAX_FILES:
                break
            try:
                if path.is_symlink() or not capture.SESSION_ID.fullmatch(path.stem):
                    continue
                stat = path.stat()
                if stat.st_mtime < cutoff or not stat.st_size or not path.is_file() or stat.st_nlink != 1:
                    continue
                path = capture.allowed_source(str(path.absolute()), RUNTIME, cfg, profile)
                if path is None or not (cwd := _workspace(path)):
                    continue
                rule = capture.project_rule(profile, cwd, runtime=RUNTIME)
                if not rule or stat.st_mtime < rule[1]:
                    continue
                key = fingerprint(str(path), *rule, cfg["url"], cfg["tenant"], cfg["user_id"])
                stamp = [stat.st_mtime_ns, stat.st_size]
                if prior.get(key) != stamp:
                    if now - stat.st_mtime < 2:
                        continue
                    with capture.exclusive(profile_key(profile) / "inbox.lock", wait=True):
                        if not capture._queue(profile, cfg, RUNTIME, path, path.stem, rule,
                                              terminal=True, observed_paths=(cwd,)):
                            continue
                current[key] = stamp
            except (ValueError, OSError, TypeError):
                continue
    if current != prior:
        atomic_json(state, current)
    return {"qoder_scan_limited": 1} if scanned > MAX_FILES else {}
