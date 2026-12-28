"""Doubao Work (LarkShell) local session capture.

Each session lives under
``~/Library/Application Support/LarkShell/aha/users/<hash>/doubao/.doubao/agent_mode/workspace/.sessions/<sid>/``:
``agents/m_*/system/trajectory.jsonl`` holds OpenAI-style messages (no timestamps or cwd) and
``assignment.md`` holds append-only requests with ISO8601 timestamps. Team Skills are synced
into ``<workspace>/.user_skills``.
"""

from __future__ import annotations

import json
import os
import re
from bisect import bisect_right
from pathlib import Path

from .local import atomic_json, capture_global_policy, capture_policy, fingerprint, profile_key, read_json
from .transcripts import Turn, clean, obj, timestamp, tool_result_content

SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,160}")
ASSIGNMENT_HEADER = re.compile(r"^##\s+\[([^\]]+)\]\s*需求\s*$", re.MULTILINE)
BOARD_UPDATED = re.compile(r"_最后更新：([^_\s]+)_")
MAX_TRAJECTORY = 64 * 1024 * 1024
MAX_SESSION_SCAN = 2000
MATCH_WINDOW = 24 * 60 * 60
COMPLETION_UNCONFIRMED = "desktop-completion-unconfirmed"
WATCH_FORMAT = 2  # Revisit older scan checkpoints without changing receipt identities.
_IDB_ENTRY = re.compile(r'(\{[^{}]{1,8188}\})')
_LARK_CHAT = re.compile(r"(/[^\"\s\\]*lark-chats/[^\"\s\\]+)")


def workspaces():
    override = os.environ.get("DOUBAO_WORK_HOME")
    if override:
        path = Path(override).expanduser()
        return [path] if path.is_dir() and not path.is_symlink() else []
    base = Path.home() / "Library" / "Application Support" / "LarkShell" / "aha" / "users"
    roots = []
    try:
        users = sorted(base.iterdir())
    except OSError:
        users = []
    for user in users:
        if not user.is_dir() or user.is_symlink():
            continue
        workspace = user / "doubao" / ".doubao" / "agent_mode" / "workspace"
        if workspace.is_dir() and not workspace.is_symlink():
            roots.append(workspace)
    standalone = (Path.home() / "Library" / "Application Support" / "DoubaoWork" / "Default"
                  / ".doubaowork" / "agent_mode" / "workspace")
    if standalone.is_dir() and not standalone.is_symlink():
        roots.append(standalone)
    return roots


def default_skill_dir():
    roots = workspaces()
    if not roots:
        return None
    if Path("/Applications/DoubaoWork.app").is_dir():
        return next((root / ".user_skills" for root in roots if ".doubaowork" in root.parts),
                    roots[0] / ".user_skills")
    return roots[0] / ".user_skills"


def session_dirs(workspace):
    try:
        entries = [p for p in (Path(workspace) / ".sessions").iterdir()
                   if p.is_dir() and not p.is_symlink() and SESSION_ID.fullmatch(p.name)]
    except OSError:
        return []
    return sorted(entries, key=lambda path: _mtime(path), reverse=True)


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def system_paths(session_dir):
    agents = Path(session_dir) / "agents"
    try:
        dirs = sorted(p for p in agents.iterdir() if p.is_dir() and not p.is_symlink() and p.name.startswith("m_"))
    except OSError:
        return None, None
    for agent in dirs:
        system = agent / "system"
        trajectory = system / "trajectory.jsonl"
        if not system.is_symlink() and trajectory.is_file() and not trajectory.is_symlink():
            return trajectory, system / "assignment.md"
    return None, None


def assignment_turns(path):
    try:
        path = Path(path)
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            return []
        with path.open(encoding="utf-8", errors="replace") as stream:
            text = stream.read(2 * 1024 * 1024 + 1)
        if len(text) > 2 * 1024 * 1024:
            return []
    except OSError:
        return []
    headers = list(ASSIGNMENT_HEADER.finditer(text))
    turns = []
    for index, match in enumerate(headers):
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        started = timestamp(match.group(1))
        if not started:
            continue
        turns.append({"start": started, "prompt": text[match.end():end].strip()})
    return turns


def _board_updated(session_dir):
    try:
        text = (Path(session_dir) / "board.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    match = BOARD_UPDATED.search(text)
    return timestamp(match.group(1)) if match else 0


def _rows(path):
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_TRAJECTORY + 1)
    except OSError:
        return []
    if len(data) > MAX_TRAJECTORY:
        from .local import ClientError

        raise ClientError("Doubao Work transcript exceeds the 64 MiB reader limit")
    rows = []
    for line in data.splitlines(keepends=True):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except (ValueError, UnicodeError):
            if not line.endswith(b"\n"):
                break
            continue
        if isinstance(value, dict):
            rows.append(value)
    return rows


def _content(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for block in value:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return value["text"]
    return ""


def _fresh_segment():
    return {"prompts": [], "calls": {}, "results": {}, "models": [], "response": "", "terminal": False}


def _segments(rows, *, include_open=False):
    segments, current = [], None
    for row in rows:
        role = str(row.get("role") or "").strip().lower()
        if role == "user":
            text = _content(row.get("content")).strip()
            if current is not None and (current["terminal"] or current["response"] or current["calls"]):
                if current["terminal"] or current["response"] or include_open:
                    segments.append(current)
                current = _fresh_segment()
            elif current is None:
                current = _fresh_segment()
            if text:
                current["prompts"].append(text)
            continue
        if current is None:
            current = _fresh_segment()
        if role == "assistant":
            model = row.get("model")
            if isinstance(model, str) and model and model not in current["models"]:
                current["models"].append(model)
            calls = row.get("tool_calls")
            text = _content(row.get("content")).strip()
            has_calls = isinstance(calls, list) and bool(calls)
            if has_calls:
                for call in calls:
                    call = obj(call)
                    ident = call.get("id")
                    function = obj(call.get("function"))
                    name = function.get("name")
                    arguments = function.get("arguments")
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except ValueError:
                            pass
                    if isinstance(ident, str) and ident and isinstance(name, str) and name:
                        current["calls"][ident] = (name, arguments if arguments is not None else {})
                current["terminal"] = False
            if text:
                current["response"] = text
                current["terminal"] = not has_calls
        elif role == "tool":
            ident = row.get("tool_call_id")
            content = tool_result_content(row.get("content"))
            if isinstance(ident, str) and ident:
                error = bool(row.get("is_error") or row.get("error"))
                if not error and isinstance(content, str):
                    match = re.search(r"exited with code (\d+)", content[:400])
                    if match and match.group(1) != "0":
                        error = True
                    tool = current["calls"].get(ident, ("", None))[0].casefold()
                    if tool in {"read", "read_file", "readfile"} and content.startswith("File does not exist. Note:"):
                        error = True
                current["results"][ident] = (content, error)
    if current is not None and (current["response"] or current["calls"] or include_open and current["prompts"]):
        segments.append(current)
    if include_open:
        return segments
    return [segment for segment in segments if segment["response"] and segment["terminal"]
            and set(segment["calls"]) <= set(segment["results"])]


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _prompt_key(text):
    return re.sub(r"\]\([^)]*\)", "](", _norm(text))


def _prompt_match(prompt, candidates):
    key = _prompt_key(prompt)
    if not key:
        return False
    for item in candidates:
        other = _prompt_key(item)
        if not other:
            continue
        if key == other or key[:200] == other[:200]:
            return True
        if len(key) >= 10 and len(other) >= 10 and (key in other or other in key):
            return True
    return False


def _pair(meta, segments):
    # If the whole append sequence is present, position disambiguates repeated
    # requests. On a truncated projection, only uniquely matched prompts count.
    if len(meta) == len(segments) and all(
            _prompt_key(entry["prompt"]) == _prompt_key("\n".join(segment["prompts"]))
            or index == 0 and not segment["prompts"]
            for index, (entry, segment) in enumerate(zip(meta, segments))):
        return list(zip(meta, segments))
    pairs = [None] * len(segments)
    used = set()
    for index, segment in enumerate(segments):
        matches = [position for position, entry in enumerate(meta) if position not in used
                   and _prompt_match(entry["prompt"], segment["prompts"])]
        # Reused prompts in a truncated projection cannot be assigned by content.
        if len(matches) == 1:
            position = matches[0]
            pairs[index] = meta[position]
            used.add(position)
    remaining_meta = [entry for position, entry in enumerate(meta) if position not in used]
    remaining_segments = [index for index, entry in enumerate(pairs) if entry is None]
    # Older builds omit the initial user's text from the trajectory. Recover
    # it only when the dated assignments delimit exactly one remaining pair.
    if len(remaining_meta) == len(remaining_segments) == 1:
        index, = remaining_segments
        if not segments[index]["prompts"]:
            pairs[index] = remaining_meta[0]
    return list(zip(pairs, segments))


def _standalone_pairs(meta, segments, entries, finished):
    """Use assignment time and the app's nanosecond sequence, not prompt similarity."""
    starts = [entry["start"] for entry in meta]
    if starts != sorted(set(starts)):
        return {}
    by_prompt = {}
    for index, entry in enumerate(meta):
        by_prompt.setdefault(_norm(entry["prompt"]), []).append(index)
    disk = {}
    for segment in segments:
        matches = by_prompt.get(_norm("\n".join(segment["prompts"])), [])
        if len(matches) == 1:
            match, = matches
            old = disk.setdefault(match, segment)
            if old != segment:
                disk[match] = None
    native = {}
    anchors = {}
    for seq, run, row in entries:
        at = seq / 1_000_000_000
        index = bisect_right(starts, at) - 1
        if (index >= 0 and row.get("role") == "user"
                and _norm(_content(row.get("content"))) == _norm(meta[index]["prompt"])):
            anchors.setdefault(index, set()).add(run)
        native.setdefault((index, run), []).append((at, row))
    result = {}
    for index, runs in anchors.items():
        if len(runs) != 1:
            continue  # Multiple attempts of the same turn cannot share tool results.
        run, = runs
        archive = native[index, run]
        observed = _segments(row for _, row in archive)
        if (len(observed) == 1
                and _norm("\n".join(observed[0]["prompts"])) == _norm(meta[index]["prompt"])
                and archive[-1][1].get("role") == "assistant"):
            result[index] = (observed[0], archive[-1][0])
    for index, segment in disk.items():
        runs = anchors.get(index, set())
        if segment is None or len(runs) > 1:
            continue
        if index not in result:
            # When the app didn't retain the final append, a matching native
            # run's finished event confirms the exact projected answer.
            run = next(iter(runs), None)
            observed_rows = native.get((index, run), [])
            end = finished.get(run, 0) / 1000
            if not (max((at for at, _ in observed_rows), default=starts[index]) <= end <= starts[index] + MATCH_WINDOW
                    and (index + 1 == len(starts) or end < starts[index + 1])):
                end = 0
            # Never call a disk projection complete when the same run's
            # append sequence proves it omitted one of the native call IDs.
            calls = {call["id"] for _, row in observed_rows
                     for value in (row.get("tool_calls") or []) if isinstance((call := obj(value)).get("id"), str)}
            if not calls <= segment["calls"].keys():
                continue
            result[index] = (segment, end)
        else:
            saved, completed = result[index]
            # Disk can omit rows when it compacts; never blend contradictory turns.
            if saved["response"] != segment["response"] or any(
                    saved[field][key] != segment[field][key] for field in ("calls", "results")
                    for key in saved[field].keys() & segment[field].keys()):
                del result[index]
                continue
            result[index] = ({**saved, "calls": {**saved["calls"], **segment["calls"]},
                              "results": {**saved["results"], **segment["results"]},
                              "models": list(dict.fromkeys([*saved["models"], *segment["models"]]))}, completed)
    return result


def _larkshell_completed(workspace, ident, cwd, meta, rows, existing):
    """Restore only a missing assistant answer; tool IDs always come from the task's journal."""
    from .larkshell_session import completed_replies, directory_for

    if not cwd or len(workspace.parents) < 4:
        return
    candidates = set(range(len(meta))) - existing.keys()
    if not candidates:
        return
    segments = _segments(rows, include_open=True)
    recovered = {}
    for message, started, ended, prompt, answer in completed_replies(directory_for(workspace), workspace, ident, cwd):
        # The request time has one-second precision on this native build;
        # only a unique, exact prompt in the same second can join its assignment.
        positions = [i for i in candidates if _norm(meta[i]["prompt"]) == _norm(prompt)
                     and int(meta[i]["start"]) == int(started)]
        if len(positions) != 1 or sum(_norm(entry["prompt"]) == _norm(prompt) for entry in meta) != 1:
            continue
        index, = positions
        if index + 1 < len(meta) and ended >= meta[index + 1]["start"]:
            continue
        matches = [seg for seg in segments if _norm("\n".join(seg["prompts"])) == _norm(prompt)]
        if len(matches) != 1:
            continue
        seg, = matches
        if seg["terminal"] or set(seg["calls"]) != set(seg["results"]):
            continue
        projection = ({**seg, "terminal": True, "response": answer}, max(ended, meta[index]["start"]))
        witness = message, projection
        if recovered.setdefault(index, witness) != witness:
            recovered[index] = None
    existing.update({i: v[1] for i, v in recovered.items() if v is not None})


def _idb_pairs(text):
    # Adjacent data in a native database can belong to a different project.
    # Only an intact record with both keys can authorize a transcript.
    for match in _IDB_ENTRY.finditer(text):
        if '"folder_path"' not in match[1]:
            continue
        try:
            row = obj(json.loads(match[1]))
        except ValueError:
            continue
        primary, alternative = row.get("local_conversation_id"), row.get("sessionId")
        ident = primary or alternative
        folder = row.get("folder_path")
        if (isinstance(ident, str) and SESSION_ID.fullmatch(ident) and (not primary or alternative in (None, primary))
                and isinstance(folder, str) and len(folder) <= 1024 and Path(folder).is_absolute()):
            yield ident, folder


def _indexed_folders(workspace, wanted=None):
    from .larkshell_session import project_bindings

    try:
        user = Path(workspace).parents[3]
    except IndexError:
        return {}
    base = user / "profile_explorer" / "IndexedDB"
    try:
        folders = [p for p in base.iterdir() if p.is_dir() and not p.is_symlink()
                   and p.name in {"ahalet_doubao-chat_0.indexeddb.leveldb", "ahalet_doubao-chat_0.indexeddb.blob"}]
    except OSError:
        return {}
    mapping, conflicts = {}, set()

    def add(ident, cwd):
        if (wanted is None or ident in wanted) and mapping.setdefault(ident, cwd) != cwd:
            conflicts.add(ident)

    for ident, cwd in project_bindings(base / "ahalet_doubao-chat_0.indexeddb.leveldb", workspace, wanted):
        add(ident, cwd)
    for folder in folders[:4]:
        try:
            files = [p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()][:64]
        except OSError:
            continue
        for path in files:
            try:
                if path.stat().st_size > 16 * 1024 * 1024:
                    continue
                data = path.read_bytes()
            except OSError:
                continue
            for encoding in ("utf-8", "utf-16-le"):
                text = data.decode(encoding, errors="ignore")
                for ident, cwd in _idb_pairs(text):
                    add(ident, cwd)
    return {k: v for k, v in mapping.items() if k not in conflicts}


def _chats_match(started):
    if not started:
        return ""
    base = Path.home() / ".doubao/lark-chats"
    try:
        candidates = [p for p in base.glob("*/*") if p.is_dir() and not p.is_symlink()]
    except OSError:
        return ""
    best, gap = "", None
    for path in candidates:
        modified = _mtime(path)
        distance = abs(modified - started)
        if distance <= 30 * 60 and (gap is None or distance < gap):
            best, gap = str(path), distance
    return best


def _infer_cwd(rows):
    counts = {}
    for row in rows:
        blob = json.dumps(row, ensure_ascii=False)
        for match in _LARK_CHAT.finditer(blob):
            path = Path(match.group(1).rstrip(".,;:)'"))
            for candidate in (path, *path.parents):
                if "lark-chats" not in str(candidate):
                    break
                if candidate.is_dir():
                    counts[str(candidate)] = counts.get(str(candidate), 0) + 1
                    break
    return max(counts, key=counts.get) if counts else ""


def resolve_cwd(session_dir, workspace=None, rows=None, meta=None, *, exact=False):
    session_dir = Path(session_dir)
    workspace = Path(workspace) if workspace else session_dir.parent.parent
    if ".doubaowork" in workspace.parts:
        return ""  # Standalone project identity must come from the exact transport session.
    mapping = _indexed_folders(workspace, {session_dir.name})
    if cwd := mapping.get(session_dir.name):
        return cwd
    if exact:
        return ""
    started = meta[0]["start"] if meta else _mtime(session_dir)
    if cwd := _chats_match(started):
        return cwd
    if rows is None:
        trajectory, _ = system_paths(session_dir)
        rows = _rows(trajectory) if trajectory else []
    return _infer_cwd(rows)


def load_session(session_dir, workspace=None, *, journal=None, cwd=None, exact=False):
    from .doubao_journal import Journal, is_standalone

    session_dir = Path(session_dir)
    workspace = Path(workspace) if workspace else session_dir.parent.parent
    trajectory, assignment = system_paths(session_dir)
    if not trajectory:
        return None
    journal = journal if journal is not None else Journal(workspace)
    cwd = cwd or journal.project(session_dir.name)
    if not cwd and exact:
        cwd = resolve_cwd(session_dir, workspace, exact=True)
        if not cwd:
            return None
    rows = _rows(trajectory)
    segments = _segments(rows)
    meta = assignment_turns(assignment) if assignment else []
    cwd = cwd or resolve_cwd(session_dir, workspace, rows, meta)
    board = _board_updated(session_dir)
    standalone = is_standalone(workspace)
    if standalone:
        entries = journal.entries(session_dir.name, trajectory.resolve())
        by_assignment = _standalone_pairs(meta, segments, entries, journal.completion(session_dir.name))
        if any(not finished for _, finished in by_assignment.values()):
            by_assignment = _standalone_pairs(meta, segments, entries, journal.completion(session_dir.name, local=True))
    else:
        indices = {id(entry): index for index, entry in enumerate(meta)}
        by_assignment = {indices[id(entry)]: (segment, 0) for entry, segment in _pair(meta, segments)
                         if entry is not None}
        _larkshell_completed(workspace, session_dir.name, cwd, meta, rows, by_assignment)
    missing = [entry["start"] for index, entry in enumerate(meta) if index not in by_assignment]
    turns = []
    for index, entry in enumerate(meta):
        if index not in by_assignment:
            continue
        segment, finished = by_assignment[index]
        prompt = entry["prompt"]
        if not prompt:
            continue
        # An updated transcript mtime is not a timestamp for an old user turn.
        started = entry["start"]
        if not started:
            continue
        completed = started
        if finished >= started:
            completed = finished
        elif index + 1 < len(meta):
            following = meta[index + 1]
            if following["start"] > started:
                completed = following["start"]
        else:
            completed = max(started, board)
        turns.append({
            # The app can rewrite/compact trajectory.jsonl across turns. The
            # append-only assignment identity survives disappearing segments.
            "key": f"{session_dir.name}:{fingerprint(started, prompt)[:24]}",
            "prompt": prompt,
            "response": segment["response"],
            "start": started,
            "completed": completed,
            "terminal": bool(finished or not standalone or index + 1 < len(meta)),
            "calls": segment["calls"],
            "results": segment["results"],
            "cwd": cwd,
            "models": segment["models"],
        })
    return {"sid": session_dir.name, "cwd": cwd, "turns": turns, "trajectory": str(trajectory),
            "unavailable_turns": len(missing), "unavailable_starts": missing}


def parse(path, ident, *, journal=None, cwd=None, exact=False, unavailable=None):
    trajectory = Path(path)
    session_dir = trajectory.parents[3] if len(trajectory.parents) > 3 else trajectory.parent
    if session_dir.name != ident or session_dir.parent.name != ".sessions":
        return []
    data = load_session(session_dir, journal=journal, cwd=cwd, exact=exact)
    if not data:
        return []
    if unavailable is not None:
        unavailable.extend(data["unavailable_starts"])
    turns = []
    for item in data["turns"]:
        if not item["response"]:
            continue
        turn = Turn(key=item["key"], start=item["start"], cwd=item["cwd"], prompts=[item["prompt"]],
                    response=item["response"], completed=item["completed"], capture_source="native-trajectory")
        if not item["terminal"]:
            turn.capture_gaps.append(COMPLETION_UNCONFIRMED)
        for model in item["models"]:
            turn.observe_model(model)
        for call_id, (name, arguments) in item["calls"].items():
            turn.call(call_id, name, arguments)
        for call_id, (content, error) in item["results"].items():
            turn.result(call_id, content, error)
        turns.append(turn)
    if turns and data.get("cwd"):
        from .doubao_children import enrich

        enrich(turns, session_dir, trajectory, data["cwd"])
    return turns


def _candidates(session_id, project=None):
    result = []
    for workspace in workspaces():
        dirs = session_dirs(workspace)
        if isinstance(session_id, str) and session_id:
            direct = next((path for path in dirs if path.name == session_id), None)
            if direct:
                return [(direct, workspace)]
        result.extend((path, workspace) for path in dirs[:120])
    return result


def _match_rows(rows, turns):
    matched, used, pending = {}, set(), []
    for position, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("tool_calls"):
            continue
        found = [index for index, item in enumerate(turns)
                 if index not in used and _prompt_match(row.get("prompt_text"), [item["prompt"]])]
        if len(found) == 1:
            matched[position] = found[0]
            used.add(found[0])
        else:
            pending.append(position)
    remaining = [index for index in range(len(turns)) if index not in used]
    if pending and len(pending) == len(remaining):
        for position, index in zip(pending, remaining):
            matched[position] = index
    elif pending:
        for position in pending:
            at = timestamp(rows[position].get("timestamp")) if rows[position].get("timestamp") else 0
            best, gap = None, None
            for index in remaining:
                if index in used:
                    continue
                created = float(turns[index]["start"] or 0)
                distance = abs(created - at) if at and created else 0
                if best is None or distance < gap:
                    best, gap = index, distance
            if best is not None and (not at or gap <= MATCH_WINDOW):
                matched[position] = best
                used.add(best)
    return matched


def _convert(item, mode):
    calls, results = [], []
    for call_id, (name, arguments) in item["calls"].items():
        if not isinstance(call_id, str) or not call_id or not isinstance(name, str) or not name:
            continue
        raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False, default=str)
        calls.append({"id": call_id, "type": "function", "function": {"name": name, "arguments": clean(raw, mode)}})
        result = item["results"].get(call_id)
        if result is None:
            continue
        content, error = result
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
        results.append({"tool_call_id": call_id, "tool_name": name,
                        "content": clean(text, mode), "has_error": bool(error)})
    return calls, results


def merge_report_turns(profile, session_id, rows, *, project=None, tool_content="text"):
    """Fill tool calls/results missing from a Skill report using the local trajectory."""
    if not rows:
        return 0
    best, best_matches = None, {}
    for session_dir, workspace in _candidates(session_id, project):
        if session_dir.name != session_id:
            continue
        if not project or not (workspace_path := _native_project(workspace, session_id, session_dir)):
            continue
        if Path(workspace_path).resolve() != Path(project).resolve():
            continue
        data = load_session(session_dir, workspace, cwd=workspace_path)
        if not data or not data["turns"]:
            continue
        matches = _match_rows(rows, data["turns"])
        if len(matches) > len(best_matches):
            best, best_matches = data, matches
        if len(best_matches) >= len(rows):
            break
    if not best:
        return 0
    enriched = 0
    for position, index in best_matches.items():
        item = best["turns"][index]
        if not item["calls"]:
            continue
        rows[position]["tool_calls"], rows[position]["tool_results"] = _convert(item, tool_content)
        enriched += 1
    return enriched


def _native_project(workspace, ident, session_dir):
    from .doubao_journal import Journal, is_standalone

    return (Journal(workspace).project(ident) if is_standalone(workspace)
            else resolve_cwd(session_dir, workspace, exact=True))


def projection_stamp(trajectory):
    """Detect an edited LarkShell draft without rereading its contents."""
    result = []
    for path in (trajectory, trajectory.with_name("assignment.md")):
        try:
            st = path.lstat()
        except FileNotFoundError:
            result.append(None)
        else:
            result.append([st.st_ino, st.st_mtime_ns, st.st_size])
    return result


def prepare_larkshell_upload(source, pending_path, item, now, quiet, online):
    """Refresh drafts before sending; only the first attempted packet is immutable."""
    from .capture import MAX_WAIT_SECONDS

    packet = item["packet"]
    expired = now - item["recorded_at"] >= MAX_WAIT_SECONDS
    stale = "turn_unavailable" if expired else "waiting"
    if packet.get("projection_advanced"):
        return stale
    try:
        current = projection_stamp(source)
    except OSError:
        return stale
    if any(stamp is not None and stamp != old for stamp, old in zip(current, packet["projection"])):
        # An apparent final answer can be followed by more tools. If we saw a
        # write, loss of those files is not evidence that the old draft is valid.
        marker = pending_path.parent.parent / "capture-inbox" / f"{item['key']}.end.json"
        packet["projection_advanced"] = True
        atomic_json(marker, item)
        return stale
    if now - packet["settle_after"] < quiet:
        return "waiting"
    if online:
        atomic_json(pending_path, packet)
    return None


def discover(profile, now):
    """Watch the default LarkShell workspaces (or an explicit transcript root)."""
    from . import capture
    from .doubao_journal import Journal, is_standalone
    from .larkshell_session import storage_stamp

    cfg = read_json(profile_key(profile) / "config.json", {})
    if not capture._runtime_auto(cfg, "doubao-work"):
        return {}
    configured = (cfg.get("transcript_roots") or {}).get("doubao-work")
    rules = capture_policy(profile, runtime="doubao-work")
    cutoffs = list(rules.values())
    global_since = capture_global_policy(profile).get("doubao-work")
    if global_since is not None:
        cutoffs.append(global_since)
    if not cutoffs:
        return {}
    candidates = [Path(configured).expanduser()] if configured else workspaces()
    roots = [Path(root).expanduser().resolve() for root in candidates if Path(root).expanduser().is_dir()]
    if not roots:
        return {}
    state_path = profile_key(profile) / "doubao-work-watch.json"
    prior = read_json(state_path, {})
    touched, scanned = {}, 0
    since = max(min(cutoffs), capture.watch_start(cfg, "doubao-work"), now - MATCH_WINDOW)
    for root in roots:
        journal = None
        standalone = is_standalone(root)
        journal_stamp = fingerprint([Journal.stamp(root), Journal.completion_stamp(root)] if standalone else
                                    storage_stamp(root))
        for session_dir in session_dirs(root):
            scanned += 1
            if scanned > MAX_SESSION_SCAN:
                break
            trajectory, assignment = system_paths(session_dir)
            if not trajectory:
                continue
            try:
                observed = trajectory.stat()
                requested = assignment.lstat()
            except OSError:
                continue
            if observed.st_mtime < since or not observed.st_size or observed.st_nlink != 1:
                continue
            key = str(trajectory)
            stamps = [[st.st_ino, st.st_mtime_ns, st.st_size] for st in (observed, requested)]
            signature = [WATCH_FORMAT, stamps, journal_stamp, cfg["url"], cfg["tenant"], cfg["user_id"],
                         capture.watch_start(cfg, "doubao-work")]
            if prior.get(key) == signature:
                touched[key] = signature
                continue
            if journal is None:
                journal = Journal(root)
            cwd = journal.project(session_dir.name) if standalone else resolve_cwd(session_dir, root, exact=True)
            rule = capture.project_rule(profile, cwd, runtime="doubao-work") if cwd else None
            if not rule or observed.st_mtime < rule[1]:
                continue
            age = now - max(observed.st_mtime, requested.st_mtime)
            if age < 2:
                continue
            # LarkShell can rotate the binding out of its log before the idle
            # window ends. Pin a packet while its native scope is verifiable.
            try:
                ready = _pin_turns(profile, cfg, trajectory, session_dir.name, rule, since, cwd, journal, now,
                                   terminal_only=standalone and age < capture.QUIET_SECONDS,
                                   projection=None if standalone else stamps)
            except (OSError, ValueError, TypeError):
                ready = False
            if not ready:
                continue
            touched[key] = signature
    if touched != prior:
        atomic_json(state_path, touched)
    return {"doubao_work_scan_limited": 1} if scanned > MAX_SESSION_SCAN else {}


def _pin_turns(profile, cfg, trajectory, ident, rule, since, cwd, journal, now, *, terminal_only, projection=None):
    """Pin authorized complete packets before a projection rotation or an HTTP attempt."""
    from . import capture, receipts
    from . import transcripts as tx
    from .agent_threads import filter_targets, mark_unavailable, ready_prefix

    runtime = "doubao-work"
    base = profile_key(profile)
    marker = capture._marker(cfg, runtime, ident, rule)
    old_queue = base / "capture-inbox" / f"{marker}.stop.json"
    if old_queue.is_file():
        return False  # An older writer may have sent this exact range and still be awaiting its receipt.
    source = capture.allowed_source(str(trajectory), runtime, cfg, profile)
    if source != trajectory:
        return False
    cutoff = max(rule[1], capture.watch_start(cfg, runtime))
    unavailable = []
    parsed = parse(trajectory, ident, journal=journal, cwd=cwd, unavailable=unavailable)
    if projection is not None and projection_stamp(trajectory) != projection:
        return False  # The two-file projection changed under the parser.
    turns = tx.project_turns(parsed, rule[0], max(since, cutoff))
    waiting = terminal_only and any(COMPLETION_UNCONFIRMED in turn.capture_gaps for turn in turns)
    if waiting:
        turns = [turn for turn in turns if COMPLETION_UNCONFIRMED not in turn.capture_gaps]
    ready = ready_prefix(turns, now)
    mark_unavailable(ready)
    source_id = fingerprint(runtime, ident)
    received, reviewed = receipts.received_turns(receipts.receipt_directory(profile, cfg, source_id))
    mode = cfg.get("tool_content", "text")

    def owns(path):
        return capture.project_rule(profile, path, runtime=runtime) == rule

    for turn in ready:
        marker = capture._marker(cfg, runtime, ident, rule, turn.key)
        paths = {turn.cwd, *turn.paths}
        if not all(owns(path) for path in paths) or receipts.is_received(turn, source_id, received, reviewed):
            continue
        existing = base / "capture-inbox" / f"{marker}.end.json"
        if existing.exists():
            previous = read_json(existing, {}).get("packet", {})
            if (projection is None or "projection" not in previous or previous["projection"] == projection
                    or (base / "capture-pending" / f"{marker}.json").exists()):
                continue  # Only replace a changed LarkShell draft that has never been sent.
        paths.update(filter_targets(turn, owns))
        payload = tx.envelope(runtime, ident, cfg["user_id"], [turn], fit_tool_text=True,
                              **capture.evidence_options(profile, runtime, mode))
        packet = {"payload": payload, "payload_hash": capture._payload_hash(payload), "last": turn.key,
                  "paths": sorted(paths), "tool_content": mode, "cutoff": cutoff}
        if projection is not None:
            packet["projection"] = projection
            packet["settle_after"] = max(stamp[1] for stamp in projection) / 1e9
        with capture.exclusive(base / "inbox.lock", wait=True):
            if not capture._queue(profile, cfg, runtime, source, ident, rule, terminal=True,
                                  turn_key=turn.key, pinned=packet):
                return False
    return not waiting and len(ready) == len(turns) and not any(
        max(since, cutoff) <= at and now - at < capture.QUIET_SECONDS for at in unavailable)
