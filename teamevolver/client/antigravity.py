"""Antigravity native hooks and the public conversation JSONL projection."""

import json
import re
from pathlib import Path

from . import transcripts as tx
from .local import ClientError, atomic_json, fingerprint, profile_key, read_json

RUNTIME = "antigravity"
EVENTS = ("PreInvocation", "PostToolUse", "Stop")
TRANSCRIPTS = {"transcript.jsonl", "transcript_full.jsonl"}
TERMINAL = {"NO_TOOL_CALL", "TERMINAL_STEP_TYPE"}
_CHILD_ID = re.compile(r"[A-Za-z0-9_-]{1,160}")
_SKILL_BLOCK = re.compile(
    r"(?m)^<SKILL>The user has explicitly invoked the \(([\w.-]+)\) skill\.[^\n]*\n"
    r"(/[^\n]+/SKILL\.md)\nHere are its contents:\n(.*?)</SKILL>", re.DOTALL,
)


def customization_dir():
    return Path.home() / ".gemini" / "config"


def roots():
    return [Path.home() / ".gemini" / app / "brain"
            for app in ("antigravity", "antigravity-cli", "antigravity-ide")]


def _definition(command):
    handler = {"type": "command", "command": command, "timeout": 10}
    return {"PreInvocation": [handler], "PostToolUse": [{"matcher": "*", "hooks": [handler]}],
            "Stop": [handler]}


def hook_present(path, profile, command):
    return read_json(path, {}).get(f"teamevolver-{profile}") == _definition(command)


def install(path, profile, command, *, remove):
    """Own a single named hook, not the user's global customization file."""
    if path.is_symlink():
        raise ClientError("Antigravity hooks.json is a symlink; specify its actual path")
    doc = read_json(path, {})
    if not isinstance(doc, dict):
        raise ClientError("Antigravity hooks.json must contain named hook definitions")
    name = f"teamevolver-{profile}"
    state = profile_key(profile) / "antigravity-hooks.json"
    owned = read_json(state, {})
    key, desired = str(path.resolve()), _definition(command)
    current = doc.get(name)
    if name in doc and current != desired and (key not in owned or current != owned[key]):
        raise ClientError(f"Antigravity hook {name} has local changes; preserving it")
    if remove:
        if name in doc:
            del doc[name]
            atomic_json(path, doc)
        if key in owned:
            del owned[key]
            atomic_json(state, owned)
    else:
        if current != desired:
            doc[name] = desired
            atomic_json(path, doc)
        if owned.get(key) != desired:
            owned[key] = desired
            atomic_json(state, owned)


def transcript_path(path, ident, candidates):
    if len(path.parents) < 4 or path.name not in TRANSCRIPTS or tuple(p.name for p in path.parents[:3]) != (
            "logs", ".system_generated", ident):
        return None
    return path if any(path.parents[3] == Path(root).expanduser().resolve() for root in candidates) else None


def _active_path(folder, source, ident):
    return folder / (fingerprint(str(source), ident) + ".active.json")


def _binding(cfg):
    return [cfg[key] for key in ("url", "tenant", "user_id")]


def _record_tool(record, event):
    tool, index = tx.obj(event.get("toolCall")), event.get("stepIdx")
    if (type(index) is not int or index <= int(record["turn"]) or
            not all(isinstance(tool.get(k), str) and tool[k] for k in ("id", "name"))):
        return False
    args = tx.obj(tool.get("args"))
    observed = {"id": tool["id"], "name": tool["name"], "failed": bool(event.get("error")),
                "arguments_digest": _args_digest(args)}
    prior = record["tools"].setdefault(str(index), observed)
    if prior != observed:
        record["tools"][str(index)] = {"ambiguous": True}
    return True


def record_child(profile, cfg, rule, source, ident, parent, event, paths, *, now):
    """Store only child Hook annotations for a live and already authorized root."""
    base = profile_key(profile) / "antigravity-turns"
    root_journal = source.parents[3] / parent / ".system_generated" / "logs"
    binding = _binding(cfg)
    parents = [record for name in TRANSCRIPTS
               if (record := read_json(_active_path(base, root_journal / name, parent), {}))
               and record.get("binding") == binding and record.get("rule") == list(rule)]
    if len(parents) != 1 or not 0 <= now - parents[0]["started"] <= 72 * 3600:
        return False
    root = parents[0]
    folder = base / "children"
    location = folder / f"{fingerprint(parent, ident, str(source))}.json"
    own = {"id": ident, "root": parent, "root_turn": root["turn"], "source": str(source),
           "binding": binding, "rule": list(rule), "cwd": paths[0], "paths": paths[1:]}
    saved = read_json(location, {})
    kind = event.get("hookEventName")
    if kind == "PreInvocation" and event.get("invocationNum") == 0 and event.get("initialNumSteps") in (0, 1):
        if saved and all(saved.get(k) == value for k, value in own.items()):
            return True
        if not location.exists():
            for path in folder.glob("*.json"):
                if now - path.stat().st_mtime > 72 * 3600:
                    path.unlink(missing_ok=True)
            if sum(1 for _ in folder.glob("*.json")) >= 500:
                return False
        saved = {**own, "turn": "0", "started": now, "tools": {}}
    elif not saved or any(saved.get(k) != val for k, val in own.items()):
        return False
    elif kind == "PostToolUse":
        if not _record_tool(saved, event):
            return False
    elif kind == "Stop" and event.get("fullyIdle") is True:
        if event.get("error") or event.get("terminationReason") not in TERMINAL:
            return False
        saved["completed"] = now
    else:
        return False
    atomic_json(location, saved)
    return True


def record(profile, cfg, rule, source, ident, event, paths, *, queue, marker, now):
    """Associate tool callbacks with a witnessed invocation before queuing its completed turn."""
    base = profile_key(profile)
    folder = base / "antigravity-turns"
    active = _active_path(folder, source, ident)
    kind, prompt = event.get("hookEventName"), event.get("lastUserInput")
    if not isinstance(prompt, str) or not prompt.strip():
        return False
    binding = _binding(cfg)
    context = {"id": ident, "source": str(source), "rule": list(rule), "paths": paths[1:], "cwd": paths[0],
               "binding": binding, "prompt_digest": fingerprint(prompt.strip())}
    saved = read_json(active, {})
    if kind == "PreInvocation":
        count = event.get("initialNumSteps")
        if event.get("invocationNum") != 0 or type(count) is not int or count < 1 or now < rule[1]:
            return False
        if saved.get("prompt_digest") == context["prompt_digest"] and all(
                saved.get(k) == context[k] for k in ("id", "source", "cwd", "rule", "binding")):
            # A child message can restart model invocation with invocationNum
            # 0 while the same request is still running. Keep its original mark.
            return True
        turn_key = str(count - 1)
        target = marker(cfg, RUNTIME, ident, rule, turn_key)
        if (base / "capture-cursors" / f"{target}.json").exists():
            return False
        # These files contain only a digest, scope, and tool annotations; bound unclosed runs.
        entries = list(folder.glob("*.active.json"))
        for path in entries:
            if now - path.stat().st_mtime > 72 * 3600:
                path.unlink(missing_ok=True)
        if not active.exists() and sum(1 for _ in folder.glob("*.active.json")) >= 500:
            return False
        atomic_json(active, {**context, "turn": turn_key, "started": now, "tools": {}})
        return True
    if not saved or any(saved.get(k) != v for k, v in context.items()):
        return False
    if kind == "PostToolUse":
        if not _record_tool(saved, event):
            return False
        atomic_json(active, saved)
        return True
    if kind != "Stop" or event.get("fullyIdle") is not True:
        return False
    if event.get("error") or event.get("terminationReason") not in TERMINAL:
        active.unlink(missing_ok=True)
        return False
    turn_key = saved["turn"]
    target = marker(cfg, RUNTIME, ident, rule, turn_key)
    finished = folder / f"{target}.json"
    atomic_json(finished, {**saved, "completed": now})
    queued = queue(profile, cfg, RUNTIME, source, ident, rule, terminal=True, turn_key=turn_key,
                   observed_paths=tuple(saved["paths"]))
    if queued:
        active.unlink(missing_ok=True)
    else:
        finished.unlink(missing_ok=True)
    return queued


def _prompt(content):
    if not isinstance(content, str):
        return ""
    if content.startswith("<USER_REQUEST>"):
        return content.removeprefix("<USER_REQUEST>").partition("</USER_REQUEST>")[0].strip()
    return content.strip()


def _activations(content, index):
    # A user typing a Skill name is not a load; only Antigravity's own
    # exact post-request metadata wrapper supplies the loaded path and body.
    if not isinstance(content, str) or not content.startswith("<USER_REQUEST>"):
        return []
    suffix = content.partition("</USER_REQUEST>")[2].lstrip()
    if not suffix.startswith("<ADDITIONAL_METADATA>"):
        return []
    block = suffix.partition("</ADDITIONAL_METADATA>")[0]
    return [(f"step-{index}-skill-{pos}", name, path, body.strip())
            for pos, (name, path, body) in enumerate(_SKILL_BLOCK.findall(block))]


def _tool_result(content):
    if content.startswith("Created At:"):
        content = content.partition("\n")[2]
        if content.startswith("Completed At:"):
            content = content.partition("\n")[2]
    return content


def _args_digest(args):
    def unpack(value):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except ValueError:
                pass
        return value

    return fingerprint(json.dumps({k: unpack(v) for k, v in args.items()}, sort_keys=True, ensure_ascii=False))


def _pair_calls(turn, pending, outcomes, annotations):
    """Do not assign a result to a parallel call without a native correlation."""
    if not pending and not outcomes:
        return
    remaining = list(pending)
    observed_calls = set()
    witnessed_steps = set()
    pairs = {}
    duplicate_ids = set()
    annotated_ids = set()
    for index, _, _ in outcomes:
        ident = tx.obj(annotations.get(str(index))).get("id")
        if isinstance(ident, str) and ident:
            if ident in annotated_ids or ident in turn.calls:
                duplicate_ids.add(ident)
            annotated_ids.add(ident)
    for outcome in outcomes:
        index = outcome[0]
        annotation = tx.obj(annotations.get(str(index)))
        if not annotation:
            continue
        matches = [entry for entry in remaining if annotation.get("name") == entry[2]
                   and annotation.get("arguments_digest") == _args_digest(entry[3])]
        ident = annotation.get("id")
        if len(matches) == 1 and ident and ident not in observed_calls | duplicate_ids:
            remaining.remove(match := matches[0])
            observed_calls.add(annotation["id"])
            pairs[match[:2]] = (outcome, annotation)
            witnessed_steps.add(index)
    # Two identical calls can complete in either order. Their native result
    # steps carry distinct Hook call IDs. Identical unlabelled request slots
    # are interchangeable, even if only some replies have native Hook IDs.
    # Never use this to guess the remaining unlabelled replies.
    groups, witnesses = {}, {}
    for entry in remaining:
        groups.setdefault((entry[2], _args_digest(entry[3])), []).append(entry)
    for outcome in outcomes:
        if outcome[0] not in witnessed_steps and (note := tx.obj(annotations.get(str(outcome[0])))):
            witnesses.setdefault((note.get("name"), note.get("arguments_digest")), []).append((outcome, note))
    attached, unresolved = set(), set()
    for shape, candidates in groups.items():
        if len(candidates) < 2:
            continue
        unresolved.update(entry[:2] for entry in candidates)
        replies = [(out, note) for out, note in witnesses.get(shape, [])
                   if note.get("id") and note["id"] not in observed_calls | duplicate_ids]
        if len(replies) > len(candidates):
            continue
        for entry, reply in zip(candidates, replies):
            pairs[entry[:2]] = reply
            observed_calls.add(reply[1]["id"])
            attached.add(entry[:2])
    remaining = [entry for entry in remaining if entry[:2] not in attached]
    unidentified = [outcome for outcome in outcomes if str(outcome[0]) not in annotations]
    if len(remaining) == len(unidentified) == 1 and remaining[0][:2] not in unresolved:
        pairs[remaining[0][:2]] = (unidentified[0], {})
    if len(pairs) < len(outcomes):
        turn.capture_gaps.append("tool-result-unattributed")
    for index, offset, name, args in pending:
        outcome, annotation = pairs.get((index, offset), (None, {}))
        call_id = annotation.get("id") or f"step-{index}-{offset}"
        if call_id in turn.calls:
            call_id = f"step-{index}-{offset}"
            turn.capture_gaps.append("tool-result-unattributed")
        turn.call(call_id, name, args)
        if outcome is not None:
            _, content, state = outcome
            if content is not None:
                turn.result(call_id, content, bool(annotation.get("failed") or state == "ERROR"))


def parse(rows, observed=None, *, delegated_prompt=None):
    """Parse transcript steps; auto capture additionally requires the matching Stop marker."""
    turns, turn, pending, outcomes = [], None, [], []
    matched_steps = set()
    annotations = tx.obj((observed or {}).get("tools"))
    source = "antigravity-hooks" if observed else "native-trajectory"
    if delegated_prompt:
        turn = tx.Turn(observed["turn"], observed["started"], observed["cwd"], [delegated_prompt],
                       paths=set(observed.get("paths", [])), capture_source=source)

    def finish_calls():
        _pair_calls(turn, pending, outcomes, annotations)
        pending.clear()
        outcomes.clear()

    def finish_turn():
        if turn:
            finish_calls()
            if turn.response and turn.completed:
                if any(step not in matched_steps for step in annotations):
                    turn.capture_gaps.append("tool-result-unattributed")
                turns.append(turn)

    last_index = -1
    for row in rows:
        index, kind, origin = row.get("step_index"), row.get("type"), row.get("source")
        if type(index) is not int or index <= last_index:
            raise ClientError("Antigravity transcript has unexpected step ordering")
        last_index = index
        if origin == "USER_EXPLICIT" and kind == "USER_INPUT":
            if delegated_prompt:
                break  # A later direct user interaction is not part of the spawn.
            finish_turn()
            turn = None
            if observed and str(index) != observed.get("turn"):
                continue
            prompt = _prompt(row.get("content"))
            at = tx.timestamp(row.get("created_at"))
            if (prompt and at and row.get("status") == "DONE" and
                    (not observed or fingerprint(prompt) == observed.get("prompt_digest"))):
                if observed:
                    # The native step timestamp may have only second precision.
                    if float(observed["rule"][1]) >= at + 1 or at > observed["completed"]:
                        continue
                    at = max(at, observed["rule"][1])
                turn = tx.Turn(str(index), at, (observed or {}).get("cwd", ""), [prompt],
                               paths=set((observed or {}).get("paths", [])), capture_source=source)
                turn.activations.extend(_activations(row.get("content"), index))
        elif turn and origin == "MODEL" and kind == "PLANNER_RESPONSE":
            at = tx.timestamp(row.get("created_at"))
            if observed and at > observed["completed"]:
                break  # Do not join tools from a later continuation on this journal.
            finish_calls()
            turn.response, turn.completed = "", 0
            if row.get("status") != "DONE":
                continue  # A failed planner attempt can be followed by a verified successful retry.
            turn.observe_model(row.get("model"))
            calls = row.get("tool_calls") or []
            if calls:
                for offset, call in enumerate(calls):
                    call = tx.obj(call)
                    name = call.get("name")
                    if not isinstance(name, str) or not name:
                        turn.capture_gaps.append("tool-result-unattributed")
                        continue
                    pending.append((index, offset, name, tx.obj(call.get("args"))))
            elif response := tx.text_blocks(row.get("content")):
                turn.response = response
                turn.completed = max(turn.start, at) if at else 0
        elif turn and origin == "MODEL" and kind != "PLANNER_RESPONSE":
            if (str(index) in annotations or kind == "GENERIC") and row.get("status") in {"DONE", "ERROR"}:
                if not observed or tx.timestamp(row.get("created_at")) <= observed["completed"]:
                    matched_steps.add(str(index))
                    if pending:
                        raw = row.get("content")
                        content = _tool_result(raw) if isinstance(raw, str) else None
                        outcomes.append((index, content, row.get("status")))
                    elif str(index) in annotations:
                        turn.capture_gaps.append("tool-result-unattributed")
    finish_turn()
    return turns


def queued_turn(profile, source, item):
    record = read_json(profile_key(profile) / "antigravity-turns" / f"{item['key']}.json", {})
    if (record.get("source") != str(source) or record.get("id") != item["id"] or
            record.get("turn") != item.get("turn_key") or record.get("rule") != [item["root"], item["since"]]):
        return []
    turns = parse(tx.source_records(source), record)
    for turn in turns:
        _link_children(profile, source, record, turn, seen={record["id"]})
    return turns


def _link_children(profile, source, record, turn, *, seen):
    from .agent_threads import _attach, _read

    folder = profile_key(profile) / "antigravity-turns" / "children"
    root_id, root_turn = record.get("root", record["id"]), record.get("root_turn", record["turn"])
    for call, (name, args) in turn.calls.items():
        if name != "invoke_subagent" or call not in turn.results or turn.results[call][1]:
            continue
        text = turn.results[call][0]
        first, sep, rest = text.partition("Created the following subagent:\n")
        if not sep or first.strip():
            continue
        try:
            body, _ = json.JSONDecoder().raw_decode(rest.lstrip())
        except ValueError:
            continue
        ident = tx.obj(body).get("conversationId")
        prompt = args.get("Prompt")
        if not isinstance(ident, str) or not _CHILD_ID.fullmatch(ident) or not isinstance(prompt, str):
            continue
        if ident in seen or len(seen) >= 128:
            turn.waiting_for_children = True
            continue
        try:
            prompt = json.loads(prompt) if prompt.startswith('"') else prompt
        except ValueError:
            continue
        if not isinstance(prompt, str) or not prompt.strip():
            continue
        attached = False
        for file in sorted(TRANSCRIPTS, reverse=True):
            child = source.parents[3] / ident / ".system_generated" / "logs" / file
            path = folder / f"{fingerprint(root_id, ident, str(child.resolve()))}.json"
            saved = read_json(path, {})
            if (not saved.get("completed") or saved.get("source") != str(child.resolve())
                    or saved.get("root") != root_id or saved.get("root_turn") != root_turn
                    or saved.get("id") != ident or saved.get("binding") != record["binding"]
                    or saved.get("rule") != record["rule"]):
                continue
            rows = _read(child, source.parents[3].resolve())
            subturns = parse(rows, saved, delegated_prompt=prompt)
            before = len(turn.children)
            attached = _attach(turn, Path(record["rule"][0]), ident, str(args.get("Role") or "Subagent"), call,
                               subturns, prompt, finished=record["completed"])
            if attached:
                seen.add(ident)
                for linked in turn.children[before:]:
                    _link_children(profile, child, saved, linked.turn, seen=seen)
                    turn.waiting_for_children |= linked.turn.waiting_for_children
                break
        if not attached:
            turn.waiting_for_children = True
