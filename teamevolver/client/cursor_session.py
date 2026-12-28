"""Associate Cursor child Hook events with their native delegation call."""

import re

from . import hook_generations as hooks
from . import transcripts as tx

LIFECYCLE = ("subagentStart", "subagentStop")
_ID = re.compile(r"[A-Za-z0-9._-]{1,160}")
_TOOLS = {"call", "result", "failure"}


def is_child_event(event, doc):
    agent = event.get("agent_id")
    return (event.get("hook_event_name") in LIFECYCLE or bool(event.get("parent_tool_call_id"))
            or bool(event.get("subagent_id")) or (_native_id(agent) and any(
                child["id"] == agent for child in tx.obj(doc.get("children")).values())))


def _native_id(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _delegator(doc, call):
    entry = tx.obj(doc.get("calls")).get(call)
    return (isinstance(entry, list) and len(entry) == 2 and isinstance(entry[0], str)
            and entry[0].casefold() in {"task", "agent", "subagent"})


def record(doc, event, now):
    """Use only callbacks bound to the same parent conversation/generation."""
    name = event.get("hook_event_name")
    if name == "subagentStart":
        call = event.get("tool_call_id")
        ident, prompt = event.get("subagent_id"), event.get("task")
        if (not _native_id(call) or not _native_id(ident) or ident == doc["id"]
                or event.get("parent_conversation_id") != doc["id"]
                or doc.get("completed") or not isinstance(prompt, str) or not prompt.strip()):
            return False
        children = doc.setdefault("children", {})
        label = event.get("subagent_type")
        if isinstance(prior := children.get(call), dict):
            return prior.get("id") == ident and prior.get("prompt") == prompt
        if len(children) >= 128 or any(child.get("id") == ident for child in children.values()):
            return False
        child = {"id": ident, "prompt": prompt, "label": label if isinstance(label, str) else "Subagent",
                 "start": now, "completed": 0, "calls": {}, "results": {}, "response": ""}
        hooks.observe_model(child, event.get("subagent_model"))
        children[call] = child
        return True

    children = tx.obj(doc.get("children"))
    if name == "subagentStop":
        ident = event.get("subagent_id")
        known = [child for child in children.values() if child.get("id") == ident]
        if (not _native_id(ident) or len(known) != 1 or event.get("parent_conversation_id") != doc["id"]
                or event.get("loop_count", 0) != 0 or event.get("task") not in (None, "", known[0]["prompt"])):
            return False
        child = known[0]
        if event.get("status") in {"aborted", "error"}:
            child["aborted"] = True
            return True
        count = event.get("tool_call_count")
        if event.get("status") != "completed" or type(count) is not int or count < 0 or child.get("aborted"):
            return False
        if child["completed"]:
            return child.get("tool_count") == count
        hooks.observe_model(child, event.get("model"))
        child.update(completed=now, tool_count=count)
        return True

    kind = hooks.EVENTS.get(name)
    if kind not in _TOOLS | {"response"}:
        return False
    parent_call = event.get("parent_tool_call_id")
    agent = event.get("subagent_id") or event.get("agent_id")
    if _native_id(parent_call):
        child = children.get(parent_call)
        if not child or agent not in (None, "", child["id"]):
            return False
    elif _native_id(agent):
        matches = [value for value in children.values() if value["id"] == agent]
        if len(matches) != 1:
            return False
        child = matches[0]
    else:
        return False
    if child.get("aborted") or child.get("discarded"):
        return False
    hooks.observe_model(child, event.get("model"))
    if kind == "response":
        if not isinstance(event.get("text"), str) or not event["text"].strip():
            return False
        child["response"] = event["text"]
    else:
        call = event.get("tool_use_id")
        if not _native_id(call) or (child["completed"] and kind == "call"):
            return False
        hooks.record_tool(child, kind, event, "cursor", preserve_response=bool(child["completed"]))
    return True


def attach(turn, doc):
    """Do not treat a completion summary or an incomplete tool set as a full trace."""
    children = tx.obj(doc.get("children"))
    for call, child in children.items():
        if not _delegator(doc, call) or call not in turn.results or turn.results[call][1] or child.get("aborted"):
            continue
        observed = hooks.project(child, child["id"], turn.cwd, source="cursor-hooks")
        if (child.get("discarded") or not observed.completed or not observed.response
                or len(observed.calls) != child.get("tool_count") or set(observed.calls) != set(observed.results)):
            turn.waiting_for_children = True
        else:
            turn.children.append(tx.AgentThread(child["id"], child["label"], call, observed))
