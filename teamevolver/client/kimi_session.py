"""Kimi Code 2.x local agent wire journal adapter."""

import re
from itertools import islice
from pathlib import Path

from . import transcripts as tx
from .local import atomic_json, profile_key, read_json

SESSION_DIR = re.compile(r"session_[A-Za-z0-9_-]{1,150}")
MAX_WORKSPACES = 1000
MAX_SESSIONS = 2500


def wire_path(path, ident, root=None):
    path = Path(path)
    if path.name != "wire.jsonl" or path.parent.name != "main" or path.parents[1].name != "agents":
        return None
    if path.parents[2].name != ident:
        return None
    if root is not None:
        if not path.is_relative_to(root) or len(path.relative_to(root).parts) != 5:
            return None
    return path


def session_state(path, ident):
    path = wire_path(path, ident)
    if path is None:
        return {}
    state_file = path.parents[2] / "state.json"
    if state_file.is_symlink() or not state_file.is_file():
        return {}
    stamp = state_file.stat()
    if stamp.st_nlink != 1 or stamp.st_size > 1024 * 1024:
        return {}
    state = tx.obj(read_json(state_file, {}))
    cwd = state.get("cwd")
    if (state.get("id") == ident and state.get("version") == 2 and state.get("clientKind") in {"cli", "desktop"}
            and isinstance(cwd, str) and Path(cwd).is_absolute()):
        return state
    return {}


def _desktop_watch(profile, cfg):
    from . import capture

    root = capture.source_roots("kimi-code", cfg)[0].resolve()
    path = profile_key(profile) / "kimi-desktop-watch.json"
    binding = [str(root), *[cfg[k] for k in ("url", "tenant", "user_id")]]
    state = tx.obj(read_json(path, {}))
    return root, path, binding, state if state.get("binding") == binding else {}


def desktop_start(profile, cfg, now):
    """A newly introduced reader never backfills pre-existing Desktop turns."""
    from . import capture

    _, _, _, state = _desktop_watch(profile, cfg)
    return max(state.get("since", now), capture.watch_start(cfg, "kimi-code"))


def discover_desktop(profile, cfg, now):
    """Watch native Desktop journals; CLI remains owned by the verified Stop Hook."""
    from . import capture

    runtime = "kimi-code"
    if not capture._runtime_auto(cfg, runtime):
        return {}
    root, state_path, binding, state = _desktop_watch(profile, cfg)
    if not state:
        state = {"binding": binding, "since": now, "files": {}}
        atomic_json(state_path, state)
    if not root.is_dir():
        return {}
    previous = state["files"]
    start = max(state["since"], capture.watch_start(cfg, runtime), now - capture.MAX_WAIT_SECONDS)
    retained, visited = {}, 0
    try:
        for workspace in islice(root.iterdir(), MAX_WORKSPACES):
            if not workspace.is_dir() or workspace.is_symlink():
                continue
            for folder in islice(workspace.iterdir(), MAX_SESSIONS):
                if not SESSION_DIR.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                    continue
                visited += 1
                if visited > MAX_SESSIONS:
                    break
                try:
                    source = folder / "agents/main/wire.jsonl"
                    if source != source.resolve() or not source.is_file():
                        continue
                    st = source.stat()
                    if st.st_nlink != 1 or st.st_mtime < start or not 0 < st.st_size <= tx.MAX_SOURCE:
                        continue
                    header = session_state(source, folder.name)
                    if header.get("clientKind") != "desktop":
                        continue
                    rule = capture.project_rule(profile, header["cwd"], runtime=runtime)
                    if not rule or st.st_mtime < rule[1]:
                        continue
                    mark = capture._marker(cfg, runtime, folder.name, rule)
                    key, stamp = str(source), [st.st_mtime_ns, st.st_size, mark]
                    if previous.get(key) == stamp:
                        retained[key] = stamp
                    else:
                        with capture.exclusive(profile_key(profile) / "inbox.lock", wait=True):
                            if capture._queue(profile, cfg, runtime, source, folder.name, rule):
                                retained[key] = stamp
                except (OSError, ValueError, TypeError):
                    continue
            if visited > MAX_SESSIONS:
                break
    except OSError:
        return {"kimi_desktop_scan_unavailable": 1}
    if previous != retained:
        atomic_json(state_path, {**state, "files": retained})
    return {"kimi_desktop_scan_limited": 1} if visited > MAX_SESSIONS else {}


def parse(path, rows, ident):
    path = Path(path)
    state = session_state(path, ident)
    if not state:
        return []
    cwd = state["cwd"]

    turns = _parse_rows(rows, cwd, "main")
    if turns:
        _children(path, state, rows, turns, cwd)
    if state["clientKind"] == "desktop":
        for turn in turns:
            turn.capture_source = "native-trajectory"  # Also accepted by deployed Session v2 validators.
    return turns


def _parse_rows(rows, cwd, agent, *, delegated_prompt=None):
    turns, active, step_text, final_steps = [], {}, {}, set()
    call_parents = {}
    local = False
    for row in rows:
        if row.get("agentId") != agent:
            continue
        kind, at = row.get("type"), tx.timestamp(row.get("time"))
        if kind == "environment.set_binding":
            local = row.get("environmentId") == "local"
            active.clear()
            step_text.clear()
            final_steps.clear()
            call_parents.clear()
        if not local:
            continue
        origin = tx.obj(row.get("origin"))
        if kind == "turn.prompt" and (origin.get("kind") == "user" and delegated_prompt is None or
                                      (delegated_prompt and origin == {"kind": "system_trigger", "name": "subagent"})):
            native_id = row.get("turnId")
            prompt = delegated_prompt or tx.text_blocks(row.get("input"))
            if type(native_id) is int and native_id >= 0 and prompt and at:
                key = str(native_id)
                if key in active:
                    active[key] = None
                else:
                    active[key] = tx.Turn(key, at, cwd, [prompt])
        elif kind == "context.append_loop_event":
            event = tx.obj(row.get("event"))
            event_type, call_id = event.get("type"), event.get("toolCallId")
            if event_type == "tool.result":
                parent = event.get("parentUuid")
                pair = call_parents.get(parent) if isinstance(parent, str) else None
                if pair and pair[1] == call_id and (turn := active.get(pair[0])):
                    result = tx.obj(event.get("result"))
                    if "output" in result or "error" in result or result.get("isError"):
                        output = result.get("output", result.get("error", result.get("message", "")))
                        turn.result(call_id, tx.tool_result_content(output),
                                    bool(result.get("error") or result.get("isError")))
                continue
            key = str(event.get("turnId"))
            if not (turn := active.get(key)):
                continue
            if event_type == "step.begin":
                step_text[key] = []
                final_steps.discard(key)
                turn.observe_model(event.get("model"))
            elif event_type == "tool.call":
                turn.call(call_id, event.get("name"), event.get("args", event.get("argsRaw")))
                uuid = event.get("uuid")
                if isinstance(uuid, str):
                    call_parents[uuid] = key, call_id
            elif event_type == "content.part":
                part = tx.obj(event.get("part"))
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    step_text.setdefault(key, []).append(part["text"])
            elif event_type == "step.end":
                turn.observe_model(event.get("model"))
                if event.get("finishReason") == "end_turn":
                    final_steps.add(key)
        elif kind == "turn.ended":
            key = str(row.get("turnId"))
            turn = active.pop(key, None)
            if turn and key in final_steps and row.get("reason") == "completed" and at >= turn.start:
                turn.observe_model(tx.obj(row.get("replyModel")).get("model"))
                turn.response = "\n".join(step_text.get(key, []))
                turn.completed = at
                if turn.response and set(turn.calls) <= set(turn.results):
                    turns.append(turn)
            final_steps.discard(key)
            step_text.pop(key, None)
    return turns


def _children(path, state, rows, turns, cwd):
    from .agent_threads import _attach, _dict, _prompt, _read, _successful

    agents = tx.obj(state.get("agents"))
    links, complete = {}, {}
    for row in rows:
        ident = row.get("subagentId")
        if not isinstance(ident, str) or not re.fullmatch(r"agent-\d{1,10}", ident):
            continue
        if row.get("type") == "subagent.spawned" and row.get("parentAgentId") == "main":
            call = row.get("parentToolCallId")
            if isinstance(call, str) and call:
                links[call] = row
        elif row.get("type") == "subagent.completed":
            complete[ident] = tx.timestamp(row.get("time"))
    for parent in turns:
        for call, (tool, args) in parent.calls.items():
            spawn = links.get(call)
            if tool != "Agent" or spawn is None or _successful(parent, call) is None:
                continue
            ident = spawn["subagentId"]
            profile = tx.obj(agents.get(ident))
            if (not complete.get(ident) or profile.get("type") != "sub" or profile.get("parentAgentId") != "main"):
                parent.waiting_for_children = True
                continue
            prompt = _prompt(_dict(args), "prompt")
            if not prompt:
                continue
            journal = path.parents[1] / ident / "wire.jsonl"
            parts = _parse_rows(_read(journal, path.parents[1].resolve()), cwd, ident, delegated_prompt=prompt)
            label = spawn.get("subagentName") or tx.obj(profile.get("labels")).get("profileName") or "Subagent"
            if not _attach(parent, cwd, ident, str(label), call, parts, prompt, finished=complete[ident]):
                parent.waiting_for_children = True
