"""Attach delegated work only through checked native identities and an authorized parent turn."""

import json
import re
from pathlib import Path

from . import transcripts as tx
from .local import ClientError, fingerprint

_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")
MAX_THREADS = 128
GRACE_SECONDS = 20 * 60


def _dict(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return tx.obj(value)


def _identity(value):
    return value if isinstance(value, str) and _ID.fullmatch(value) else None


def _successful(turn, call):
    result = turn.results.get(call)
    return result[0] if result and not result[1] else None


def _prompt(args, *keys):
    return next((args[k] for k in keys if isinstance(args.get(k), str) and args[k].strip()), "")


def _scoped(turn, root):
    try:
        return all(isinstance(p, str) and Path(p).is_absolute() and Path(p).resolve().is_relative_to(root)
                   for p in {turn.cwd, *turn.paths})
    except (OSError, ValueError):
        return False


def _read(path, root, runtime=None):
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file():
            return []
        stat = path.stat()
        if stat.st_nlink != 1 or stat.st_size > tx.MAX_SOURCE:
            return []
        return tx.source_records(path, runtime=runtime)
    except (OSError, ValueError, RuntimeError):
        return []


def _attach(parent, root, identifier, name, call, turns, prompt, *, started=0, finished=None):
    """Keep only completed local work; a second, unattributed run of the child is not guessed."""
    if not turns or len(parent.children) >= MAX_THREADS:
        return False
    lower, upper = max(parent.start, started), finished or parent.completed
    eligible = [t for t in turns if t.start >= lower and t.completed >= t.start and t.completed <= upper
                and t.response and _scoped(t, root)]
    for t in eligible[:MAX_THREADS - len(parent.children)]:
        if not any(t.prompts) and prompt:
            t.prompts = [prompt]
        if not any(t.prompts):
            continue
        parent.children.append(tx.AgentThread(identifier, name, call, t))
    return bool(eligible)


def codex_rollout(source, rows, session_id, turns, allowed_root):
    from .trae_cli import identifier as rollout_identifier

    # The parent file is stored in year/month/day. The child file may be
    # created just after midnight. Find exact suffixes; do not read unrelated files.
    dated = (len(source.parents) > 3 and len(source.parents[2].name) == 4
             and all(p.name.isdecimal() for p in source.parents[:3]))
    roots = source.parents[3] if dated else source.parent
    locale = roots.resolve()
    linked, memory = {}, {}
    seen = set()
    for parent in turns:
        if not _scoped(parent, allowed_root):
            continue
        if len(parent.children) >= MAX_THREADS:
            continue
        for call, (name, arguments) in parent.calls.items():
            if name not in {"spawn_agent", "send_input"}:
                continue
            args = _dict(arguments)
            if (value := _successful(parent, call)) is None:
                continue
            result = _dict(value)
            if name == "spawn_agent":
                ident = _identity(result.get("agent_id"))
                if ident:
                    linked.setdefault(ident, result.get("nickname") or args.get("agent_type") or "Subagent")
            else:
                ident = _identity(args.get("id") or args.get("agent_id"))
                if ident not in linked:
                    continue
            if ident is None or ident == session_id or not re.fullmatch(r"[0-9a-fA-F-]{36}", ident):
                continue
            candidates = [p for p in roots.glob(f"*/*/*/rollout-*-{ident}.jsonl")
                          if rollout_identifier(p) == ident]
            if roots == source.parent:
                candidates.extend(p for p in roots.glob(f"rollout-*-{ident}.jsonl") if rollout_identifier(p) == ident)
            if len(candidates) != 1:
                if name == "spawn_agent":
                    parent.waiting_for_children = True
                continue
            if ident not in memory:
                try:
                    memory[ident] = tx.codex(_read(candidates[0], locale), ident, parent=session_id)
                except ClientError:
                    memory[ident] = []
            prompt = _prompt(args, "message", "prompt")
            subs = [t for t in memory[ident] if (ident, t.key) not in seen]
            before = len(parent.children)
            attached = _attach(parent, allowed_root, ident, str(linked[ident]), call, subs, prompt)
            if not attached and name == "spawn_agent" and (not subs or any(_scoped(t, allowed_root) for t in subs)):
                parent.waiting_for_children = True
            seen.update((ident, child.turn.key) for child in parent.children[before:])


def claude_transcript(source, rows, session_id, turns, allowed_root):
    directory = source.parent / session_id / "subagents"
    if source.name != f"{session_id}.jsonl" or directory.is_symlink():
        return
    linked, finished = {}, {}
    for row in rows:
        result = tx.obj(row.get("toolUseResult"))
        ident = _identity(result.get("agentId"))
        if row.get("sessionId") != session_id or row.get("isSidechain"):
            continue
        content = tx.obj(row.get("message")).get("content")
        if (row.get("turnOrigin") == "task_notification"
                and tx.obj(row.get("origin")).get("kind") == "task-notification"):
            text = tx.text_blocks(content)
            marker = re.match(r"<task-notification>\s*<task-id>([^<]+)</task-id>\s*"
                              r"<tool-use-id>([^<]+)</tool-use-id>\s*"
                              r"(?:<output-file>[^<]+</output-file>\s*)?<status>completed</status>", text)
            if marker:
                finished[(marker[1], marker[2])] = tx.timestamp(row.get("timestamp"))
        if not ident:
            continue
        calls = [b.get("tool_use_id") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"
                 and not b.get("is_error")] if isinstance(content, list) else []
        if len(calls) == 1 and isinstance(calls[0], str) and result.get("status") in {"completed", "async_launched"}:
            linked[calls[0]] = result
    for parent in turns:
        if not _scoped(parent, allowed_root):
            continue
        for call, (name, args) in parent.calls.items():
            if name not in {"Agent", "Task"} or call not in linked or _successful(parent, call) is None:
                continue
            item = linked[call]
            ident, args = item["agentId"], _dict(args)
            prompt = _prompt(args, "prompt") or _prompt(item, "prompt")
            if not prompt:
                continue
            raw = _read(directory / f"agent-{ident}.jsonl", source.parent.resolve())
            subturns = _claude_agent(raw, session_id, ident, prompt)
            end = finished.get((ident, call), parent.completed)
            attached = _attach(parent, allowed_root, ident, str(args.get("subagent_type") or "Subagent"), call,
                               subturns, prompt, finished=end)
            if not attached:
                if not subturns or any(_scoped(turn, allowed_root) for turn in subturns):
                    parent.waiting_for_children = True


def _claude_agent(rows, session_id, ident, prompt):
    # The sidecar is explicitly identified; isSidechain can change during a
    # continued subagent run. Prefer exact agent ID over that display flag.
    relevant = [r for r in rows if r.get("sessionId") == session_id and r.get("agentId") == ident
                and r.get("type") in {"user", "assistant"} and not r.get("isMeta")]
    if not relevant:
        return []
    first = relevant[0]
    message = tx.text_blocks(tx.obj(first.get("message")).get("content"))
    if first.get("type") != "user" or message.strip() != prompt.strip():
        return []
    # Stop reason is meaningful in the last assistant row. Never promote a
    # streaming preamble or a handoff to another tool into a terminal reply.
    terminal = relevant[-1]
    if (terminal.get("type") != "assistant" or terminal.get("isApiErrorMessage") or
            tx.obj(terminal.get("message")).get("stop_reason") not in {"end_turn", "stop_sequence"}):
        return []
    sanitized = [{**r, "isSidechain": False} for r in relevant]
    return tx.claude(sanitized, session_id)


def deepseek_journal(source, rows, session_id, turns, allowed_root):
    directory = source.parent.parent.resolve()
    completed = {}
    for row in rows:
        if row.get("type") != "user/message":
            continue
        data = tx.obj(row.get("data"))
        notice = tx.obj((tx.obj(data.get("message")) or data).get("source"))
        if notice.get("kind") == "subagent-settled" and notice.get("stopReason") == "completed":
            if ident := _identity(notice.get("senderSessionId")):
                completed.setdefault(ident, tx.timestamp(row.get("time")))
    for parent in turns:
        if not _scoped(parent, allowed_root):
            continue
        for expected in parent.delegations:
            ident = _identity(expected.get("id"))
            call = expected.get("call")
            if not ident or _successful(parent, call) is None or call not in parent.calls:
                continue
            _, args = parent.calls[call]
            files = [p for p in (directory / ident).glob("session*.jsonl*")
                     if re.fullmatch(r"session(?:\.v\d+)?\.jsonl(?:\.zstd)?", p.name)]
            if not files:
                parent.waiting_for_children = True
                continue
            file = max(files, key=lambda p: int(re.search(r"\.v(\d+)", p.name)[1]) if ".v" in p.name else 0)
            raw = _read(file, directory, "deepseek-harness")
            head = tx.harness_header(raw[0]) if raw else {}
            if not expected.get("created") or head.get("createdAt") != expected["created"]:
                continue
            parts = tx.deepseek(raw, ident, parent=session_id)
            attached = _attach(parent, allowed_root, ident, str(expected.get("name") or "Subagent"), call, parts,
                               _prompt(_dict(args), "prompt", "description"), started=tx.timestamp(expected["created"]),
                               finished=completed.get(ident))
            if not attached and (not parts or any(_scoped(t, allowed_root) for t in parts)):
                parent.waiting_for_children = True


_BUDDY_CHILD = re.compile(r"(?m)^(?:\[Agent ID: (agent-[a-zA-Z0-9_-]{1,80})\]|"
                          r"task_id: (agent-[a-zA-Z0-9_-]{1,80}))\s*$")


def workbuddy_journal(source, rows, session_id, turns, allowed_root):
    if source.name != f"{session_id}.jsonl":
        return
    bounds = {}
    for row in rows:
        if row.get("type") != "function_call_result" or row.get("sessionId") != session_id:
            continue
        if row.get("status") == "completed" and row.get("name") in {"Agent", "Task"}:
            call = row.get("callId") or row.get("call_id")
            if isinstance(call, str):
                bounds[call] = tx.timestamp(row.get("timestamp"))
    directory = source.parent / session_id / "subagents"
    for parent in turns:
        if not _scoped(parent, allowed_root):
            continue
        for call, (name, args) in parent.calls.items():
            if name not in {"Agent", "Task"} or not isinstance(text := _successful(parent, call), str):
                continue
            ids = {a or b for a, b in _BUDDY_CHILD.findall(text)}
            if len(ids) != 1:
                continue
            ident = ids.pop()
            raw = _read(directory / f"{ident}.jsonl", source.parent.resolve())
            if not raw:
                parent.waiting_for_children = True
                continue
            child_session = _identity(raw[0].get("sessionId"))
            if not child_session or child_session == session_id:
                continue
            kids = tx.workbuddy(raw, child_session, fallback_cwd=parent.cwd)
            prompt = _prompt(_dict(args), "prompt", "message")
            label = _dict(args).get("subagent_type") or "Subagent"
            if not _attach(parent, allowed_root, ident, str(label), call, kids, prompt,
                           finished=max(parent.completed, bounds.get(call, 0))):
                parent.waiting_for_children = True


def enrich(runtime, source, rows, ident, turns, *, root=None):
    adapter = {"codex": codex_rollout, "trae": codex_rollout, "claude-code": claude_transcript,
               "qoder": claude_transcript, "deepseek-harness": deepseek_journal,
               "workbuddy": workbuddy_journal}.get(runtime)
    if not adapter or not turns or not root:
        return turns
    adapter(source, rows, ident, turns, Path(root).resolve())
    return turns


def filter_targets(turn, owns):
    """An unrelated outlet for a subagent need not suppress the main turn."""
    all_paths = set()
    children = []
    for child in turn.children:
        paths = {child.turn.cwd, *child.turn.paths}
        if all(owns(path) for path in paths):
            children.append(child)
            all_paths.update(paths)
            all_paths.update(filter_targets(child.turn, owns))
    turn.children = children
    return all_paths


def ready_prefix(turns, now):
    end = next((i for i, t in enumerate(turns) if t.waiting_for_children and now - t.completed < GRACE_SECONDS),
               len(turns))
    return turns[:end]


def mark_unavailable(turns):
    for turn in turns:
        if turn.waiting_for_children and "delegated-trace-unavailable" not in turn.capture_gaps:
            turn.capture_gaps.append("delegated-trace-unavailable")
        mark_unavailable(child.turn for child in turn.children)


def has_child_gap(turns):
    return any(t.waiting_for_children or has_child_gap(child.turn for child in t.children) for t in turns)


def wire_threads(source, parent, tool_content, known, catalog, agents):
    """Use the same Skill observer for each caller, without copying its tools to the parent."""
    threads = []
    def project(child, parent_id):
        if len(threads) >= MAX_THREADS:
            return
        agent_id = fingerprint(source, child.identifier)
        child_id = child_identity(source, child)
        skills = catalog(child.turn) if catalog else []
        agent = agents.setdefault(agent_id, {"name": tx.clean(child.name)[:160], "skills": []})
        row = tx.adapt_turn(child.turn, len(threads) + 1, tool_content, known, catalog=skills)
        for skill in [*skills, *tx.pinned_skill_refs(row)]:
            if skill not in agent["skills"]:
                agent["skills"].append(skill)
        threads.append({**row, "session_thread_id": child_id, "agent_id": agent_id, "agent_name": agent["name"],
                        "parent_tool_call_id": tx.clean(child.parent_call_id), "trace_id": child_id,
                        **({"parent_session_thread_id": parent_id} if parent_id else {})})
        for nested in child.turn.children:
            project(nested, child_id)
    for child in parent.children:
        project(child, "")
    return threads


def child_identity(source, child):
    return fingerprint(fingerprint(source, child.identifier), child.turn.key)


def trim_tool_text(payload):
    """Reserve room for all call/result identities when one turn exceeds the wire limit."""
    records = [record for turn in payload["turns"] for record in [turn, *turn.get("agent_threads", [])]]
    for limit in (8000, 2000, 500, 100):
        for record in records:
            truncated = False
            for call in record.get("tool_calls", []):
                truncated |= _trim(call.get("function") or {}, "arguments", limit)
            for result in record.get("tool_results", []):
                truncated |= _trim(result, "content", limit)
            if truncated:
                calls = {c["id"] for c in record.get("tool_calls", [])}
                unpaired = len(calls - {r["tool_call_id"] for r in record.get("tool_results", [])})
                capture = record.setdefault("capture", {"source": "native-trajectory", "unpaired_tool_calls": unpaired})
                capture["status"] = "partial"
                gaps = capture.setdefault("gaps", [])
                if "tool-content-truncated" not in gaps:
                    gaps.append("tool-content-truncated")
        try:
            tx.check_size(payload)
        except tx.PayloadTooLarge:
            continue
        return
    tx.check_size(payload)


def _trim(record, key, limit):
    text = record.get(key)
    if isinstance(text, str) and len(text) > limit:
        record[key] = text[:limit] + "\n[truncated by TE transport limit]"
        return True
    return False
