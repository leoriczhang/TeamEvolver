"""Join local Agent hooks by session and native turn ID."""

import json
import time

from .local import atomic_json, profile_key, read_json
from .transcripts import MAX_PAYLOAD, Turn, obj

EVENTS = {
    "beforeSubmitPrompt": "prompt", "UserPromptSubmit": "prompt",
    "preToolUse": "call", "PreToolUse": "call",
    "postToolUse": "result", "PostToolUse": "result",
    "postToolUseFailure": "failure", "PostToolUseFailure": "failure",
    "afterAgentResponse": "response", "AgentResponse": "response",
    "stop": "stop", "Stop": "stop",
}


def observe_model(doc, model):
    if isinstance(model, str) and model.strip() and model not in doc.setdefault("models", []):
        doc["models"].append(model)


def record_tool(doc, kind, event, runtime, *, preserve_response=False):
    call_id, tool = event.get("tool_use_id"), event.get("tool_name")
    if not isinstance(call_id, str) or not call_id or not isinstance(tool, str) or not tool:
        doc["discarded"] = True
        return
    args = event.get("tool_input")
    prior = doc["calls"].get(call_id)
    if prior and prior[0] != tool:
        doc["discarded"] = True
        return
    if kind == "call" or args is not None or not prior:
        doc["calls"][call_id] = [tool, args]
    if kind != "call":
        failed = kind == "failure" or bool(event.get("result_error"))
        if kind == "failure":
            content = event.get("error")
            if runtime == "cursor" and event.get("error_message") is not None:
                content = event["error_message"]
        else:
            content = event.get("tool_output")
        if content is None:
            doc["discarded"] = True
        else:
            result = [content, failed]
            if runtime == "cursor" and call_id in doc["results"] and doc["results"][call_id] != result:
                doc["discarded"] = True
            else:
                doc["results"][call_id] = result
    elif not preserve_response:
        # Assistant text before a new tool call is not the final response.
        doc["response"] = ""


def record(profile, cfg, rule, ident, generation, event, *, queue, marker, authorized_cwd,
           runtime="cursor", now=None):
    kind = EVENTS.get(event.get("hook_event_name"))
    from . import cursor_session

    now = time.time() if now is None else now
    base = profile_key(profile) / f"{runtime}-generations"
    source = base / f"{marker}.json"
    desktop = runtime in {"trae", "qwenwork"}
    doc = read_json(source, {})
    child = runtime == "cursor" and cursor_session.is_child_event(event, doc)
    if not child and (not kind or any(event.get(key) for key in ("agent_id", "subagent_id", "parent_tool_call_id"))):
        return False
    if not doc:
        if child or kind != "prompt" or not isinstance(event.get("prompt"), str) or not event["prompt"].strip():
            return False
        # Keep incomplete prompt state bounded as well as the general capture queue.
        for entry in base.glob("*.json"):
            if now - entry.stat().st_mtime > 72 * 60 * 60:
                entry.unlink(missing_ok=True)
        if sum(1 for _ in base.glob("*.json")) >= 500:
            return False
        doc = {"id": ident, "generation": generation, "cwd": authorized_cwd, "start": now,
               "prompt": event["prompt"], "calls": {}, "results": {}, "response": "", "completed": 0}
    if doc.get("cwd") != authorized_cwd or doc.get("discarded"):
        return False
    if desktop:
        doc["paths"] = sorted(set(doc.get("paths", [])).union(event.get("observed_paths", [])))
        if (kind in {"call", "result", "failure"} and doc.get("completed")
                and event.get("tool_use_id") not in doc["calls"]):
            return False
    if not child:
        observe_model(doc, event.get("model"))
    if child:
        if not cursor_session.record(doc, event, now):
            return False
    elif kind == "prompt":
        # Reusing a generation ID for a different prompt is ambiguous.
        if doc["prompt"] != event.get("prompt"):
            doc["discarded"] = True
    elif kind in {"call", "result", "failure"}:
        record_tool(doc, kind, event, runtime, preserve_response=desktop and bool(doc.get("completed")))
    elif kind == "response":
        if isinstance(event.get("text"), str) and event["text"].strip():
            doc["response"] = event["text"]
    elif kind == "stop":
        if event.get("status") == "completed":
            doc["completed"] = now
            if runtime == "zcode":
                doc["response"] = event["text"]
                doc["tool_count"] = event["tool_count"]
            elif runtime == "cursor":
                doc["capture_source"] = "cursor-hooks"
            elif desktop:
                doc["response"] = event["text"]
                doc["capture_source"] = runtime + "-hooks"
        else:
            doc["discarded"] = True
    if len(json.dumps(doc, ensure_ascii=False, allow_nan=False).encode()) > MAX_PAYLOAD:
        doc = {"discarded": True}
    atomic_json(source, doc)
    if doc.get("completed") and not doc.get("discarded"):
        if desktop:
            return queue(profile, cfg, runtime, source, ident, rule, turn_key=generation, terminal=True,
                         observed_paths=tuple(doc["paths"]))
        return queue(profile, cfg, runtime, source, ident, rule, turn_key=generation)
    return kind != "stop" and not doc.get("discarded")


def parse(source, ident, generation, *, allow_unpaired=False, profile=None):
    doc = read_json(source, {})
    if doc.get("id") != ident or doc.get("generation") != generation or doc.get("discarded"):
        return []
    turn = project(doc, generation, doc["cwd"], source=doc.get("capture_source", ""))
    count = doc.get("tool_count", len(turn.calls))
    if profile and turn.capture_source == "trae-hooks" and set(turn.calls) - turn.results.keys():
        from .trae_harness import supplement_hook

        supplement_hook(profile, ident, generation, turn)
    pair_ok = set(turn.calls) == set(turn.results)
    if not (turn.response and turn.completed and len(turn.calls) == count
            and (pair_ok or (allow_unpaired and turn.capture_source in {"trae-hooks", "qwenwork-hooks"}
                             and set(turn.results) <= set(turn.calls)))):
        return []
    if turn.capture_source == "cursor-hooks":
        from .cursor_session import attach

        attach(turn, doc)
    return [turn]


def project(doc, key, cwd, *, source):
    turn = Turn(key, doc["start"], cwd, [doc["prompt"]], doc["response"], completed=doc["completed"],
                paths=set(doc.get("paths", [])), capture_source=source)
    for model in doc.get("models", []):
        turn.observe_model(model)
    for call_id, (name, args) in obj(doc.get("calls")).items():
        turn.call(call_id, name, args)
    for call_id, (result, error) in obj(doc.get("results")).items():
        turn.result(call_id, result, error)
    return turn
