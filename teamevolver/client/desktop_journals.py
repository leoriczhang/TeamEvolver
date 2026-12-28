"""Read-only capture of completed turns in local desktop Session journals."""

import json
import os
import re
import sqlite3
import stat
import time
from contextlib import closing, contextmanager
from pathlib import Path

from . import transcripts as tx
from .local import ClientError, atomic_json, capture_global_policy, capture_policy, fingerprint, profile_key, read_json

RUNTIME = "qwenwork"
DATABASE = "qwenwork.db"
IDENT = re.compile(r"ses_[a-zA-Z0-9_-]{1,155}")
ZCODE_IDENT = re.compile(r"sess_[a-zA-Z0-9_-]{1,155}")
MAX_ROWS = 12_000
MAX_RECORD = 2 * 1024 * 1024
ZCODE_DATABASE = "db.sqlite"
RUNTIMES = frozenset({RUNTIME, "zcode"})
_HOST_INPUT = re.compile(r'<user-input-ref value="[0-9A-Fa-f-]{36}"\s*/>')
# Python < 3.11 does not expose SQLite result codes or attach them to exceptions.
_RETRYABLE_SQLITE_CODES = tuple(getattr(sqlite3, name, code) for name, code in (
    ("SQLITE_BUSY", 5), ("SQLITE_LOCKED", 6), ("SQLITE_INTERRUPT", 9),
))


class JournalBusy(ClientError):
    """A native SQLite snapshot is temporarily inaccessible."""


def root(runtime=RUNTIME):
    if runtime == "zcode":
        return Path.home() / ".zcode/cli/db"
    home = Path(os.environ.get("QWENWORK_HOME") or Path.home() / ".qwenworkcn").expanduser()
    return home / ".harness/flash-cli/qwenwork"


def filename(runtime):
    return ZCODE_DATABASE if runtime == "zcode" else DATABASE


def database(path, *, expected=DATABASE):
    try:
        st = path.lstat()
        return path.name == expected and stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    except OSError:
        return False


@contextmanager
def _reader(path, *, expected=DATABASE):
    if not database(path, expected=expected):
        raise ClientError("Select a regular native Session database")
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.5)) as con:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            deadline = time.monotonic() + 3
            con.set_progress_handler(lambda: int(time.monotonic() > deadline), 5000)
            con.execute("BEGIN")  # Use a single snapshot, including committed WAL pages.
            yield con
    except sqlite3.Error as exc:
        if (getattr(exc, "sqlite_errorcode", 0) & 0xff) in _RETRYABLE_SQLITE_CODES or str(exc).lower() in {
                "database is locked", "database table is locked", "database schema is locked", "interrupted"}:
            raise JournalBusy("Native Session journal is busy; retrying") from exc
        raise ClientError("Native Session journal is unreadable or its schema has changed") from exc


def _load(con, ident, cwd, *, parent=None, since=0, until=0, zcode=False):
    if not isinstance(ident, str) or not (ZCODE_IDENT if zcode else IDENT).fullmatch(ident):
        return []
    header = con.execute("SELECT directory,parent_id FROM session WHERE id=? AND time_archived IS NULL",
                         (ident,)).fetchone()
    if not header or header != (cwd, parent):
        return []
    # Bound each value in SQL before it crosses into Python, and bound the total incrementally.
    order, part_order = ("sequence,id", "sequence,id") if zcode else ("time_created,id", "id")
    cursor = con.execute(
        "SELECT id,time_created,CASE WHEN length(data)<=? THEN data END FROM message "
        "WHERE session_id=? AND time_created>=? "
        f"AND (?=0 OR time_created<=?) ORDER BY {order} LIMIT ?",
        (MAX_RECORD, ident, int(since * 1000), int(until * 1000), int(until * 1000), MAX_ROWS + 1),
    )
    messages = []
    parts = {}
    count, size = 0, 0
    for mid, at, record in cursor:
        if not isinstance(record, str) or len(messages) >= MAX_ROWS:
            raise ClientError("Native message exceeds the local reader limit")
        size += len(record.encode())
        if size > tx.MAX_SOURCE:
            raise ClientError("Native journal has too much data for automatic capture")
        messages.append((mid, at, record))
        for native, raw in con.execute(
            "SELECT id,CASE WHEN length(data)<=? THEN data END FROM part "
            f"WHERE message_id=? AND session_id=? ORDER BY {part_order}", (MAX_RECORD, mid, ident),
        ):
            if not isinstance(raw, str):
                raise ClientError("Native message part exceeds the local reader limit")
            count, size = count + 1, size + len(raw.encode())
            if count > MAX_ROWS or size > tx.MAX_SOURCE:
                raise ClientError("Native journal has too much data for automatic capture")
            parts.setdefault(mid, []).append((native, tx.obj(json.loads(raw))))
    return [(mid, tx.timestamp(at), tx.obj(json.loads(raw)), parts.get(mid, [])) for mid, at, raw in messages]


def _visible(parts):
    return "\n".join(p["text"] for _, p in parts if p.get("type") == "text" and not p.get("synthetic")
                     and not p.get("ignored") and isinstance(p.get("text"), str) and p["text"].strip())


def _prompt(parts, runtime):
    text = _visible(parts)
    if runtime != RUNTIME or not text.startswith("<host_context>\n"):
        return text
    context, marker, visible = text.partition("\n</host_context>\n\n")
    # The Flash Desktop bridge prefixes the real input with workspace config,
    # system reminders and an input reference. Never send the wrapper.
    return visible if marker and _HOST_INPUT.search(context) else ""


def _turns(messages, cwd, *, delegated_agent=None, runtime=RUNTIME):
    from . import zcode_session

    active = {}
    ended = set()
    known_reads = {}
    for mid, at, message, parts in messages:
        role = message.get("role")
        if role == "user":
            text = "" if message.get("synthetic") else _prompt(parts, runtime)
            if at and text:
                active[mid] = tx.Turn(mid, at, cwd, [text], capture_source=f"{runtime}-journal")
            continue
        parent = message.get("parentID")
        if role != "assistant" or not isinstance(parent, str) or parent in ended or parent not in active:
            continue
        turn = active[parent]
        location = tx.obj(message.get("path")).get("cwd")
        if location != cwd or (runtime == RUNTIME and message.get("mode") != (delegated_agent or RUNTIME)):
            ended.add(parent)
            continue
        turn.observe_model(message.get("modelID") or message.get("modelId"))
        for native, p in parts:
            name = p.get("tool")
            if p.get("type") != "tool" or not isinstance(name, str) or name.casefold() in {"thinking", "reasoning"}:
                continue
            call = p.get("callID") or native
            result = tx.obj(p.get("state"))
            turn.call(call, name, result.get("input"))
            if runtime == "zcode" and isinstance(call, str) and call in turn.calls:
                zcode_session.read_witness(turn, call, name, result, known_reads)
                if edge := zcode_session.delegation(name, call, p, result):
                    turn.delegations.append(edge)
            if result.get("status") == "completed" and result.get("output") is not None:
                turn.result(call, tx.tool_result_content(result["output"]))
                if runtime == RUNTIME and (edge := _qwen_edge(name, call, result)):
                    turn.delegations.append(edge)
            elif result.get("status") == "error" and result.get("error") is not None:
                turn.result(call, tx.tool_result_content(result["error"]), True)
        when = tx.timestamp(tx.obj(message.get("time")).get("completed"))
        terminal = any(p.get("type") == "step-finish" and p.get("reason") == "stop" for _, p in parts)
        if message.get("error") or message.get("finish") not in {"stop", "tool-calls", None}:
            ended.add(parent)
        elif message.get("finish") == "stop" and terminal and when >= turn.start and (answer := _visible(parts)):
            turn.response, turn.completed = answer, when
            ended.add(parent)
    return [turn for turn in active.values() if turn.completed]


def _qwen_edge(name, call, result):
    if name.casefold() not in {"task", "subagent"} or not isinstance(call, str):
        return None
    metadata, args = tx.obj(result.get("metadata")), tx.obj(result.get("input"))
    child = metadata.get("sessionId") or metadata.get("sessionID")
    agent, prompt = args.get("subagent_type"), args.get("prompt")
    time = tx.obj(result.get("time"))
    start, end = tx.timestamp(time.get("start")), tx.timestamp(time.get("end"))
    if (not isinstance(child, str) or not IDENT.fullmatch(child) or not isinstance(agent, str) or not agent.strip()
            or not isinstance(prompt, str) or not prompt.strip() or not 0 < start <= end):
        return None
    return {"call": call, "id": child, "parent": metadata.get("parentSessionId"), "agent": agent, "prompt": prompt,
            "start": start, "end": end}


def _qwen_attach(con, turn, ident, cwd, seen, *, depth=0):
    from .agent_threads import MAX_THREADS, _attach

    for edge in turn.delegations:
        child, call, prompt = edge["id"], edge["call"], edge["prompt"]
        if (edge["parent"] not in (None, ident) or not turn.start <= edge["start"] <= turn.completed
                or call not in turn.results or turn.results[call][1]):
            continue
        if depth >= 4 or len(seen) >= MAX_THREADS or child in seen:
            turn.waiting_for_children = True
            continue
        upper = min(turn.completed, edge["end"])
        raw = _load(con, child, cwd, parent=ident, since=edge["start"], until=upper)
        runs = [t for t in _turns(raw, cwd, delegated_agent=edge["agent"])
                if edge["start"] <= t.start <= t.completed <= upper and t.prompts == [prompt]]
        original = len(turn.children)
        if len(runs) != 1 or not _attach(turn, Path(cwd).resolve(), child, edge["agent"], call, runs, prompt,
                                        started=edge["start"], finished=upper):
            turn.waiting_for_children = True
            continue
        seen.add(child)
        for link in turn.children[original:]:
            _qwen_attach(con, link.turn, child, cwd, seen, depth=depth + 1)
            turn.waiting_for_children |= link.turn.waiting_for_children


def parse(path, ident, cwd=None, since=0, *, authorize=None):
    with _reader(path) as con:
        if cwd is None:
            row = con.execute("SELECT directory FROM session WHERE id=? AND parent_id IS NULL", (ident,)).fetchone()
            cwd = row[0] if row else None
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or (authorize and not authorize(cwd)):
            return []
        turns = _turns(_load(con, ident, cwd, since=since), cwd)
        for turn in turns:
            _qwen_attach(con, turn, ident, cwd, {ident})
        return turns


def _zcode_completed(con, ident, cwd, messages, since):
    usage = con.execute("SELECT turn_id,user_message_id,tool_call_count,completed_at FROM turn_usage "
                        "WHERE session_id=? AND status='completed' AND cancelled_by_user=0 AND started_at>=? "
                        "ORDER BY started_at LIMIT ?", (ident, int(since * 1000), MAX_ROWS)).fetchall()
    evidence = {}
    for row in usage:
        key = row[1]
        if key:
            evidence[key] = None if key in evidence else row
    turns = []
    for turn in _turns(messages, cwd, runtime="zcode"):
        if row := evidence.get(turn.key):
            end = tx.timestamp(row[3])
            if not isinstance(row[0], str) or end < turn.start or type(row[2]) is not int:
                continue
            turn.key, turn.completed = row[0], end
            if row[2] != len(turn.calls):
                turn.capture_gaps.append("tool-result-unattributed")
            turns.append(turn)
    return turns


def _zcode_attach(con, parent, ident, cwd, notices, seen, *, depth=0):
    from .agent_threads import MAX_THREADS, _attach
    from .zcode_session import background_finishes

    for edge in parent.delegations:
        child, call = edge["id"], edge["call"]
        if depth >= 4 or len(seen) >= MAX_THREADS or child in seen:
            parent.waiting_for_children = True
            continue
        if (call not in parent.results or parent.results[call][1]
                or not parent.start <= edge["start"] <= parent.completed):
            continue
        header = con.execute("SELECT directory,parent_id,task_type,time_deleted,time_archived FROM session WHERE id=?",
                             (child,)).fetchone()
        if not header:
            parent.waiting_for_children = True
            continue
        if header != (cwd, ident, "subagent_child", None, None):
            continue
        upper = min(parent.completed, edge["end"])
        if edge["background"]:
            when, status = notices.get((parent.key, edge["agent"], call), (0, ""))
            if not when:
                parent.waiting_for_children = True
                continue
            if when < edge["end"]:
                parent.waiting_for_children = True
                continue
            if status != "completed":
                continue
            upper = when
        raw = _load(con, child, cwd, parent=ident, since=edge["start"], until=upper, zcode=True)
        runs = [turn for turn in _zcode_completed(con, child, cwd, raw, edge["start"])
                if turn.start >= edge["start"] and turn.completed <= upper
                and turn.prompts == [edge["prompt"]]]
        if len(runs) != 1:
            parent.waiting_for_children = True
            continue
        original = len(parent.children)
        if not _attach(parent, Path(cwd).resolve(), child, str(edge["label"]), call, runs, edge["prompt"],
                       started=edge["start"], finished=upper):
            parent.waiting_for_children = True
            continue
        seen.add(child)
        for link in parent.children[original:]:
            _zcode_attach(con, link.turn, child, cwd, background_finishes(raw), seen, depth=depth + 1)
            parent.waiting_for_children |= link.turn.waiting_for_children


def parse_zcode(path, ident, cwd=None, since=0, *, authorize=None):
    """A selected ZCode journal, tied to successful native turn-usage rows."""
    from .zcode_session import background_finishes

    if not isinstance(ident, str) or not ZCODE_IDENT.fullmatch(ident):
        return []
    with _reader(path, expected=ZCODE_DATABASE) as con:
        header = con.execute("SELECT directory FROM session WHERE id=? AND parent_id IS NULL AND time_deleted IS NULL "
                             "AND time_archived IS NULL AND task_type='interactive'", (ident,)).fetchone()
        if not header or (cwd is not None and header[0] != cwd):
            return []
        cwd = header[0]
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or (authorize and not authorize(cwd)):
            return []
        messages = _load(con, ident, cwd, since=since, zcode=True)
        turns = _zcode_completed(con, ident, cwd, messages, since)
        notices = background_finishes(messages)
        for turn in turns:
            _zcode_attach(con, turn, ident, cwd, notices, {ident})
        return turns


def handles(profile, cfg, runtime):
    """Enterprise QwenWork hooks and its desktop journal are separate modes."""
    if runtime != RUNTIME:
        return True
    from .qwenwork_hooks import configured

    return not configured(profile, cfg)


def zcode_owns(cfg, ident, cwd):
    """A desktop Session uses its journal even when the CLI Hooks are installed."""
    if not isinstance(ident, str) or not ZCODE_IDENT.fullmatch(ident) or not isinstance(cwd, str):
        return False
    path = Path((cfg.get("transcript_roots") or {}).get("zcode") or root("zcode")).expanduser() / ZCODE_DATABASE
    if not database(path, expected=ZCODE_DATABASE):
        return False
    try:
        with _reader(path, expected=ZCODE_DATABASE) as con:
            header = con.execute("SELECT directory,parent_id,time_deleted,time_archived,task_type FROM session "
                                 "WHERE id=?", (ident,)).fetchone()
            # Probe the expected turn schema as well, so an older database doesn't disable working Hooks.
            con.execute("SELECT turn_id,user_message_id,tool_call_count,cancelled_by_user,completed_at,started_at,"
                        "status FROM turn_usage LIMIT 0")
            con.execute("SELECT sequence FROM message LIMIT 0")
            con.execute("SELECT sequence FROM part LIMIT 0")
        return bool(header and Path(header[0]).is_absolute() and Path(header[0]).resolve() == Path(cwd).resolve())
    except (ClientError, OSError, TypeError, ValueError):
        return False


def qwenwork_covered_rows(profile, cfg, ident, project, rule, rows, now, *, start):
    """Reserve rows backed by the completed native journal, even in a reused workspace."""
    from .qwenwork_hooks import configured

    if configured(profile, cfg) or not isinstance(rows, list) or not rows:
        return set()
    path = Path((cfg.get("transcript_roots") or {}).get(RUNTIME) or root()).expanduser() / DATABASE
    if not database(path):
        return set()
    cutoff = max(rule[1], start, now - 72 * 3600)

    def normalized(text):
        return " ".join(text.split()) if isinstance(text, str) else ""

    wanted = {}
    for i, item in enumerate(rows):
        row = tx.obj(item)
        signature = normalized(row.get("prompt_text")), normalized(row.get("response_text"))
        if all(signature):
            wanted.setdefault(signature, []).append(i)
    if not wanted:
        return set()
    wanted_count = sum(map(len, wanted.values()))
    cwd, since = str(project), int(cutoff * 1000)
    native_id = ident if isinstance(ident, str) and IDENT.fullmatch(ident) else ""
    with _reader(path) as con:
        sessions = con.execute("SELECT id FROM session WHERE directory=? AND parent_id IS NULL "
                               "AND time_archived IS NULL AND time_updated>=? AND (?='' OR id=?) "
                               "ORDER BY time_updated DESC LIMIT 33", (cwd, since, native_id, native_id)).fetchall()
        if len(sessions) > 32:
            raise JournalBusy("Too many matching QwenWork Sessions; supply the verified native Session ID")
        covered = set()
        for (session_id,) in sessions:
            for turn in _turns(_load(con, session_id, cwd, since=cutoff), cwd):
                if turn.start < cutoff:
                    continue
                # Even if two authorized native Sessions used the same words,
                # the fallback must not manufacture a third copy.
                covered.update(wanted.get((normalized(turn.prompts[0]), normalized(turn.response)), ()))
            if len(covered) == wanted_count:
                break
    return covered


def discover(profile, cfg, now, *, runtime, authorize, queue, start):
    """Enumerate paths/IDs before authorizing and never queue child/remote/archived sessions."""
    rules = list(capture_policy(profile, runtime=runtime).values())
    global_since = capture_global_policy(profile).get(runtime)
    if global_since is not None:
        rules.append(global_since)
    name = filename(runtime)
    source = Path((cfg.get("transcript_roots") or {}).get(runtime) or root(runtime)).expanduser() / name
    if not rules or not database(source, expected=name) or not handles(profile, cfg, runtime):
        return {}
    cutoff = max(min(rules), start, now - 72 * 3600)
    state = profile_key(profile) / f"{runtime}-journal.json"
    prior, current = read_json(state, {}), {}
    with _reader(source, expected=name) as con:
        cutoff_ms = int(cutoff * 1000)
        if runtime == "zcode":
            # time_updated can precede the commit of the completed turn_usage row.
            rows = con.execute("SELECT s.id,s.directory,MAX(u.completed_at),COUNT(*) FROM turn_usage u "
                               "JOIN session s ON s.id=u.session_id WHERE u.started_at>=? AND u.completed_at>=? "
                               "AND u.status='completed' AND u.cancelled_by_user=0 AND s.parent_id IS NULL "
                               "AND s.time_archived IS NULL AND s.time_deleted IS NULL AND s.task_type='interactive' "
                               "GROUP BY s.id ORDER BY 3 DESC LIMIT 501", (cutoff_ms, cutoff_ms)).fetchall()
        else:
            rows = con.execute("SELECT id,directory,time_updated,0 FROM session WHERE parent_id IS NULL "
                               "AND time_archived IS NULL AND time_updated>=? ORDER BY time_updated DESC LIMIT 501",
                               (cutoff_ms,)).fetchall()
    for ident, cwd, updated, turn_count in rows[:500]:
        if (not isinstance(ident, str) or not (ZCODE_IDENT if runtime == "zcode" else IDENT).fullmatch(ident)
                or not isinstance(cwd, str)):
            continue
        if type(updated) is not int or not (rule := authorize(cwd)) or updated < max(rule[1], start) * 1000:
            continue
        key = fingerprint(str(source.resolve()), ident, *rule, cfg["url"], cfg["tenant"], cfg["user_id"])
        stamp = [updated, turn_count] if runtime == "zcode" else updated
        if prior.get(key) == stamp or queue(source.resolve(), ident, rule, cwd):
            current[key] = stamp
    if current != prior:
        atomic_json(state, current)
    return {f"{runtime}_journal_scan_limited": 1} if len(rows) > 500 else {}


def scan(profile, cfg, now):
    from . import capture

    counts = {}
    for runtime in sorted(RUNTIMES):
        if not capture._runtime_auto(cfg, runtime):
            continue

        def authorize(cwd):
            return capture.project_rule(profile, cwd, runtime=runtime)

        def queue(path, ident, rule, cwd):
            if not capture.allowed_source(str(path), runtime, cfg, profile):
                return False
            with capture.exclusive(profile_key(profile) / "inbox.lock", wait=True):
                return capture._queue(profile, cfg, runtime, path, ident, rule, terminal=True,
                                      observed_paths=(cwd,), workspace=cwd)

        try:
            counts.update(discover(profile, cfg, now, runtime=runtime, authorize=authorize,
                                   queue=queue, start=capture.watch_start(cfg, runtime)))
        except (OSError, ValueError, TypeError):
            counts[f"{runtime}_journal_unavailable"] = 1
    return counts
