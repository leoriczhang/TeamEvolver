"""Commit native plugin snapshots without letting concurrent exporters regress coverage."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from . import native_sessions
from . import transcripts as tx
from .local import ClientError, config, profile_key, read_json


def _coverage(rows, turns):
    # OpenCode may add child work after the last user turn. Its subsequent
    # successful idle event is the native watermark, not the exporter clock.
    idle = max((tx.timestamp(tx.obj(row.get("time")).get("created")) for row in rows
                if row.get("type") == "idle" and row.get("outcome") == "succeeded"), default=0)
    return idle, {t.key: {(c.identifier, c.parent_call_id, c.turn.key) for c in t.children} for t in turns}


def _opencode_can_advance(previous, rows, ident, rule, turns):
    try:
        prior = tx.source_records(previous)
        old_turns = tx.project_turns(native_sessions.opencode(prior, ident), *rule)
    except (ClientError, OSError, TypeError):
        return True  # A corrupt or missing snapshot cannot provide evidence.
    if not old_turns:
        return True
    old_idle, old_children = _coverage(prior, old_turns)
    idle, children = _coverage(rows, turns)
    if idle != old_idle:
        return idle > old_idle
    # Equal successful idle can arrive twice while a child export catches up.
    # Replace only when its verified coverage grows; a duplicate never postpones delivery.
    return (children != old_children and old_children.keys() <= children.keys()
            and all(calls <= children[key] for key, calls in old_children.items()))


def snapshot(profile, runtime, doc):
    """Save only a completed active branch after rechecking its project scope."""
    from . import capture

    cfg = config(profile)
    ident, cwd, rows = doc.get("id"), doc.get("cwd"), doc.get("rows")
    if not isinstance(ident, str) or not capture.SESSION_ID.fullmatch(ident) or not isinstance(rows, list):
        return False
    base = profile_key(profile)
    with capture.exclusive(base / "inbox.lock", wait=True):
        if not capture.adapter_authorized(profile, runtime, cwd):
            return False
        rule = capture.project_rule(profile, cwd, runtime=runtime)
        if not rule or config(profile) != cfg:
            return False
        data = "\n".join(json.dumps(row, ensure_ascii=False, allow_nan=False) for row in rows).encode() + b"\n"
        limit = tx.MAX_SOURCE if runtime == "opencode" else tx.MAX_PAYLOAD
        if len(data) > limit:
            return False
        turns = tx.project_turns(native_sessions.parse("", rows, runtime, ident), *rule)
        if not turns:
            return False
        directory = base / "capture-snapshots"
        source = directory / (hashlib.sha256(data).hexdigest() + ".jsonl")
        queue = base / "capture-inbox"
        marker = capture._marker(cfg, runtime, ident, rule)
        item = queue / f"{marker}.stop.json"
        if not item.exists() and sum(1 for _ in queue.glob("*.json")) >= capture.MAX_PENDING:
            return False
        if runtime == "opencode" and item.is_file():
            previous = capture.allowed_source(read_json(item, {}).get("path"), runtime, cfg, profile)
            if previous and not _opencode_can_advance(previous, rows, ident, rule, turns):
                return True  # Already queued with newer or equal native coverage.
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not source.exists():
            fd, tmp = tempfile.mkstemp(prefix=".te-", dir=directory)
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                os.replace(tmp, source)
            finally:
                Path(tmp).unlink(missing_ok=True)
        return capture._queue(profile, cfg, runtime, source, ident, rule)
