"""Observe local TRAE command hooks and enterprise QwenWork HTTP hooks."""

import os
import re
import time
from pathlib import Path

from . import hook_generations as generations
from . import transcripts as tx
from .local import ClientError, atomic_json, capture_policy, fingerprint, profile_key, read_json

RUNTIMES = {"trae", "qwenwork"}
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop")
TRAE_CLI_EVENTS = (*EVENTS, "PostToolUseFailure", "Interrupt")
IDENT = re.compile(r"[A-Za-z0-9._-]{1,160}")
MAX_ACTIVE = 500
ACTIVE_TTL = 72 * 3600
DELIVERY_GRACE = 30
TRAE_IDE_REVIEW = (
    "在 TRAE 设置 → Hooks 中审阅并启用「已配置的 Hooks」开关；项目 Hook 还需要信任该项目目录。"
    "若已有 hooks.json 但界面只显示「创建」，请先执行「开发人员: 重新加载窗口」，再打开对应页签。"
    "不要重新创建或覆盖已有文件，也不要关闭沙箱。"
)
TRAE_VERIFY_HOOK = "新开已授权会话，回读 TE 归档以核对原生 Hook；仅写入配置不表示 Hook 已执行。"


def _groups(path):
    doc = read_json(path, {})
    if not isinstance(doc, dict) or doc.get("version", 1) != 1 or not isinstance(doc.get("hooks", {}), dict):
        raise ClientError("Existing TRAE hooks.json is not a version 1 Hook configuration")
    return doc, doc.setdefault("hooks", {})


def _handler(command):
    return {"type": "command", "command": command, "timeout": 10}


def trae_cli_path():
    home = Path(os.environ.get("TRAE_HOME") or Path.home() / ".trae").expanduser()
    return Path(os.environ.get("TRAECLI_HOME") or home / "cli").expanduser() / "hooks.json"


def trae_project_path(project):
    project = Path(project).resolve()
    settings = project / ".trae"
    if settings.is_symlink():
        raise ClientError("TRAE project Hook directory is a symlink; use the actual workspace settings")
    return settings / "hooks.json"


def trae_project_hooks(profile, command):
    """Configured project Hooks are distinct from observed native delivery."""
    paths = []
    for root in sorted(capture_policy(profile, runtime="trae")):
        try:
            path = trae_project_path(root)
            if not path.is_symlink() and hook_present(path, command):
                paths.append(str(path))
        except (OSError, ValueError, TypeError):
            continue
    return paths


def install(path, command, *, remove, cli=False):
    if path.is_symlink():
        raise ClientError("TRAE hooks.json is a symlink; specify its actual path")
    doc, hooks = _groups(path)
    entry = _handler(command)
    changed = False
    for event in TRAE_CLI_EVENTS if cli else EVENTS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ClientError(f"Existing TRAE {event} hooks are not a list")
        if remove:
            updated = []
            for group in groups:
                items = tx.obj(group).get("hooks")
                if isinstance(items, list) and entry in items:
                    left = [item for item in items if item != entry]
                    if left:
                        updated.append({**group, "hooks": left})
                else:
                    updated.append(group)
        else:
            updated = groups if any(_has(g, entry) for g in groups) else [
                *groups, {"hooks": [entry]},
            ]
        if updated != groups:
            changed = True
            if updated:
                hooks[event] = updated
            else:
                hooks.pop(event, None)
    if changed:
        atomic_json(path, doc)


def hook_present(path, command, *, cli=False):
    _, hooks = _groups(path)
    return all(any(_has(group, _handler(command)) for group in hooks.get(event, []))
               for event in (TRAE_CLI_EVENTS if cli else EVENTS))


def _has(group, entry):
    hooks = tx.obj(group).get("hooks")
    return isinstance(hooks, list) and entry in hooks


def _active_path(profile, runtime, ident):
    return profile_key(profile) / "desktop-hook-active" / f"{runtime}-{fingerprint(ident)}.json"


def _native_path(path, turn):
    return path.with_name(path.stem + "-" + fingerprint(turn) + ".json") if turn else path


def _trae_result_owner(path, state, base, event, common, agent, at, marker):
    """An IDE result without a turn ID can finish an earlier queued generation."""
    call_id, tool = event.get("tool_use_id"), event.get("tool_name")
    if not isinstance(call_id, str) or not call_id or not isinstance(tool, str):
        return None
    states = [(path, state)]
    for history in path.parent.glob(path.stem + "-*.json"):
        prior = read_json(history, {})
        if (prior.get("completed") and at - prior.get("seen", 0) <= ACTIVE_TTL
                and all(prior.get(k) == v for k, v in common.items())):
            states.append((history, prior))
    matches = {}
    for journal, turn in states:
        generation = turn.get("generation")
        if (not generation or turn.get("ambiguous") or turn.get("cancelled")
                or at - turn.get("seen", 0) > ACTIVE_TTL or (agent and turn.get("agent") != agent)):
            continue
        key = marker(generation)
        if (base / "capture-cursors" / f"{key}.json").is_file():
            continue
        doc = read_json(base / "trae-generations" / f"{key}.json", {})
        call = tx.obj(doc.get("calls")).get(call_id)
        if (doc.get("id") == common["id"] and doc.get("generation") == generation
                and doc.get("cwd") == common["cwd"] and not doc.get("discarded")
                and isinstance(call, list) and len(call) == 2 and call[0] == tool):
            matches.setdefault(generation, (journal, turn))
    return next(iter(matches.values())) if len(matches) == 1 else None


def _paths(event, cwd):
    roots = event.get("workspace_roots") or []
    if not isinstance(roots, list) or len(roots) > 32:
        return None
    if not all(isinstance(path, str) and path and Path(path).is_absolute() for path in (cwd, *roots)):
        return None
    return sorted({str(Path(path).resolve()) for path in roots} - {str(Path(cwd).resolve())})


def _text(value):
    if isinstance(value, str):
        return value
    return tx.text_blocks(value)


def _text_hash(value):
    return fingerprint(" ".join(value.split()))


def _event(event, kind):
    if kind == "UserPromptSubmit":
        return {"prompt": _text(event.get("prompt"))}
    if kind in {"Stop", "Interrupt"}:
        if kind == "Interrupt" or event.get("cancelled") or event.get("aborted") or event.get("error"):
            return {"status": "cancelled"}
        reply = _text(event.get("last_assistant_message")) or _text(event.get("text_content"))
        return {"status": "completed", "text": reply} if reply.strip() else None
    args = event.get("tool_input")
    info = {"tool_use_id": event.get("tool_use_id"), "tool_name": event.get("tool_name"), "tool_input": args}
    if kind == "PostToolUseFailure":
        info["error"] = event.get("error", "")
    if kind == "PostToolUse":
        output = event.get("tool_response", event.get("tool_output"))
        obj = tx.obj(output)
        exit_code = obj.get("exit_code") if event.get("tool_name") == "RunCommand" else None
        error = (event.get("tool_success") is False or bool(event.get("is_error") or event.get("error"))
                 or bool(obj.get("is_error") or obj.get("isError"))
                 or obj.get("status") in ("error", "failed", "failure")
                 or (type(exit_code) is int and exit_code != 0))
        if output is None and error and isinstance(event.get("error"), str):
            output = event["error"]
        if output is None and not error:
            return info | {"hook_event_name": "PreToolUse"}  # A callback alone is not a tool receipt.
        info.update(tool_output=tx.tool_result_content(output) if output is not None else "", result_error=error)
    return info


def _prune(directory, now):
    entries = list(directory.glob("*.json"))
    for path in entries:
        if now - path.stat().st_mtime > ACTIVE_TTL:
            path.unlink(missing_ok=True)


def record(profile, cfg, runtime, raw, *, authorize, marker, queue, now=None):
    """Join an observed start/stop and individual tool IDs, without reading private stores."""
    at = time.time() if now is None else now
    kind, ident, cwd = raw.get("hook_event_name"), raw.get("session_id"), raw.get("cwd")
    if (kind not in (TRAE_CLI_EVENTS if runtime == "trae" else EVENTS) or raw.get("event", kind) != kind
            or not isinstance(ident, str)
            or not IDENT.fullmatch(ident) or raw.get("subagent_id") or not isinstance(cwd, str)
            or not Path(cwd).is_absolute()):
        return False
    cwd = str(Path(cwd).resolve())
    paths = _paths(raw, cwd)
    rule = authorize(cwd)
    if not rule or at < rule[1] or paths is None or not all(authorize(p) == rule for p in paths):
        return False
    native_turn = raw.get("turn_id")
    if native_turn is not None and (not isinstance(native_turn, str) or not IDENT.fullmatch(native_turn)):
        return False
    path = _active_path(profile, runtime, ident)
    journal = _native_path(path, native_turn) if kind != "SessionStart" else path
    state = read_json(journal, {})
    session = read_json(path, {}) if journal != path else state
    binding = [cfg[key] for key in ("url", "tenant", "user_id")]
    if runtime == "trae" and isinstance(raw.get("transcript_path"), str) and raw["transcript_path"]:
        from . import trae_cli

        source = Path(raw["transcript_path"]).expanduser()
        if (source.is_absolute() and source.is_file() and trae_cli.identifier(source) == ident and
                any(source.resolve().is_relative_to(root.resolve()) for root in trae_cli.paths(cfg))):
            return False  # TRAE CLI rollouts, not mirrored command callbacks, are authoritative.
    common = {"id": ident, "cwd": cwd, "rule": list(rule), "binding": binding}
    if any(state.get(key) != value for key, value in common.items()):
        state = {}
    if any(session.get(key) != value for key, value in common.items()):
        session = {}
    agent = raw.get("agent_id")
    agent = agent if isinstance(agent, str) and len(agent) <= 160 else None
    models = [value for value in (raw.get("model"), raw.get("model_name")) if isinstance(value, str) and value.strip()]
    if kind == "SessionStart":
        if agent:
            return False
        if state.get("generation") and not state.get("completed"):
            # A start/resume is not a completed earlier generation.
            state = {}
        _prune(path.parent, at)
        if not path.exists() and sum(1 for _ in path.parent.glob("*.json")) >= MAX_ACTIVE:
            return False
        atomic_json(path, {**common, **state, "model": models[0] if models else state.get("model"), "seen": at})
        return True

    # Successful tool callbacks may omit the turn ID on older IDE builds;
    # the recorded tool call ID is required before attaching those results.
    event = _event(raw, kind)
    if event is None:
        return False
    base = profile_key(profile)

    def mark(generation):
        return marker(cfg, runtime, ident, rule, generation)

    if runtime == "trae" and kind in {"PostToolUse", "PostToolUseFailure"} and not native_turn:
        owner = _trae_result_owner(path, state, base, event, common, agent, at, mark)
        if not owner:
            return False
        journal, state = owner
        if not all(authorize(p) == rule for p in state.get("paths", [])):
            return False
    if kind == "UserPromptSubmit":
        if not event["prompt"].strip():
            return False
        if not journal.exists():
            _prune(journal.parent, at)
            if sum(1 for _ in journal.parent.glob("*.json")) >= MAX_ACTIVE:
                return False
        prompt_hash = _text_hash(event["prompt"])
        if (state.get("generation") and state.get("native_turn") == native_turn
                and state.get("prompt_hash") == prompt_hash
                and (native_turn or not state.get("completed") and at - state.get("started", 0) < .5)):
            return True
        if runtime == "trae" and not native_turn and state.get("generation") and state.get("answer_hash"):
            # Current IDE callbacks can omit the turn ID. Keep the previous
            # completed generation matchable after the next prompt, without
            # retaining raw text or replacing a separately supplied native ID.
            prior = _native_path(path, state["generation"])
            _prune(prior.parent, at)
            if prior.exists() or sum(1 for _ in prior.parent.glob("*.json")) < MAX_ACTIVE:
                atomic_json(prior, state)
        generation = native_turn or ("hook-" + fingerprint(ident, at, state.get("generation"))[:32])
        state = {**common, "generation": generation, "native_turn": native_turn, "agent": agent,
                 "started": at, "seen": at, "prompt_hash": prompt_hash,
                 "model": models[0] if models else state.get("model") or session.get("model"), "paths": paths,
                 "ambiguous": bool(not native_turn and state.get("generation") and not state.get("completed")
                                   and at - state.get("seen", 0) <= ACTIVE_TTL)}
        atomic_json(journal, state)
    elif (not (generation := state.get("generation")) or (native_turn and state.get("native_turn") != native_turn)
          or at - state.get("seen", 0) > ACTIVE_TTL or (agent and state.get("agent") != agent)
          or state.get("ambiguous")):
        # No start, or interleaved unidentifiable turns. Never pair by guessing.
        if kind == "Stop" and state.get("ambiguous"):
            atomic_json(journal, {**state, "completed": at, "seen": at})
        return False

    key = mark(generation)
    if (base / "capture-cursors" / f"{key}.json").exists():
        return False
    if kind in {"PostToolUse", "PostToolUseFailure"} and not native_turn:
        old = read_json(base / f"{runtime}-generations" / f"{key}.json", {})
        if event.get("tool_use_id") not in tx.obj(old.get("calls")):
            return False  # An ID-less result needs an already observed call.
    if kind == "Stop" and event.get("status") == "completed":
        raw_model = raw.get("display_model_name")
        if not models and isinstance(raw_model, str) and raw_model.strip():
            models = [raw_model]
    event.update(hook_event_name="Stop" if kind == "Interrupt" else event.get("hook_event_name", kind),
                 model=models[0] if models else state.get("model"), observed_paths=paths)
    stored = generations.record(profile, cfg, rule, ident, generation, event, queue=queue, marker=key,
                                authorized_cwd=cwd, runtime=runtime, now=at)
    if stored or kind in {"Stop", "Interrupt"} and event.get("status") == "cancelled":
        state["seen"] = at
        if kind in {"Stop", "Interrupt"}:
            state["completed"] = at
            state["cancelled"] = event.get("status") != "completed"
            if runtime == "trae" and not native_turn and not state["cancelled"]:
                state["answer_hash"] = _text_hash(event["text"])
        atomic_json(journal, state)
    return stored


def match_report_rows(profile, cfg, runtime, ident, project, rule, rows, now):
    """Return proven native candidates; a start alone is only provisional."""
    if not isinstance(ident, str) or not IDENT.fullmatch(ident) or not isinstance(rows, list):
        return {}
    path = _active_path(profile, runtime, ident)
    states = [read_json(p, {}) for p in [path, *path.parent.glob(path.stem + "-*.json")]]
    binding = [cfg[k] for k in ("url", "tenant", "user_id")]
    states = [s for s in states if isinstance(s, dict) and s.get("binding") == binding]
    matches, matched = {}, set()
    from .capture import _marker

    for i, raw in enumerate(rows):
        row = tx.obj(raw)
        prompt, key = row.get("prompt_text"), row.get("turn_id")
        if not isinstance(prompt, str) or (key is not None and (not isinstance(key, str) or not IDENT.fullmatch(key))):
            continue
        expected = _text_hash(prompt)
        started = tx.timestamp(row.get("timestamp"))
        reply = row.get("response_text")
        answer = _text_hash(reply) if isinstance(reply, str) else None
        candidates = [state for state in states if state.get("generation") and not state.get("ambiguous")
                      and state.get("cwd") == str(project) and state.get("rule") == list(rule)
                      and state.get("prompt_hash") == expected and not state.get("cancelled")
                      and (key == state.get("native_turn") if key and state.get("native_turn") else
                           _matches_observation(state, runtime, key, started, answer, now))]
        if len(candidates) == 1 and (generation := candidates[0]["generation"]) not in matched:
            marker = _marker(cfg, runtime, ident, rule, generation)
            base = profile_key(profile)
            if (base / "capture-cursors" / f"{marker}.json").is_file():
                state = "accepted"
            elif candidates[0].get("completed") and (base / "capture-inbox" / f"{marker}.end.json").is_file():
                state = "queued"
            elif candidates[0].get("completed"):
                state = "missing"  # Rejected/missing terminal packet. Keep the original turn identity.
            else:
                state = "incomplete"
            matched.add(generation)
            matches[i] = (generation, marker, state)
    return matches


def _matches_observation(state, runtime, key, started, answer, now):
    if started and abs(started - state.get("started", 0)) > 5:
        return False
    if runtime == "trae" and (observed := state.get("answer_hash")):
        return answer == observed and (bool(started) or 0 <= now - state.get("seen", 0) <= 300)
    # A positive ID from a report doesn't prove it belongs to an unfinished
    # ID-less generation. Require a matching start time in that case.
    if key and (runtime != "trae" or not started or state.get("completed")):
        return False
    return 0 <= now - state.get("seen", 0) <= 300


def defer_for_native(profile, keys, now, not_before):
    if now < not_before:
        return True
    base = profile_key(profile)
    return any((base / "capture-pending" / f"{key}.json").is_file()
               or (base / "capture-inbox" / f"{key}.end.json").is_file() for key in keys)
