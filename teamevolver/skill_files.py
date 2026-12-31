"""Read-only projection of Skill bundle access from portable and native trajectories.

Explicitly separate the file that a tool exposed, adoption (requires independent
evidence of the next action), and causal impact (requires a controlled comparison).
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict

from teamevolver.client.file_access import SKILL_TOOLS, Access, accesses, add_receipt, file_kind, string_arg, unit_id

MOUNT = re.compile(r"^(?:.*/)?skills/([^/]+)/(.+)$")
_FIELDS = {"name", "skill_id", "version", "event_id", "path", "kind", "action", "scope", "basis",
           "line", "file_sha256", "unit_id"}
_SCOPES = {"read": ("full", "excerpt"), "search": ("match",), "execute": ("process",)}


def valid_receipt(row):
    """Closed shape. Never carry commands, match contents or host paths as file metadata."""
    if not isinstance(row, dict) or set(row) - _FIELDS:
        return False
    if not all(isinstance(row.get(k), str) and 0 < len(row[k]) <= 512 for k in
               ("name", "skill_id", "event_id", "path", "kind", "action", "scope", "basis")):
        return False
    version = row.get("version")
    if version is not None and (type(version) not in (int, str) or not re.fullmatch("[1-9][0-9]{0,17}", str(version))):
        return False
    if "line" in row and (type(row["line"]) is not int or not 1 <= row["line"] <= 99_999_999):
        return False
    for field, length in (("file_sha256", 64), ("unit_id", 24)):
        if field in row and not (isinstance(row[field], str) and re.fullmatch(f"[a-f0-9]{{{length}}}", row[field])):
            return False
    return (file_kind(row["path"]) == row["kind"] and row["scope"] in _SCOPES.get(row["action"], ())
            and (row["action"] != "execute" or row["kind"] == "script")
            and row["basis"] in ("content", "install", "snapshot", "unknown")
            and (row["basis"] != "content" or row["scope"] == "full" and "file_sha256" in row)
            and (row["basis"] != "unknown" or version is None and "file_sha256" not in row))


def rows(values):
    return (v for v in values if isinstance(v, dict)) if isinstance(values, (list, tuple)) else ()


def successful(result):
    return (not result.get("has_error") and not result.get("is_error")
            and result.get("exit_code") in (None, 0, "0") and result.get("status") not in ("failed", "error"))


def paired_calls(record):
    """Call IDs are local to one turn/thread. Duplicate IDs cannot pin a receipt."""
    calls = list(rows(record.get("tool_calls")))
    results = list(rows(record.get("tool_results")))
    inputs = Counter(c["id"] for c in calls if isinstance(c.get("id"), str))
    outputs = Counter(r["tool_call_id"] for r in results if isinstance(r.get("tool_call_id"), str))
    success = {r["tool_call_id"] for r in results if isinstance(r.get("tool_call_id"), str) and successful(r)}
    return {c["id"]: c for c in calls if isinstance(c.get("id"), str)
            and c["id"] in success and inputs[c["id"]] == outputs[c["id"]] == 1}


def _args(call):
    raw = (call.get("function") or {}).get("arguments") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _infer(path, by_key, mounts):
    # Only explicit Skill mounts or TE's configured workspace mappings, never file basenames.
    for prefix, (name, relative) in mounts.items():
        if path.startswith(prefix) and prefix.endswith("/"):
            return by_key.get(name, ()), relative + path[len(prefix):]
    if match := MOUNT.fullmatch(path):
        return by_key.get(match[1], ()), match[2]
    return (), ""


def observe_record(record, bindings, *, mounts=None, manifests=None):
    """Use actual paired results and the recorded caller's frozen bindings, not the latest release."""
    calls = paired_calls(record)
    if not calls or not bindings:
        return []
    by_key = defaultdict(set)
    for ref in bindings:
        name, sid = ref.get("name"), ref.get("skill_id")
        if not name or not sid:
            continue
        version = str(ref.get("version") or "")
        for key in {sid, name, *ref.get("aliases", ())}:
            by_key[key].add((sid, name, version if re.fullmatch("[1-9][0-9]{0,17}", version) else None))
    receipts, seen = [], set()
    for result in rows(record.get("tool_results")):
        event_id = result.get("tool_call_id")
        call = calls.get(event_id) if isinstance(event_id, str) else None
        if not call:
            continue
        if result.get("session_thread_id", "") != call.get("session_thread_id", ""):
            continue
        body = result.get("content")
        function = call.get("function")
        if not isinstance(body, str) or not isinstance(function, dict):
            continue
        tool, args = str(function.get("name")), _args(call)
        named = tool.casefold() in SKILL_TOOLS
        if named:
            key = string_arg(args, ("name", "skill", "skill_id", "skill_name"))
            if not key or key not in by_key or not body.strip():
                continue
            operations = [Access(f"skills/{key}/SKILL.md", "read", "excerpt")]
        else:
            operations = accesses(tool, args, body, success=True, raw=body)
        for op in operations:
            candidates, path = _infer(op.path, by_key, mounts or {})
            kind = file_kind(path)
            if not kind or len({x[0] for x in candidates}) != 1 or op.action == "execute" and kind != "script":
                continue
            sid, name, ver = next(iter(candidates))
            if len(candidates) != 1:
                ver = None
            manifest = (manifests or {}).get((sid, ver))
            if manifest is not None and path not in manifest:
                continue
            file = (manifest or {}).get(path) or {}
            sha = file.get("sha256")
            key = (event_id, sid, path, op.action, op.line)
            if key in seen:
                continue
            seen.add(key)
            exact = op.action == "read" and sha and hashlib.sha256((op.body or body).encode()).hexdigest() == sha
            # A named activation may have returned only a status.
            if named and not exact:
                continue
            receipt = {
                "name": name, "skill_id": sid, "version": ver, "event_id": event_id, "kind": kind, "path": path,
                "action": op.action, "scope": "full" if exact else op.scope,
                "basis": "content" if exact else "snapshot" if ver else "unknown",
                "unit_id": file.get("unit_id") or unit_id(sid, path),
                **({"line": op.line} if op.line else {}), **({"file_sha256": sha} if sha and ver else {}),
            }
            if not add_receipt(receipts, receipt):
                break
    return receipts


def bind_native(turns, graph, names, *, mounts=None, manifests=None):
    """MA repeats child calls on the parent timeline. Attribute them to the child only."""
    agents = graph.get("agents") or {}
    for turn in turns:
        children = list(rows(turn.get("agent_threads")))
        child_calls = {c.get("id") for child in children for c in rows(child.get("tool_calls"))}
        for record in (turn, *children):
            if record is turn:
                calls = [c for c in rows(turn.get("tool_calls")) if c.get("id") not in child_calls]
                view = {**turn, "tool_calls": calls}
                owners = [graph.get("entry_agent_id")]
            else:
                view = record
                owners = [i for i, agent in agents.items() if (
                    i == record.get("agent_id") if record.get("agent_id")
                    else not record.get("agent_name") or record["agent_name"] == agent.get("name"))]
            bindings = [{**ref, "name": names.get(ref.get("skill_id")) or ref.get("name")}
                        for owner in owners for ref in rows((agents.get(owner) or {}).get("skills"))]
            evidence = observe_record(view, bindings, mounts=mounts, manifests=manifests)
            if evidence:
                record["skill_file_events"] = evidence


def session_events(session, *, skill=None):
    """A portable call ID can repeat on other turns and in child threads."""
    if not session.get("turns") and session.get("_evidence_window") == "historical":
        for receipt in rows(session.get("_skill_file_events")):
            if valid_receipt({k: v for k, v in receipt.items() if k not in ("turn", "thread")}) and (
                not skill or receipt["name"] == skill
            ):
                yield receipt
        return
    for index, turn in enumerate(rows(session.get("turns")), 1):
        for record in (turn, *rows(turn.get("agent_threads"))):
            for event in rows(record.get("skill_file_events")):
                if valid_receipt(event) and (not skill or event["name"] == skill):
                    yield {**event, "turn": turn.get("turn_num") or index,
                           "thread": record.get("session_thread_id") or ""}


def display_events(session, names):
    """Read old MA archives without mutating them or looking up today's version."""
    observed = list(session_events(session))
    runtime = session.get("runtime") or {}
    if (observed or not isinstance(runtime, dict) or runtime.get("type") != "managed-agents"
            or (session.get("meta") or {}).get("file_evidence_revision")):
        return observed
    graph = runtime.get("agent_graph")
    if (not isinstance(graph, dict) or not isinstance(graph.get("agents"), dict)
            or not all(isinstance(agent, dict) for agent in graph["agents"].values())):
        return observed
    tracks = [{**t, "agent_threads": [dict(child) for child in rows(t.get("agent_threads"))]}
              for t in rows(session.get("turns"))]
    bind_native(tracks, graph, names or {})
    return list(session_events({"turns": tracks}))


def access_hints(session, *, limit=8, budget=1600):
    """Bound prompt cost. Prefer actual opens/executions over noisy search matches."""
    hints, seen = [], set()
    for row in sorted(session_events(session), key=lambda r: r["action"] == "search"):
        key = (row["name"], row["path"], row.get("version"), row["action"])
        if key in seen:
            continue
        seen.add(key)
        hint = {k: row[k] for k in ("name", "path", "action", "turn", "scope", "event_id", "version", "thread")
                if row.get(k)}
        size = len(json.dumps(hint, ensure_ascii=False))
        if size > budget:
            continue
        hints.append(hint)
        budget -= size
        if len(hints) >= limit:
            break
    return hints
