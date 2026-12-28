"""Retain scoped TRAE native plan-item events while the transient journals are readable."""

from __future__ import annotations

import json
import os
import re
import time
from itertools import islice
from pathlib import Path

from .local import (
    atomic_json,
    config,
    profile_key,
    read_json,
)
from .local import automatic_project_rule as project_rule
from .transcripts import iso, obj, timestamp

SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,160}")
EVENTS_NAME = re.compile(r"([A-Za-z0-9._-]{1,160})\.events\.jsonl")
MAX_READ = 8 * 1024 * 1024
MAX_RESULT = 60_000
MAX_TURNS = 400
MAX_SCAN = 2000
SCAN_BYTES = 24 * 1024 * 1024
MAX_CALLS = 1000
TURN_TTL = 14 * 24 * 60 * 60
_MATCH_WINDOW = 300
_HOOK_MATCH_WINDOW = 5


def harness_roots():
    override = os.environ.get("TRAE_HARNESS_ROOT")
    if override:
        return [Path(override).expanduser()]
    home = Path.home()
    bases = [
        home / ".trae-cn-server",
        home / "Library" / "Application Support" / "Trae CN" / ".trae-cn-server",
        home / "Library" / "Application Support" / "Trae CN",
    ]
    roots = set()
    for base in bases:
        for pattern in (".install-tmp/ai-agent-*/harness/stable", "ai-agent/harness/stable"):
            try:
                roots.update(p.resolve() for p in base.glob(pattern) if p.is_dir() and not p.is_symlink())
            except OSError:
                continue
    return sorted(roots, key=str)


def _binding(cfg):
    return [cfg[k] for k in ("url", "tenant", "user_id")]


def _session(value):
    return isinstance(value, str) and value not in {".", ".."} and bool(SESSION_ID.fullmatch(value))


def _scope(profile, record):
    cwd, created = record.get("cwd"), timestamp(record.get("created_at_ms"))
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not created:
        return None
    rule = project_rule(profile, cwd, runtime="trae")
    return rule if rule and created >= rule[1] else None


def _store_dir(profile):
    return profile_key(profile) / "trae-turns"


def _state_path(profile):
    return profile_key(profile) / "trae-harness.json"


def _turn_path(profile, session_id, turn_id):
    return _store_dir(profile) / session_id / f"{turn_id}.json"


def _read_turn(profile, session_id, turn_id):
    path = _turn_path(profile, session_id, turn_id)
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        return None
    value = read_json(path)
    return value if isinstance(value, dict) else None


def _write_turn(profile, record):
    session_id, turn_id = record.get("session_id"), record.get("turn_id")
    if not _session(session_id):
        return False
    if not isinstance(turn_id, str) or not SESSION_ID.fullmatch(turn_id):
        return False
    path = _turn_path(profile, session_id, turn_id)
    if path.parent.is_symlink() or path.parent.parent.is_symlink():
        return False
    atomic_json(path, record)
    return True


def _stored_result(value):
    if not isinstance(value, dict):
        text = json.dumps(value, ensure_ascii=False, default=str)
        return {"status": "", "error_message": "", "data": {"text": text[:MAX_RESULT]}}
    result = {"status": value.get("status"), "error_message": value.get("error_message")}
    data = value.get("data")
    text = json.dumps(data, ensure_ascii=False, default=str)
    result["data"] = data if len(text) <= MAX_RESULT else {"text": text[:MAX_RESULT]}
    return result


def _call_record(info):
    ident, name = info.get("id"), info.get("name")
    if not all(isinstance(s, str) and s.strip() and len(s) <= 160 for s in (ident, name)):
        return None
    params = info.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError:
            pass
    raw_result = info.get("result")
    return {"id": ident, "name": name, "params": params if params is not None else {},
            "result": None if raw_result is None else _stored_result(raw_result)}


def _merge_call(old, new):
    if old.get("name") != new["name"] or old.get("params") and new["params"] and old["params"] != new["params"]:
        old.update(result=None, ambiguous=True)
        return True
    changed = False
    if not old.get("ambiguous") and new.get("result") is not None and new["result"] != old.get("result"):
        old["result"] = new["result"]
        changed = True
    if new.get("params") and new["params"] != old.get("params"):
        old["params"] = new["params"]
        changed = True
    return changed


def _prompts(data):
    context = obj(data.get("user_message_context"))
    parsed = context.get("parsed_query")
    if isinstance(parsed, list):
        rows = [item.strip() for item in parsed if isinstance(item, str) and item.strip()]
        if rows:
            return rows
    query = context.get("query")
    if isinstance(query, str):
        try:
            parts = json.loads(query)
        except ValueError:
            return []
        texts = []
        for part in parts if isinstance(parts, list) else []:
            block = obj(part.get("data")) if isinstance(part, dict) else {}
            content = block.get("content")
            if isinstance(content, str) and content.strip():
                texts.append(content.strip())
        return texts
    return []


def _ingest(profile, binding, session_id, filename, chunk, *, reset):
    turn_id = EVENTS_NAME.fullmatch(filename).group(1)
    previous = {} if reset else _read_turn(profile, session_id, turn_id) or {}
    scope = _scope(profile, previous) if previous.get("binding") == binding else None
    record = previous if scope and previous.get("scope") == list(scope) else {
        "session_id": session_id, "turn_id": turn_id, "created_at_ms": None, "prompts": [], "tool_calls": [],
    }
    calls = [item for item in record.get("tool_calls") or [] if isinstance(item, dict) and item.get("id")]
    order = {item["id"]: item for item in calls}
    changed = False
    for line in chunk.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        wire = obj(event.get("wire")) if isinstance(event, dict) else {}
        kind, data = str(wire.get("event_type") or ""), obj(wire.get("data"))
        if kind == "metadata":
            if data.get("session_id") != session_id or data.get("turn_id") != turn_id:
                return False
            if data.get("created_at") and not record.get("created_at_ms"):
                record["created_at_ms"] = data["created_at"]
                changed = True
            prompts = _prompts(data)
            if prompts and not record.get("prompts"):
                record["prompts"] = prompts
                changed = True
            cwd = data.get("cwd") or data.get("repo_working_dir")
            if isinstance(cwd, str) and Path(cwd).is_absolute():
                cwd = str(Path(cwd).resolve())
                if record.get("cwd") not in (None, cwd):
                    return False
                if "cwd" not in record:
                    record["cwd"], changed = cwd, True
        elif kind == "plan_item":
            info = obj(data.get("tool_call_info"))
            new = _call_record(info) if info else None
            if new is None:
                continue
            old = order.get(new["id"])
            if old is None and len(calls) < MAX_CALLS:
                order[new["id"]] = new
                calls.append(new)
                changed = True
            elif old is not None and _merge_call(old, new):
                changed = True
    if not (scope := _scope(profile, record)):
        return False
    if changed:
        record.update(binding=binding, scope=list(scope))
        record["tool_calls"] = calls
        return _write_turn(profile, record)
    return True


def scan(profile, now=None, *, session_id=None):
    """Incrementally ingest new harness events; returns counters for the worker."""
    from .capture import _runtime_auto, exclusive

    now = time.time() if now is None else now
    cfg = config(profile)
    if not _runtime_auto(cfg, "trae") or (session_id is not None and not _session(session_id)):
        return {}
    state_path = _state_path(profile)
    with exclusive(state_path.with_suffix(".lock"), wait=True):
        return _scan(profile, now, state_path, _binding(cfg), session_id)


def _scan(profile, now, state_path, binding, session_id):
    state = obj(read_json(state_path, {}))
    seen, scanned, dropped = set(), 0, 0
    remaining = SCAN_BYTES
    for root in harness_roots():
        root = root.resolve()
        try:
            folders = [root / session_id] if session_id else list(islice(root.iterdir(), MAX_SCAN))
        except OSError:
            continue
        for folder in folders:
            if not folder.is_dir() or folder.is_symlink() or not _session(folder.name):
                continue
            try:
                files = [p for p in islice(folder.iterdir(), MAX_SCAN)
                         if p.is_file() and not p.is_symlink() and EVENTS_NAME.fullmatch(p.name)]
            except OSError:
                continue
            for path in files:
                key = str(path)
                seen.add(key)
                if remaining <= 0:
                    continue
                try:
                    stat = path.stat()
                    size = stat.st_size
                    if stat.st_nlink != 1 or stat.st_mtime < now - TURN_TTL:
                        continue
                except OSError:
                    continue
                saved = obj(state.get(key))
                offset = saved.get("offset", 0) if saved.get("stamp") == [stat.st_ino, binding] else 0
                if not isinstance(offset, int) or not 0 <= offset <= size:
                    offset = 0
                if offset == size:
                    continue
                try:
                    with path.open("rb") as stream:
                        stream.seek(offset)
                        data = stream.read(min(MAX_READ, remaining))
                        remaining -= len(data)
                except OSError:
                    continue
                end = data.rfind(b"\n")
                if end < 0:
                    continue
                try:
                    if not _ingest(profile, binding, folder.name, path.name, data[: end + 1], reset=not offset):
                        stale = _turn_path(profile, folder.name, EVENTS_NAME.fullmatch(path.name)[1])
                        if not stale.parent.is_symlink() and not stale.parent.parent.is_symlink():
                            stale.unlink(missing_ok=True)  # Source no longer proves the cached evidence.
                        if key in state:
                            del state[key]
                            dropped += 1
                        continue
                except (OSError, ValueError, TypeError):
                    continue
                state[key] = {"offset": offset + end + 1, "stamp": [stat.st_ino, binding]}
                scanned += 1
    for key in list(state):
        if key not in seen and (not session_id or Path(key).parent.name == session_id):
            state.pop(key, None)
            dropped += 1
    if scanned or dropped:
        atomic_json(state_path, state)
    _prune(profile, now)
    return {"trae_harness_files": scanned} if scanned else {}


def _prune(profile, now):
    folder = _store_dir(profile)
    try:
        sessions = list(folder.iterdir())
    except OSError:
        return
    keep = []
    for session in sessions:
        if not session.is_dir() or session.is_symlink():
            continue
        for path in session.glob("*.json"):
            try:
                modified = path.stat().st_mtime
            except OSError:
                continue
            if now - modified > TURN_TTL:
                path.unlink(missing_ok=True)
            else:
                keep.append((modified, path))
    keep.sort(key=lambda item: item[0])
    for _, path in keep[:-MAX_TURNS]:
        path.unlink(missing_ok=True)


def load_turns(profile, session_id):
    if not _session(session_id):
        return []
    folder = _store_dir(profile) / session_id
    if folder.is_symlink() or folder.parent.is_symlink():
        return []
    try:
        paths = list(folder.glob("*.json"))
    except OSError:
        return []
    turns = []
    binding = _binding(config(profile))
    for path in paths:
        if path.is_symlink():
            continue
        value = read_json(path)
        if (isinstance(value, dict) and value.get("binding") == binding and value.get("session_id") == session_id
                and (rule := _scope(profile, value)) and value.get("scope") == list(rule)):
            turns.append(value)
    return sorted(turns, key=lambda item: (item.get("created_at_ms") or 0, str(item.get("turn_id") or "")))


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _convert(turn):
    calls, results = [], []
    for item in turn.get("tool_calls") or []:
        if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
            continue
        ident, name = str(item["id"]), str(item["name"])
        arguments = json.dumps(item.get("params") if item.get("params") is not None else {}, ensure_ascii=False)
        calls.append({"id": ident, "type": "function", "function": {
            "name": name, "arguments": arguments}})
        raw = item.get("result")
        if raw is None:
            continue
        status = str(raw.get("status") or "").strip().lower() if isinstance(raw, dict) else ""
        error = str(raw.get("error_message") or "").strip() if isinstance(raw, dict) else ""
        results.append({
            "tool_call_id": ident, "tool_name": name,
            "content": json.dumps(raw, ensure_ascii=False, default=str),
            "has_error": bool(error) or (bool(status) and status not in {"success", "ok", "completed"}),
        })
    return calls, results


def merge_report_turns(profile, session_id, rows, *, since=0, project=None):
    """Use the native turn and tool IDs when the report and event log can be joined unambiguously."""
    captured = load_turns(profile, session_id)
    if not captured or not rows:
        return 0
    used = set()
    enriched = 0
    for row in rows:
        prompt = _norm(row.get("prompt_text"))
        expected = row.get("turn_id")
        at = timestamp(row.get("timestamp"))
        candidates = []
        for index, turn in enumerate(captured):
            if index in used:
                continue
            prompts = [_norm(item) for item in turn.get("prompts") or [] if isinstance(item, str) and item.strip()]
            created = timestamp(turn.get("created_at_ms"))
            if not created or created < since or (expected and expected != turn.get("turn_id")):
                continue
            if project and turn.get("cwd") and Path(turn["cwd"]).resolve() != project:
                continue
            if prompt and (prompt in prompts or prompt == " ".join(prompts)) and (
                    expected or (not at or abs(created - at) <= _MATCH_WINDOW)):
                candidates.append((index, created))
        if len(candidates) != 1:
            continue
        index, created = candidates[0]
        used.add(index)
        row.setdefault("_native_turn_id", captured[index]["turn_id"])
        row["timestamp"] = iso(created)
        calls, results = _convert(captured[index])
        if not calls:
            continue
        if row.get("tool_calls"):
            # Keep matching explicit calls and add native ones. If a report
            # synthesized call IDs, the native event log is authoritative.
            native = {call["id"] for call in calls}
            reported = {obj(call).get("id") for call in row["tool_calls"]}
            if not native & reported:
                row["tool_calls"], row["tool_results"] = calls, results
            else:
                row["tool_calls"] = [*calls, *(c for c in row["tool_calls"] if obj(c).get("id") not in native)]
                have_results = {result["tool_call_id"] for result in results}
                row["tool_results"] = [*results, *(r for r in row.get("tool_results") or []
                                                   if obj(r).get("tool_call_id") not in have_results)]
        else:
            row["tool_calls"], row["tool_results"] = calls, results
        enriched += 1
    return enriched


def supplement_hook(profile, ident, generation, turn):
    """Complete a known hook call from a unique, explicitly scoped native turn."""
    missing = set(turn.calls) - turn.results.keys()
    if not missing:
        return
    expected = None if re.fullmatch(r"hook-[0-9a-f]{32}", generation) else generation
    candidates = [record for record in load_turns(profile, ident)
                  if record["cwd"] == turn.cwd and (not expected or expected == record["turn_id"])
                  and abs(timestamp(record.get("created_at_ms")) - turn.start) <= _HOOK_MATCH_WINDOW
                  and _norm("\n".join(record.get("prompts") or [])) == _norm("\n".join(turn.prompts))]
    if len(candidates) != 1:
        return
    calls, results = _convert(candidates[0])
    native_calls = {item["id"]: item["function"] for item in calls}
    supplements = {}
    for result in results:
        call_id = result["tool_call_id"]
        if call_id not in missing:
            continue
        name, args = turn.calls[call_id]
        native = native_calls[call_id]
        try:
            raw_args = json.loads(args) if isinstance(args, str) else args
            other_args = json.loads(native["arguments"])
        except ValueError:
            continue
        if native["name"] == name and raw_args is not None and raw_args == other_args:
            supplements[call_id] = (result["content"], result["has_error"])
    turn.results.update(supplements)
