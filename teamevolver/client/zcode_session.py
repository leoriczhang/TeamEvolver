"""Project native ZCode Hooks and journal metadata."""

import re
from pathlib import Path

from . import transcripts

UNCHANGED_READ = "Wasted call — file unchanged since your last Read. Refer to that earlier tool_result instead."
_AGENT = re.compile(r"agent_[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_NOTICE = re.compile(r"\A<task-notification>\r?\n<task-id>([^<>\r\n]+)</task-id>\r?\n"
                     r"<tool-use-id>([^<>\r\n]+)</tool-use-id>\r?\n"
                     r"(?:<output-file>[^<>\r\n]*</output-file>\r?\n)?<status>(completed|failed|stopped)</status>")


def delegation(name, call, part, result):
    if name != "Agent" or result.get("status") != "completed" or not isinstance(call, str):
        return None
    args = transcripts.obj(result.get("input"))
    meta = transcripts.obj(part.get("metadata"))
    agent, child = meta.get("agentId"), meta.get("childSessionId")
    prompt = args.get("prompt")
    timing = transcripts.obj(result.get("time"))
    start, end = transcripts.timestamp(timing.get("start")), transcripts.timestamp(timing.get("end"))
    if (not isinstance(agent, str) or not _AGENT.fullmatch(agent) or child != "sess_subagent_" + agent
            or not isinstance(prompt, str) or not prompt.strip() or not 0 < start <= end):
        return None
    return {"id": child, "agent": agent, "call": call, "prompt": prompt, "start": start, "end": end,
            "label": args.get("subagent_type") or "Subagent", "background": meta.get("background") is True}


def background_finishes(messages):
    """Keep only native completion notifications tied to the exact parent turn and call."""
    result = {}
    for _, at, message, pieces in messages:
        anchor = transcripts.obj(message.get("anchor"))
        meta = transcripts.obj(message.get("metadata"))
        origin = transcripts.obj(meta.get("originMeta"))
        turn = anchor.get("turnId")
        if (message.get("role") != "user" or message.get("synthetic") is not True or not at
                or message.get("source") != "background_task" or anchor.get("origin") != "backgroundResult"
                or not isinstance(turn, str) or meta.get("inputPresentation") != "task_notification"
                or origin.get("backgroundSource") != "subagent"):
            continue
        for _, part in pieces:
            if (part.get("type") != "text" or part.get("synthetic") is not True
                    or not isinstance(text := part.get("text"), str) or not (match := _NOTICE.match(text))
                    or origin.get("workId") != match[1]):
                continue
            result.setdefault((turn, match[1], match[2]), (at, match[3]))
    return result


def read_witness(turn, call, name, result, known):
    """A native no-change receipt explicitly refers to the prior same-path full Read."""
    args = transcripts.obj(result.get("input"))
    path = args.get("file_path")
    output = result.get("output")
    if name != "Read" or not isinstance(path, str) or not Path(path).is_absolute() or Path(path).name != "SKILL.md":
        return
    if (result.get("status") != "completed" or args.get("offset") not in (None, 1)
            or args.get("limit") is not None):
        known.pop(path, None)
        return
    if output == UNCHANGED_READ:
        if path in known:
            turn.skill_read_witnesses[call] = known[path]
        return
    meta = transcripts.obj(result.get("metadata"))
    read = transcripts.obj(meta.get("readFileState"))
    serialization = transcripts.obj(meta.get("serialization"))
    if (read.get("schemaVersion") == 1 and read.get("tool") == name and read.get("path") == path
            and read.get("isPartialView") is False and serialization.get("truncated") is False
            and isinstance(output, str)):
        known[path] = output
    else:
        known.pop(path, None)


def event_payload(event):
    kind = event.get("hook_event_name")
    payload = {
        "UserPromptSubmit": {"hook_event_name": "UserPromptSubmit", "prompt": event.get("prompt")},
        "PreToolUse": {"hook_event_name": "PreToolUse"},
        "PostToolUse": {"hook_event_name": "PostToolUse"},
        "PostToolUseFailure": {"hook_event_name": "PostToolUseFailure", "error": event.get("error")},
    }.get(kind)
    if kind == "Stop":
        answer, count = event.get("responseText"), event.get("toolCallCount")
        if not isinstance(answer, str) or not answer.strip() or type(count) is not int or count < 0:
            return None
        return {"hook_event_name": "Stop", "status": "completed", "text": answer, "tool_count": count,
                "model": event.get("model")}
    if payload is None:
        return None
    payload["model"] = event.get("model")
    if kind != "UserPromptSubmit":
        payload.update({key: event.get(key) for key in ("tool_name", "tool_use_id", "tool_input")})
    if kind == "PostToolUse":
        result = event.get("tool_response")
        wrapped = transcripts.obj(result)
        if isinstance(wrapped.get("content"), (list, str)):
            result = transcripts.text_blocks(wrapped["content"])
        elif isinstance(wrapped.get("output"), str):
            result = wrapped["output"]
        payload["tool_output"] = result
    return payload
