"""Read standalone Doubao Work's local dispatch completion witnesses, without using them for routing."""

import json
import re
import stat
from itertools import islice

_NAME = re.compile(r"saman_frontend_\d{4}\.\d{4}\.\d+\.log\Z")
_ID = re.compile(r"[A-Za-z0-9._-]{1,160}\Z")
_SEQ = re.compile(r"[1-9]\d{0,17}\Z")
_EVENT = re.compile(
    rb'\[neotix\]\s+"Event: (multi_env_(?:command_received|dispatch_emit|fetch_miss)) (\{.*\})", source:'
)
_LIMIT = 32 * 1024 * 1024


def _is_finish(event):
    return type(event.get("command")) is int and event["command"] == 6004


def _files(workspace):
    # The path is fixed relative to the already verified standalone profile.
    if len(workspace.parents) < 4:
        return []
    directory = workspace.parents[3] / "sdk_storage/log"
    try:
        if directory != directory.resolve() or not directory.is_dir():
            return []
        return sorted((p for p in islice(directory.iterdir(), 128) if _NAME.fullmatch(p.name)), reverse=True)[:3]
    except OSError:
        return []


def stamp(workspace):
    signatures = []
    for path in _files(workspace):
        try:
            st = path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                signatures.append([path.name, st.st_ino, st.st_mtime_ns, st.st_size])
        except OSError:
            continue
    return signatures


def _events(workspace, wanted):
    if not wanted:
        return
    remaining = _LIMIT
    for path in _files(workspace):
        try:
            st = path.lstat()
            if remaining <= 0 or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                continue
            with path.open("rb") as stream:
                offset = max(st.st_size - remaining, 0)
                stream.seek(offset)
                raw = stream.read(remaining)
                remaining -= len(raw)
        except OSError:
            continue
        start = raw.find(b"\n") + 1 if offset else 0
        end = raw.rfind(b"\n")
        if start > end:
            continue
        for line in raw[start:end].splitlines():
            if (b'"command":6004' not in line and b'"reason":"finished_and_drained"' not in line
                    or len(line) > 16 * 1024 or not (m := _EVENT.search(line))):
                continue
            try:
                event = json.loads(m[2])
                ident, run = event.get("conversation_id"), event.get("agent_id")
                if (not isinstance(ident, str) or ident not in wanted or not isinstance(run, str)
                        or not _ID.fullmatch(run) or event.get("agent_type") != "main_agent"):
                    continue
                kind = m[1]
                seq = event.get("finished_seq" if kind == b"multi_env_fetch_miss" else "seq")
                if not isinstance(seq, str) or not _SEQ.fullmatch(seq):
                    continue
                yield (ident, run, seq), kind, event
            except (ValueError, TypeError, AttributeError):
                continue


def finished(workspace, wanted):
    """Require successful receipt, dispatch and drained events for the same run and sequence."""
    received, dispatched, drained = {}, set(), {}
    for key, kind, event in _events(workspace, wanted):
        if kind == b"multi_env_command_received" and _is_finish(event):
            status = event.get("status")
            received.setdefault(key, set()).add(type(status) is int and status == 1)
        elif (kind == b"multi_env_dispatch_emit" and _is_finish(event)
              and event.get("stage") == "emit" and event.get("status") == "dispatched"
              and event.get("plugin_ids") == '["agent-finished"]'):
            # `seq` is the start of the native batch, not necessarily the
            # sequence of the finished packet. Prefer its explicit entry.
            if "calls" not in event:
                if event.get("packet_count") == 1 and event.get("batch_packet_count") == 1:
                    dispatched.add(key)
            elif isinstance(encoded := event["calls"], str):
                try:
                    calls = json.loads(encoded)
                except ValueError:
                    continue
                if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict):
                    continue
                call, = calls
                seq = call.get("seq")
                if (call.get("conversation_id") == key[0] and call.get("agent_id") == key[1]
                        and isinstance(seq, str) and _SEQ.fullmatch(seq)):
                    dispatched.add((key[0], key[1], seq))
        elif (kind == b"multi_env_fetch_miss" and event.get("stage") == "watch_removed"
              and event.get("reason") == "finished_and_drained"
              and type(at := event.get("client_time_ms")) is int and at > 0):
            drained.setdefault(key, set()).add(at)

    result = {}
    for (ident, run, seq), times in drained.items():
        key = ident, run, seq
        if len(times) == 1 and key in dispatched and received.get(key) == {True}:
            ends = result.setdefault(ident, {})
            if run not in ends:
                ends[run] = next(iter(times))
            else:
                ends[run] = 0  # More than one completion for a run is ambiguous.
    return result
