"""Collect file-level observations without changing Replay inputs, Judge messages or release gates."""
from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Mapping

from teamevolver.client.file_access import add_receipt, file_kind
from teamevolver.skill_files import observe_record, rows

from ._util import stable_hash
from .artifacts import skill_treatment_members

_SCRIPT = re.compile(r"(?<![\w./-])((?:\.\.?/)*scripts/[\w./-]+)")


def _manifest(skill):
    return {row["path"]: row for row in rows((skill.get("bundle") or {}).get("files"))
            if file_kind(row.get("path")) and row.get("sha256")}


def _script_paths(path, entry):
    """Explicit script references provide a follow-up signal, not proof of causality."""
    text = entry.get("content")
    if entry.get("encoding", "utf-8") != "utf-8" or not isinstance(text, str):
        return set()
    return {posixpath.normpath(posixpath.join(posixpath.dirname(path), match) if match.startswith(".") else match)
            for match in _SCRIPT.findall(text[:100_000])}


def trace_files(treatment, messages, snapshot, turn):
    if not treatment or not messages:
        return []
    bindings, manifests, witnesses = [], {}, []
    mounts = snapshot.get("skill_mounts", {}) if isinstance(snapshot, Mapping) else {}
    for member in skill_treatment_members(treatment):
        name = member.get("name")
        if not name or not (manifest := _manifest(member)):
            continue
        ref = mounts.get(name) if isinstance(mounts, dict) else None
        remote = ref.get("skill_id") if isinstance(ref, dict) else None
        bindings.append({"skill_id": remote or name, "name": name})
        manifests[remote or name, None] = manifest
    if not bindings:
        return []
    tracks = defaultdict(lambda: {"tool_calls": [], "tool_results": []})
    for message in messages:
        key = str(message.get("session_thread_id") or "")
        record = tracks[key]
        for call in rows(message.get("tool_calls")):
            record["tool_calls"].append({**call, "session_thread_id": key})
        if message.get("role") == "tool":
            record["tool_results"].append(dict(message))
    for thread, record in tracks.items():
        for event in observe_record(record, bindings, manifests=manifests):
            # The branch, not a temporary MA upload version, identifies the treatment.
            # Keep no raw file text/commands or private host paths in these receipts.
            entry = manifests[event["skill_id"], None][event["path"]]
            receipt = {k: event[k] for k in ("name", "path", "action", "scope", "event_id", "line") if k in event}
            receipt.update(turn=turn, thread=thread, file_sha256=entry["sha256"])
            if not add_receipt(witnesses, receipt):
                break
    return witnesses


def _observed(side, name, path, item):
    if not item:
        return {"state": "absent"}
    matches, followup = [], None
    scripts = _script_paths(path, item)
    for event in rows(side.get("skill_file_events")):
        if event.get("name") != name:
            continue
        if (event.get("path") == path and event.get("file_sha256") == item["sha256"]
                and event.get("action") in ("read", "search", "execute")):
            matches.append(event)
        elif event.get("action") == "execute" and event.get("path") in scripts and any(
            m["action"] == "read" and m.get("thread") == event.get("thread") for m in matches
        ):
            followup = event
    if not matches:
        return {"state": "unknown"}
    strongest = max(matches, key=lambda e: ("search", "read", "execute").index(e["action"]))
    value = {"state": strongest["action"], "event_id": strongest.get("event_id"), "turn": strongest.get("turn"),
             "scope": strongest.get("scope"), "thread": strongest.get("thread", "")}
    if followup:
        value.update(followup_path=followup["path"], followup_event_id=followup.get("event_id"))
    return value


def _identity(case):
    """Detect input re-use across different Session IDs without hashing generated answers."""
    p = case.get("provenance") or {}
    session = p.get("session_snapshot") or {}
    runtime = p.get("source_runtime_context") or session.get("runtime_context") or {}
    prompts = [" ".join(t["prompt_text"].split()) for t in rows(session.get("turns"))
               if isinstance(t.get("prompt_text"), str) and t["prompt_text"].strip()]
    if not prompts and isinstance(case.get("query"), str) and case["query"].strip():
        prompts = [" ".join(case["query"].split())]
    materials = sorted({m["sha256"] for m in rows(case.get("materials") or session.get("source_materials"))
                        if isinstance(m.get("sha256"), str) and m["sha256"]})
    tokens = set()
    if prompts:
        tokens.add(("inputs", stable_hash([prompts, materials])))
    for field in ("client_source_id", "source_session_id", "formal_session_id"):
        if runtime.get(field) and isinstance(runtime[field], str):
            tokens.add((field, runtime[field]))
    return tokens


def _origin(case, sources):
    provenance = case.get("provenance") or {}
    keys = [provenance.get("session_id"), *(provenance.get("session_ids") or [])]
    ids = {s for s in keys if isinstance(s, str) and s}
    if provenance.get("replay_selection") == "historical":
        if not ids or not sources:
            return "historical"
        return "overlap" if sources & ids else "other_session"
    return "source" if sources & ids or provenance.get("replay_selection") == "current" else "unknown"


def file_impact(job, cases, results):
    """Report paired observations, never divide a whole treatment's delta among its files."""
    before, after = job.get("current_skill") or {}, job.get("candidate_skill") or {}
    name = after.get("name") or job.get("skill_name")
    if not name:
        return {}
    if before.get("skills") or after.get("skills"):
        old_members = {s.get("name"): s for s in rows(before.get("skills"))}
        new_members = {s.get("name"): s for s in rows(after.get("skills"))}
        before, after = old_members.pop(name, {}), new_members.pop(name, {})
        if not after or old_members != new_members:
            return {}  # Another Skill changed. Even a one-file target diff isn't an isolated treatment.
    base, candidate = _manifest(before), _manifest(after)
    changed = sorted(p for p in base.keys() | candidate.keys()
                     if base.get(p, {}).get("sha256") != candidate.get(p, {}).get("sha256"))
    if not changed:
        return {}

    def all_files(item):
        return {f.get("path"): f.get("sha256") for f in rows((item.get("bundle") or {}).get("files"))}

    old, new = all_files(before), all_files(after)
    count = sum(old.get(p) != new.get(p) for p in old.keys() | new.keys())
    single = (count == 1 and bool(base) and before.get("name") == name and not after.get("ma_routing_merge"))
    sources = set(job.get("session_ids") or [])
    # Treat replay of the same task under a different ID as supporting evidence only once.
    # Never claim that a separate input is an independently held-out user.
    seen_inputs = set()
    for source_case in cases:
        if _origin(source_case, sources) == "source":
            seen_inputs.update(_identity(source_case))
    source_known = bool(seen_inputs)
    transfer = {"candidate": 0, "baseline": 0, "tie": 0, "undetermined": 0}
    grouped = []
    for case in cases:
        cid = case["case_id"]
        if cid not in results or case.get("skill_ids") and name not in case["skill_ids"]:
            continue
        result = results.get(cid) or {}
        pairs = result.get("cases") or []
        pair = pairs[0] if len(pairs) == 1 else {}
        origin = _origin(case, sources)
        keys = _identity(case)
        if origin == "other_session" and keys & seen_inputs:
            origin = "reused_input"
        if origin in {"overlap", "reused_input", "other_session"}:
            seen_inputs.update(keys)
        comparison = result.get("comparison") or {}
        comparable = (job.get("validation_method", "full_ab") == "full_ab"
                      and result.get("baseline_mode") != "original_session" and result.get("status") == "evaluated"
                      and comparison.get("winner") in ("candidate", "tie", "baseline")
                      and all((pair.get(side) or {}).get("ok") for side in ("baseline", "candidate")))
        checks = []
        for path in changed[:64]:
            a = _observed(pair.get("baseline") or {}, name, path, base.get(path))
            b = _observed(pair.get("candidate") or {}, name, path, candidate.get(path))
            seen = any(r["state"] in ("read", "execute") for r in (a, b))
            signal = ("combined" if not single else "uncontrolled" if not comparable else "unobserved"
                      if not seen else comparison["winner"])
            checks.append({"path": path, "baseline": a, "candidate": b, "signal": signal})
        if single and source_known and keys and origin == "other_session":
            signal = checks[0]["signal"]
            transfer[signal if signal in transfer else "undetermined"] += 1
        grouped.append({"case_id": cid, "origin": origin, "files": checks})
    if not grouped:
        return {}
    return {"skill_name": name, "changed_count": count, "reported_count": min(len(changed), 64), "cases": grouped,
            **({"other_inputs": transfer} if any(transfer.values()) else {})}
