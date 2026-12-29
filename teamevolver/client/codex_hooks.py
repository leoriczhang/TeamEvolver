"""Keep one generated TE Stop Hook per Codex profile and preserve user Hooks."""

import shlex
from pathlib import Path


def _owned(hook, desired):
    if (not isinstance(hook, dict) or set(hook) != {"type", "command"} or hook["type"] != "command"
            or not isinstance(hook["command"], str)):
        return False
    try:
        args = shlex.split(hook["command"])
    except ValueError:
        return False
    if args == desired:
        return True
    # Generated portable Hooks point at the same launcher, client home and profile;
    # only the Python interpreter may have changed after a reconnect.
    return (len(args) == len(desired) == 10 and Path(desired[3]).suffix == ".pyz"
            and args[:2] == desired[:2] and args[3:] == desired[3:]
            and Path(args[2]).is_absolute() and Path(args[2]).name.lower().startswith("python"))


def deduplicate_stop(groups, command, *, remove):
    desired = shlex.split(command)
    entry = {"type": "command", "command": command}
    result, found = [], False
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            result.append(group)
            continue
        if set(group) != {"hooks"}:
            found |= any(isinstance(h, dict) and h.get("command") == command for h in group["hooks"])
            result.append(group)  # Never rewrite a group with a user-defined matcher or other metadata.
            continue
        kept = []
        for hook in group["hooks"]:
            if not _owned(hook, desired):
                kept.append(hook)
            elif not remove and not found:
                kept.append(entry)
                found = True
        if kept or not group["hooks"]:
            result.append({"hooks": kept})
    if not remove and not found:
        result.append({"hooks": [entry]})
    return result
