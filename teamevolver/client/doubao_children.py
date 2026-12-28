"""Attach Doubao Work organizer/worker journals named in a native create_agent result."""

import re
from pathlib import Path

from . import doubao_work as dw
from . import transcripts as tx
from .agent_threads import MAX_THREADS, _attach, _dict, _read

_CREATED = re.compile(r"\Acreate_agent ok\r?\nagent_id: ([os]_[\w-]{1,80})\r?\nparent_id: ([\w-]{1,82})\r?\n")


def enrich(turns, session, trajectory, cwd):
    if not turns or not cwd or not Path(cwd).is_absolute():
        return
    directory = (session / "agents").resolve()
    top = trajectory.parents[1].name
    links = set()
    for turn in turns:
        _walk(turn, top, directory, cwd, links, 0, turn.completed)


def _walk(parent, agent, directory, cwd, seen, depth, bound):
    if depth >= 4 or len(seen) >= MAX_THREADS:
        return
    for call, (name, args) in parent.calls.items():
        pair = parent.results.get(call)
        if name != "create_agent" or not pair or pair[1] or not isinstance(pair[0], str):
            continue
        if not (edge := _CREATED.match(pair[0])):
            continue
        child, owner = edge[1], edge[2]
        if (owner != agent and not (agent.startswith("m_") and owner == "main_agent")) or child in seen:
            continue
        seen.add(child)
        system = directory / child / "system"
        trajectory, assignment = system / "trajectory.jsonl", system / "assignment.md"
        if not assignment.is_file() or assignment.is_symlink() or not assignment.resolve().is_relative_to(directory):
            parent.waiting_for_children = True
            continue
        rows = _read(trajectory, directory)
        turns = _turns(rows, dw.assignment_turns(assignment), cwd)
        args = _dict(args)
        label = str(args.get("name") or args.get("agent_type") or "Subagent")
        # The organizer's assistant response may precede workers. Their
        # dated assignments still cannot extend past the top-level interval.
        if not _attach(parent, cwd, child, label, call, turns, "", finished=bound):
            parent.waiting_for_children = True
            continue
        for nested in [t.turn for t in parent.children if t.identifier == child]:
            _walk(nested, child, directory, cwd, seen, depth + 1, bound)
            parent.waiting_for_children |= nested.waiting_for_children


def _turns(rows, assignments, cwd):
    result = []
    for entry, observed in dw._pair(assignments, dw._segments(rows)):
        if not entry or not entry.get("start") or not entry.get("prompt"):
            continue
        started = entry["start"]
        # The underlying journal has no event times. The next assignment, when
        # available, bounds the response. A segment's input still must be dated.
        after = next((a["start"] for a in assignments if a["start"] > started), started)
        t = tx.Turn(dw.fingerprint(started, entry["prompt"]), started, cwd, [entry["prompt"]],
                    observed["response"], completed=after,
                    calls=observed["calls"], results=observed["results"])
        for model in observed["models"]:
            t.observe_model(model)
        result.append(t)
    return result
