"""Inspect surviving Session evidence without changing recorded use or version."""
import json
import re
from collections import Counter

from teamevolver.client.read_receipts import loop_reads, nonzero_exit, omitted

from .skill_versions import turn_records, used_skill_names

_REQUEST = re.compile(r"\[\$([a-z0-9][a-z0-9_.-]{0,127})\]\([^\n)]*/\1/SKILL\.md\)")


def _id(value):
    return value if isinstance(value, str) and value.strip() else ""


def _command(call):
    fn = call.get("function")
    if not isinstance(fn, dict) or fn.get("name") not in ("exec_command", "bash", "shell", "run_command"):
        return ""
    args = fn.get("arguments")
    if isinstance(args, str) and len(args) <= 64000:
        try:
            args = json.loads(args)
        except (ValueError, RecursionError):
            return ""
    return (args.get("cmd") or args.get("command")) if isinstance(args, dict) else ""


def trace_coverage(session):
    seen = set(used_skill_names(session))
    hints = {}
    missing = orphan = empty = failed = partial = silent = truncated = 0
    for number, turn in enumerate(session.get("turns") or [], 1):
        if not isinstance(turn, dict):
            continue
        prompt = turn.get("prompt_text")
        if isinstance(prompt, str):
            for match in _REQUEST.finditer(prompt[:16000]):
                hints.setdefault(match[1], {"name": match[1], "turn": number, "basis": "requested"})
        has_tools = False
        for track in turn_records(turn):
            calls = [c for c in track.get("tool_calls") or [] if isinstance(c, dict)]
            results = [r for r in track.get("tool_results") or [] if isinstance(r, dict)]
            has_tools |= bool(calls or results)
            capture = track.get("capture")
            partial += int(isinstance(capture, dict) and capture.get("status") == "partial")
            counts = Counter(_id(c.get("id")) for c in calls)
            outputs = Counter(_id(r.get("tool_call_id")) for r in results)
            indexed = {_id(c.get("id")): c for c in calls}
            paired = {key for key in counts if key and counts[key] == outputs[key] == 1}
            missing += len(calls) - len(paired)
            orphan += len(results) - len(paired)
            for result in results:
                text = result.get("content")
                if isinstance(text, str) and (
                    "[truncated by TE client]" in text or "Warning: truncated output" in text[:512]
                ):
                    truncated += 1
                if result.get("has_error") or nonzero_exit(text):
                    failed += 1
                    continue
                if not isinstance(text, str) or not text.strip() or omitted(text):
                    empty += 1
                    continue
                key = _id(result.get("tool_call_id"))
                if key in paired:
                    for _, name, _ in loop_reads(_command(indexed[key]), text):
                        hints[name] = {"name": name, "turn": number, "basis": "read_receipt"}
        silent += int(not has_tools)
    return {"unpaired_calls": missing, "unpaired_results": orphan, "empty_results": empty,
            "truncated_results": truncated, "failed_results": failed, "partial_tracks": partial,
            "turns_without_tools": silent,
            "skill_leads": [v for k, v in hints.items() if k not in seen and k != "te-connect"][:12]}
