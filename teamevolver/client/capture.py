"""Hook inbox (no network) and an explicitly started background capture worker."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from . import bundles, kimi_session, receipts, transcripts
from .http import ApiError
from .local import (
    ClientError,
    atomic_json,
    capture_global_policy,
    capture_policy,
    config,
    evolution_eligible,
    evolution_retry_allowed,
    fingerprint,
    home,
    profile_key,
    read_json,
)
from .local import (
    automatic_project_rule as project_rule,
)
from .native_snapshots import snapshot as snapshot

QUIET_SECONDS = 5 * 60
MAX_WAIT_SECONDS = 72 * 60 * 60
MAX_PENDING = 500
SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,160}")
SNAPSHOT_RUNTIMES = {"opencode", "pi-agent", "hermes-agent"}
FILE_HOOK_RUNTIMES = {"codex", "claude-code", "cursor", "qoder", "kimi-code", "zcode", "antigravity", "trae"}
MANAGED_HOOK_RUNTIMES = {"cursor", "qoder", "kimi-code", "zcode", "antigravity", "trae", "qwenwork"}
GENERATION_RUNTIMES = {"cursor", "zcode", "trae", "qwenwork"}
JOURNAL_RUNTIMES = {"qwenwork", "zcode"}


@contextmanager
def exclusive(path, *, wait=False):
    """Per-profile OS lock: releases on crash and serializes workers/writers."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ClientError("Another TE client process owns this operation") from exc
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ClientError("Another TE client process owns this operation") from exc
        yield


def runtime_root(runtime):
    if runtime in JOURNAL_RUNTIMES:
        from .desktop_journals import root

        return root(runtime)
    if runtime == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser() / "sessions"
    if runtime == "claude-code":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser() / "projects"
    if runtime == "qoder":
        from .native_hooks import qoder_home

        return qoder_home() / "projects"
    if runtime == "kimi-code":
        from .native_hooks import kimi_home

        return kimi_home() / "sessions"
    if runtime == "deepseek-harness":
        return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh").expanduser() / "sessions"
    if runtime == "workbuddy":
        return runtime_roots("workbuddy")[0]
    if runtime == "doubao-work":
        from . import doubao_work

        roots = doubao_work.workspaces()
        return roots[0] if roots else None
    return None


def runtime_roots(runtime):
    if runtime == "antigravity":
        from . import antigravity

        return antigravity.roots()
    if runtime == "trae":
        from . import trae_cli

        return [trae_cli.root()]
    if runtime == "qoder":
        from .qoder_capture import roots

        return roots()
    if runtime == "doubao-work":
        from . import doubao_work

        return doubao_work.workspaces()
    if runtime == "workbuddy":
        roots = []
        for base in (os.environ.get("WORKBUDDY_HOME"), os.environ.get("CODEBUDDY_HOME")):
            if base:
                roots.append(Path(base).expanduser() / "projects")
        roots.extend(Path.home() / name / "projects" for name in (".workbuddy", ".workbuddy-ai", ".codebuddy"))
        return roots
    root = runtime_root(runtime)
    return [root] if root else []


def source_roots(runtime, cfg):
    configured = (cfg.get("transcript_roots") or {}).get(runtime)
    return [Path(configured).expanduser()] if configured else runtime_roots(runtime)


def watch_start(cfg, runtime):
    return (cfg.get("transcript_roots_since") or {}).get(runtime, cfg.get("harness_watch_since", 0))


def allowed_source(path, runtime, cfg, profile=None, *, generation_event=False):
    if not isinstance(path, str) or not path:
        return None
    path = Path(path).expanduser()
    if not path.is_absolute():
        return None
    path = path.resolve()
    if path.exists():
        if not path.is_file() or path.stat().st_nlink != 1:
            return None
    if runtime in SNAPSHOT_RUNTIMES:
        root = (profile_key(profile) / "capture-snapshots").resolve() if profile else None
        return path if root and path.parent == root and path.suffix == ".jsonl" else None
    if generation_event:
        root = (profile_key(profile) / f"{runtime}-generations").resolve()
        return path if runtime in GENERATION_RUNTIMES and path.parent == root and path.suffix == ".json" else None
    resolved = [root.resolve() for root in source_roots(runtime, cfg)]
    if runtime in JOURNAL_RUNTIMES:
        from .desktop_journals import database, filename

        if path.parent in resolved and path.name == filename(runtime) and (not path.exists() or database(
                path, expected=filename(runtime))):
            return path
        return None
    extension = path.suffix == ".jsonl" or (runtime == "deepseek-harness" and HARNESS_ARTIFACT.fullmatch(path.name))
    if extension and any(path.is_relative_to(root) for root in resolved):
        return path
    return None


def enqueue(profile, runtime, event):
    """Record only a path and scope; never read a transcript from the Hook."""
    with exclusive(profile_key(profile) / "inbox.lock", wait=True):
        return _enqueue(profile, runtime, event)


def _enqueue(profile, runtime, event):
    cfg = config(profile)
    if runtime not in {*transcripts.RUNTIMES, *GENERATION_RUNTIMES} or not isinstance(event, dict):
        return False
    if runtime == "cursor":
        return _cursor_event(profile, cfg, event)
    if runtime in SNAPSHOT_RUNTIMES:
        return False  # Plugins write their own scoped, validated snapshots.
    if runtime in MANAGED_HOOK_RUNTIMES and not _runtime_auto(cfg, runtime):
        return False
    if runtime == "antigravity":
        return _antigravity_event(profile, cfg, event)
    if runtime in {"trae", "qwenwork"}:
        from .desktop_hooks import record

        return record(profile, cfg, runtime, event, authorize=lambda cwd: project_rule(profile, cwd, runtime=runtime),
                      marker=_marker, queue=_queue)
    event_type = event.get("hook_event_name")
    ident = event.get("session_id")
    if not isinstance(ident, str) or not SESSION_ID.fullmatch(ident):
        return False
    rule = project_rule(profile, event.get("cwd"), runtime=runtime)
    if runtime == "zcode":
        return not event.get("agent_id") and _zcode_event(profile, cfg, event, ident, rule)
    if (event_type not in {"Stop", "SessionEnd"} or event.get("agent_id")
            or event.get("stop_hook_active") or (event_type == "Stop" and event.get("background_tasks"))):
        return False
    if runtime == "kimi-code":
        return _kimi_event(profile, cfg, event, ident, rule)
    if not rule or not (source := allowed_source(event.get("transcript_path"), runtime, cfg, profile)):
        return False
    return _queue(profile, cfg, runtime, source, ident, rule, terminal=event_type == "SessionEnd")


def _antigravity_event(profile, cfg, event):
    from . import antigravity

    runtime = antigravity.RUNTIME
    ident, cwd, roots = event.get("conversationId"), event.get("cwd"), event.get("workspacePaths")
    parent = event.get("rootConversationId", ident)
    if (event.get("hookEventName") not in antigravity.EVENTS or not isinstance(ident, str) or
            not SESSION_ID.fullmatch(ident) or not isinstance(parent, str) or not SESSION_ID.fullmatch(parent) or
            not isinstance(roots, list) or not roots or len(roots) > 32):
        return False
    rule = project_rule(profile, cwd, runtime=runtime)
    # Every mounted workspace must resolve to the same authorized destination.
    if not rule or not all(project_rule(profile, root, runtime=runtime) == rule for root in roots):
        return False
    source = allowed_source(event.get("transcriptPath"), runtime, cfg, profile)
    roots_to_read = source_roots(runtime, cfg)
    if not source or not antigravity.transcript_path(source, ident, roots_to_read):
        return False
    resolved = str(Path(cwd).resolve())
    paths = [resolved, *sorted({str(Path(root).resolve()) for root in roots} - {resolved})]
    if parent != ident:
        return antigravity.record_child(profile, cfg, rule, source, ident, parent, event, paths, now=time.time())
    return antigravity.record(profile, cfg, rule, source, ident, event, paths,
                              queue=_queue, marker=_marker, now=time.time())


def _kimi_event(profile, cfg, event, ident, rule):
    turn = event.get("turn_id")
    reply = event.get("response_text")
    if (not rule or event.get("hook_event_name") != "Stop" or type(turn) is not int or turn < 0
            or event.get("finish_reason") != "completed" or not isinstance(reply, str) or not reply.strip()
            or event.get("client_type") != "kimi_code_cli"):
        return False
    root = (cfg.get("transcript_roots") or {}).get("kimi-code") or runtime_root("kimi-code")
    source = allowed_source(event.get("transcript_path"), "kimi-code", cfg, profile)
    if (not source or kimi_session.wire_path(source, ident, Path(root).resolve()) is None
            or kimi_session.session_state(source, ident).get("clientKind") != "cli"):
        return False
    return _queue(profile, cfg, "kimi-code", source, ident, rule, terminal=True, turn_key=str(turn),
                  answer_digest=fingerprint(reply.strip()))


def _zcode_event(profile, cfg, event, ident, rule):
    from . import desktop_journals, hook_generations, zcode_session

    turn, cwd = event.get("turnId"), event.get("cwd")
    if type(turn) is int and turn >= 0:
        turn = str(turn)
    at = transcripts.timestamp(event.get("timestamp"))
    if (not rule or not isinstance(turn, str) or not SESSION_ID.fullmatch(turn)
            or at < rule[1] or not (payload := zcode_session.event_payload(event))):
        return False
    if desktop_journals.zcode_owns(cfg, ident, cwd):
        return False  # Hooks are the fallback for Sessions not owned by the readable journal.
    marker = _marker(cfg, "zcode", ident, rule, turn)
    if (profile_key(profile) / "capture-cursors" / f"{marker}.json").exists():
        return False
    return hook_generations.record(profile, cfg, rule, ident, turn, payload, queue=_queue, marker=marker,
                                   authorized_cwd=str(Path(cwd).resolve()), runtime="zcode", now=at)


def _marker(cfg, runtime, ident, rule, turn_key=None):
    root, since = rule
    parts = (runtime, root, ident, since, cfg["url"], cfg["tenant"], cfg["user_id"])
    return fingerprint(*parts, turn_key) if turn_key else fingerprint(*parts)


def _cursor_event(profile, cfg, event):
    from . import hook_generations

    roots = event.get("workspace_roots")
    ident, generation = event.get("conversation_id"), event.get("generation_id")
    if (not _runtime_auto(cfg, "cursor") or not isinstance(roots, list) or len(roots) != 1
            or not all(isinstance(value, str) and SESSION_ID.fullmatch(value) for value in (ident, generation))):
        return False
    cwd = roots[0]
    rule = project_rule(profile, cwd, runtime="cursor")
    actual = event.get("cwd")
    if not rule or (actual is not None and project_rule(profile, actual, runtime="cursor") != rule):
        return False
    marker = _marker(cfg, "cursor", ident, rule, generation)
    if (profile_key(profile) / "capture-cursors" / f"{marker}.json").exists():
        return False
    return hook_generations.record(profile, cfg, rule, ident, generation, event, queue=_queue,
                                   marker=marker, authorized_cwd=str(Path(cwd).resolve()))


def _queue(profile, cfg, runtime, source, ident, rule, *, terminal=False, turn_key=None, answer_digest=None,
           observed_paths=(), workspace=None, pinned=None):
    root, since = rule
    queue = profile_key(profile) / "capture-inbox"
    marker = _marker(cfg, runtime, ident, rule, turn_key)
    # Separate Stop and SessionEnd receipts so a racing Stop cannot postpone a closed Session.
    path = queue / f"{marker}.{'end' if terminal else 'stop'}.json"
    if not path.exists() and queue.is_dir() and sum(1 for _ in queue.glob("*.json")) >= MAX_PENDING:
        return False
    atomic_json(path, {"runtime": runtime, "path": str(source), "id": ident, "root": root,
                       "since": since, "recorded_at": time.time(), "terminal": terminal, "key": marker,
                       "turn_key": turn_key, "answer_digest": answer_digest,
                       **({"packet": pinned} if pinned else {}),
                       **({"workspace": workspace} if workspace else {}),
                       **({"observed_paths": list(observed_paths)} if observed_paths else {})})
    if runtime in {"codex", "claude-code"}:
        tracked = profile_key(profile) / "capture-sources" / f"{marker}.json"
        if not tracked.exists():
            atomic_json(tracked, {"runtime": runtime, "path": str(source), "id": ident, "root": root, "since": since})
    return True


def _runtime_auto(cfg, runtime):
    enabled = cfg.get("runtimes") or [cfg.get("runtime")]
    capture_mode = ((cfg.get("features") or {}).get("capture") or {}).get("mode")
    return runtime in enabled and capture_mode == "auto"


def adapter_authorized(profile, runtime, cwd):
    return (runtime in SNAPSHOT_RUNTIMES and _runtime_auto(config(profile), runtime)
            and project_rule(profile, cwd, runtime=runtime) is not None)


def _process(profile, item, api, *, quiet, now):
    cfg = config(profile)
    root, since, runtime = item["root"], item["since"], item["runtime"]
    turn_key = item.get("turn_key")
    generation_event = runtime in GENERATION_RUNTIMES and bool(turn_key)
    expected = _marker(cfg, runtime, item["id"], (root, since), turn_key)
    if (expected != item["key"] or project_rule(profile, root, runtime=runtime) != (root, since)
            or not (source := allowed_source(item["path"], runtime, cfg, profile, generation_event=generation_event))):
        return "disabled"
    if any(project_rule(profile, path, runtime=runtime) != (root, since) for path in item.get("observed_paths", [])):
        return "disabled"
    if runtime in MANAGED_HOOK_RUNTIMES | SNAPSHOT_RUNTIMES | {"doubao-work"} and not _runtime_auto(cfg, runtime):
        return "disabled"
    base = profile_key(profile)
    if (base / "repair-pending" / f"{item['key']}.json").is_file():
        return "repair_wait"
    if not item["terminal"]:
        try:
            modified = source.stat().st_mtime
        except FileNotFoundError:
            modified = item["recorded_at"]
        if now - max(modified, item["recorded_at"]) < quiet:
            return "waiting"
    elif now < item["recorded_at"] + 2:
        return "waiting"
    name = f"{item['key']}.json"
    pending_path, cursor_path = base / "capture-pending" / name, base / "capture-cursors" / name
    pinned = item.get("packet") if runtime == "doubao-work" else None
    if pinned and cursor_path.is_file():
        return "empty"
    pending = (durable := read_json(pending_path) if not pinned or "projection" in pinned else None) or pinned
    mode = cfg.get("tool_content", "text")
    cutoff = max(since, watch_start(cfg, runtime)) if runtime in {
        "deepseek-harness", "workbuddy", "doubao-work", "trae", "qoder", "kimi-code",
    } | JOURNAL_RUNTIMES else since
    if runtime == "kimi-code" and turn_key is None:
        cutoff = max(cutoff, kimi_session.desktop_start(profile, cfg, now))
    stamp = receipts.source_stamp(source)
    if stamp is None and runtime in JOURNAL_RUNTIMES and not pending:
        return "waiting" if now - item["recorded_at"] < MAX_WAIT_SECONDS else "expired"
    if pending and "payload" in pending:
        if pending.get("tool_content") != mode or pending.get("cutoff", since) != cutoff or any(
                project_rule(profile, path, runtime=runtime) != (root, since) for path in pending.get("paths", [])):
            return "disabled"
        payload = transcripts.check_size(pending["payload"])
        if not evolution_retry_allowed(cfg, runtime, payload, pending.get("paths", ())):
            return "consent_changed"
        if pending.get("payload_hash") != _payload_hash(payload):
            return "source_changed"
        if project_rule(profile, root, runtime=runtime) != (root, since):
            return "disabled"
        if pinned and "projection" in pinned and not durable:
            from .doubao_work import prepare_larkshell_upload

            if outcome := prepare_larkshell_upload(source, pending_path, item, now, quiet, api is not None):
                return outcome
        if api is None:
            return "queued"
        receipts.send_capture_packet(profile, cfg, item, api, payload, pending_path, pending["last"], now,
                                     pending.get("pre_scope", 0))
        # Re-read the source on the next poll to see whether it advanced. If
        # the runtime rotated/deleted it, the pinned upload still has a receipt.
        advanced = (pending.get("more") or stamp != pending.get("stamp")
                    or (runtime in JOURNAL_RUNTIMES and pending.get("queued_at") != item["recorded_at"]))
        return "more" if not pinned and stamp and advanced else "sent"
    if runtime == "antigravity":
        from .antigravity import queued_turn

        parsed = queued_turn(profile, source, item)
    elif generation_event:
        from .hook_generations import parse

        if runtime == "zcode":
            from .desktop_journals import zcode_owns

            if zcode_owns(cfg, item["id"], transcripts.obj(read_json(source, {})).get("cwd")):
                return "empty"  # The journal can have appeared after UserPromptSubmit.
        parsed = parse(source, item["id"], turn_key, profile=profile, allow_unpaired=now - item["recorded_at"] >= 30)
    elif runtime in JOURNAL_RUNTIMES:
        from . import desktop_journals as journal

        if not journal.handles(profile, cfg, runtime):
            return "disabled"
        parse = journal.parse if runtime == "qwenwork" else journal.parse_zcode
        try:
            parsed = parse(source, item["id"], item.get("workspace"), cutoff,
                           authorize=lambda cwd: project_rule(profile, cwd, runtime=runtime) == (root, since))
        except journal.JournalBusy:
            return "waiting" if now - item["recorded_at"] < MAX_WAIT_SECONDS else "expired"
    else:
        parsed = transcripts.parse(source, runtime, item["id"], scope_root=root)
    if runtime == "kimi-code" and turn_key is not None:
        parsed = [turn for turn in parsed if turn.key == turn_key
                  and fingerprint(turn.response.strip()) == item.get("answer_digest")]
    paths = {}

    def owns(path):
        if path not in paths:
            paths[path] = project_rule(profile, path, runtime=runtime) == (root, since)
        return paths[path]

    from .agent_threads import filter_targets, mark_unavailable, ready_prefix

    turns = [t for t in transcripts.project_turns(parsed, root, since) if all(owns(p) for p in {t.cwd, *t.paths})]
    for turn in turns:
        child_paths = filter_targets(turn, owns)
        turn.paths.update(child_paths)
    cursor = read_json(cursor_path, {})
    if cursor:
        try:
            turns = turns[next(i for i, t in enumerate(turns) if t.key == cursor["turn"]) + 1:]
        except StopIteration:
            if runtime == "doubao-work" and type(bound := cursor.get("turn_started_at")) in (int, float):
                # This journal is a rolling view. Only newer, exactly dated assignments are eligible.
                turns = [t for t in turns if t.start > bound]
            else:
                # Never replay a replaced/forked source without stable assignment times.
                return "source_changed"
    turns = [turn for turn in turns if turn.start >= cutoff]
    if not turns:
        if not cursor and now - item["recorded_at"] < 90:
            return "waiting"
        if not cursor and turn_key is not None and not parsed:
            return "turn_unavailable"
        return "empty"
    last = turns[-1].key
    newest = last
    if not pending:
        turns = ready_prefix(turns, now)
        if not turns:
            return "waiting"
        last = turns[-1].key
        mark_unavailable(turns)
    if not pending:
        from .reporting import attempted_turns

        native = fingerprint(runtime, item["id"])
        turns = receipts.unreceived_prefix(receipts.receipt_directory(profile, cfg, native), native, turns,
                                           hold=attempted_turns(profile, cfg, native))
        if not turns:
            return "waiting" if turns is None else "empty"
        last = turns[-1].key
    if pending:
        # A timeout may have accepted this exact batch. Don't fold in additional turns on retries.
        matching = [i for i, turn in enumerate(turns) if turn.key == pending["last"]]
        first = next((i for i, t in enumerate(turns) if t.key == pending["first"]), None)
        if not matching or first is None or first > matching[0] or (first and not pending.get("range_version")):
            return "source_changed"
        turns, last = turns[first:matching[0] + 1], pending["last"]
    paths.clear()
    if project_rule(profile, root, runtime=runtime) != (root, since) or not all(
            owns(p) for turn in turns for p in {turn.cwd, *turn.paths}):
        return "disabled"
    options = evidence_options(profile, runtime, mode, compat=bool(pending))
    # Split oversized packets only at completed turn boundaries.
    while True:
        try:
            payload = transcripts.envelope(runtime, item["id"], cfg["user_id"], turns,
                                           legacy=bool(pending and not pending.get("range_version")), **options)
            break
        except transcripts.PayloadTooLarge:
            if not pending and len(turns) == 1 and runtime != "hermes-agent":
                payload = transcripts.envelope(runtime, item["id"], cfg["user_id"], turns,
                                               fit_tool_text=True, **options)
                break
            if pending or len(turns) < 2:
                raise
            turns = turns[:len(turns) // 2]
            last = turns[-1].key
    if project_rule(profile, root, runtime=runtime) != (root, since):
        return "disabled"
    payload_hash = _payload_hash(payload)
    if pending and pending.get("payload_hash") != payload_hash:
        return "source_changed"
    pre_scope = sum(t.start < since for t in transcripts.project_turns(parsed, root, 0))
    if not pending:
        packet = {"first": turns[0].key, "last": last, "payload_hash": payload_hash, "range_version": 2}
        if runtime != "hermes-agent":
            packet.update(payload=payload, tool_content=mode, pre_scope=pre_scope, stamp=stamp,
                          more=last != newest, cutoff=cutoff, queued_at=item["recorded_at"],
                          paths=sorted({path for turn in turns for path in {turn.cwd, *turn.paths}}))
        if runtime != "trae" or not generation_event:
            atomic_json(pending_path, packet)
        elif api is not None and not receipts.pin_hook_packet(base, source, stamp, pending_path, packet):
            return "waiting"
    if api is None:
        return "queued"
    receipts.send_capture_packet(profile, cfg, item, api, payload, pending_path, last, now, pre_scope)
    return "more" if last != newest else "sent"


def _payload_hash(payload):
    return fingerprint(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def _superseded(path, item):
    if item["terminal"]:
        stop = read_json(path.with_name(path.name.replace(".end.", ".stop.")), {})
        return stop.get("recorded_at", 0) > item["recorded_at"]
    end = read_json(path.with_name(path.name.replace(".stop.", ".end.")), {})
    return end.get("recorded_at", 0) >= item["recorded_at"]


def evidence_options(profile, runtime, tool_content, *, compat=False):
    if compat or runtime == "hermes-agent":
        return {"known": bundles.skill_observer(profile), "tool_content": tool_content,
                "injected": bundles.injected_skills(profile, runtime=runtime), "legacy_refs": True}
    from . import skill_evidence
    cfg = config(profile)
    batch = skill_evidence.EvidenceBatch(profile)
    return {"known": skill_evidence.observer(profile, runtime, batch=batch), "tool_content": tool_content,
            "eligible": lambda turn: evolution_eligible(cfg, turn),
            "catalog": skill_evidence.catalog(profile, runtime, batch=batch)}


def drain(profile, api, *, quiet=QUIET_SECONDS, now=None):
    from .reporting import retry_reports

    now = time.time() if now is None else now
    base = profile_key(profile)
    with exclusive(base / "capture.lock"):
        counts = retry_reports(profile, api, now=now)
        try:
            from . import trae_harness

            for state, count in trae_harness.scan(profile, now).items():
                counts[state] = count
        except (OSError, ValueError):
            pass
        if _runtime_auto(cfg := config(profile), "trae"):
            from . import trae_cli

            found = trae_cli.discover(profile, cfg, now,
                                      authorize=lambda cwd: project_rule(profile, cwd, runtime="trae"),
                                      queue=lambda path, ident, rule: _queue_trae_rollout(profile, cfg, path,
                                                                                        ident, rule),
                                      start=watch_start(cfg, "trae"), max_age=MAX_WAIT_SECONDS)
            counts.update(found)
        from . import desktop_journals, qoder_capture

        counts.update(desktop_journals.scan(profile, cfg, now))
        counts.update(qoder_capture.scan(profile, cfg, now))
        counts.update(kimi_session.discover_desktop(profile, cfg, now))
        for state, count in discover_harness(profile, now).items():
            counts[state] = count
        for state, count in discover_workbuddy(profile, now).items():
            counts[state] = count
        try:
            from . import doubao_work

            for state, count in doubao_work.discover(profile, now).items():
                counts[state] = count
        except (OSError, ValueError):
            pass
        files = sorted((base / "capture-inbox").glob("*.json"))
        for path in files:
            item = None
            try:
                with exclusive(base / "inbox.lock"):
                    original = path.stat()
                    item = read_json(path)
                if not item:
                    continue
                if _superseded(path, item):
                    state = "superseded"
                else:
                    if api is None and item["runtime"] == "hermes-agent":
                        continue
                    state = _process(profile, item, api, quiet=quiet, now=now)
            except FileNotFoundError:
                continue
            except ApiError as exc:
                counts[exc.code] = counts.get(exc.code, 0) + 1
                if exc.status in {400, 409, 413, 422}:
                    state = "rejected"
                else:
                    # Pin other completed packets without waiting through one timeout per Session.
                    api, state = None, "queued"
            except transcripts.PayloadTooLarge:
                state = "payload_too_large"
            except receipts.DeliveryUnconfirmed:
                state = "receipt_unconfirmed"
            except (ClientError, OSError, TypeError, KeyError):
                state = "unsupported"
            counts[state] = counts.get(state, 0) + 1
            if state in {"source_changed", "rejected", "expired", "unsupported", "payload_too_large",
                         "turn_unavailable", "consent_changed"} and isinstance(item, dict):
                atomic_json(base / "capture-issues" / path.name, {
                    "runtime": item.get("runtime"), "session_id": item.get("id"),
                    "state": state, "observed_at": now,
                })
            if state not in {"waiting", "more", "repair_wait", "queued", "receipt_unconfirmed", "consent_changed"}:
                try:
                    with exclusive(base / "inbox.lock"):
                        if path.stat().st_ino == original.st_ino:
                            path.unlink()
                            if item.get("runtime") != "hermes-agent" and state in {"disabled", "rejected"}:
                                (base / "capture-pending" / f"{item['key']}.json").unlink(missing_ok=True)
                            if item.get("runtime") in GENERATION_RUNTIMES and item.get("turn_key"):
                                spool = base / f"{item['runtime']}-generations"
                                (spool / f"{item['key']}.json").unlink(missing_ok=True)
                            if item.get("runtime") == "antigravity":
                                (base / "antigravity-turns" / f"{item['key']}.json").unlink(missing_ok=True)
                except (FileNotFoundError, ClientError):
                    pass
        with exclusive(base / "inbox.lock", wait=True):
            referenced = set()
            for path in (base / "capture-inbox").glob("*.json"):
                try:
                    referenced.add(str(read_json(path, {}).get("path")))
                except (ClientError, AttributeError):
                    continue
            for path in (base / "capture-snapshots").glob("*.jsonl"):
                if str(path) not in referenced:
                    path.unlink(missing_ok=True)
    return counts


def _queue_trae_rollout(profile, cfg, path, ident, rule):
    source = allowed_source(str(path.resolve()), "trae", cfg, profile)
    if source:
        with exclusive(profile_key(profile) / "inbox.lock", wait=True):
            return _queue(profile, cfg, "trae", source, ident, rule, terminal=False)
    return False


def hook_stdin(profile, runtime):
    try:
        raw = sys.stdin.buffer.read(1024 * 1024 + 1)
        if len(raw) <= 1024 * 1024:
            enqueue(profile, runtime, json.loads(raw))
    except (ValueError, OSError):
        # Hooks must never block development or disclose a transcript on failure.
        return


def snapshot_stdin(profile, runtime):
    raw = sys.stdin.buffer.read(transcripts.MAX_PAYLOAD + 1)
    if len(raw) <= transcripts.MAX_PAYLOAD and isinstance(doc := json.loads(raw), dict):
        return snapshot(profile, runtime, doc)
    return False


def hermes_export(profile, executable, ident, cwd):
    runtime = "hermes-agent"
    if not SESSION_ID.fullmatch(ident) or not adapter_authorized(profile, runtime, cwd):
        return False
    if not Path(executable).is_absolute() or not Path(executable).is_file():
        return False
    with tempfile.TemporaryDirectory(prefix="te-hermes-") as folder:
        export = Path(folder) / "session.jsonl"
        proc = subprocess.run([executable, "sessions", "export", str(export), "--format", "jsonl",
                               "--session-id", ident], cwd=cwd, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=25)
        if proc.returncode or not export.is_file() or export.stat().st_size > transcripts.MAX_SOURCE:
            return False
        records = transcripts.source_records(export)
    if len(records) != 1:
        return False
    from .native_sessions import hermes_projection

    return snapshot(profile, runtime, {"id": ident, "cwd": cwd, "rows": [
        {"type": "te_hermes_session", "id": ident, "cwd": cwd}, hermes_projection(records[0])]})


def opencode_export(profile, executable, ident, cwd, observed):
    from .native_sessions import opencode_export as project
    from .opencode_children import append_children, read_export

    runtime = "opencode"
    since = transcripts.timestamp(float(observed))
    if not since or not SESSION_ID.fullmatch(ident) or not adapter_authorized(profile, runtime, cwd):
        return False
    if not Path(executable).is_absolute() or not Path(executable).is_file():
        return False
    # The hook precedes the final database commit, so wait briefly and retry a stale projection.
    time.sleep(0.6)
    for _ in range(3):
        if not adapter_authorized(profile, runtime, cwd):
            return False
        doc = read_export(executable, ident, cwd)
        if not doc:
            return False
        rows = project(doc, ident, cwd, since)
        if rows:
            rows = append_children(rows, doc, ident, cwd, executable,
                                   lambda: adapter_authorized(profile, runtime, cwd))
            return snapshot(profile, runtime, {"id": ident, "cwd": cwd, "rows": rows})
        time.sleep(0.6)
    return False


def hook_config(runtime, *, profile, scope=None):
    if runtime not in FILE_HOOK_RUNTIMES | SNAPSHOT_RUNTIMES:
        raise ClientError(
            "No automatic hook installer for this runtime; use manual Session reporting "
            "or the documented export adapter")
    from . import native_hooks

    source = Path(scope).expanduser() if scope else native_hooks.default_path(runtime)
    if os.name == "nt":
        raise ClientError("Automatic hook installation requires macOS/Linux; use the documented adapter command")
    command = shlex.join(["env", f"TEAMEVOLVER_CLIENT_HOME={home()}",
                          *client_argv(profile, "capture", "hook", "--runtime", runtime)])
    return source, command


def client_argv(profile, *args):
    """Resolve the running client for launch by a hook or a detached process."""
    from .update_state import seed

    entry = Path(sys.argv[0]).resolve()
    if entry.suffix == ".pyz":
        argv = [sys.executable, str(seed() if seed().is_file() else entry)]
    elif entry.name == "__main__.py":
        argv = [sys.executable, "-m", "teamevolver.client"]
    else:
        argv = [str(entry)]
    return [*argv, "--profile", profile, *args]


def install_hooks(runtime, profile, *, scope=None, remove=False):
    path, command = hook_config(runtime, profile=profile, scope=scope)
    # Different profiles can update the same runtime settings file.
    with exclusive(home() / "hook-install.lock", wait=True):
        if runtime == "trae" and not scope:
            from .desktop_hooks import install, trae_cli_path

            result = _install_hooks(runtime, profile, path, command, remove=remove)
            cli_path = trae_cli_path()
            install(cli_path, command, remove=remove, cli=True)
            return {**result, "cli_path": str(cli_path),
                    "next_step": "Review the TE hooks with /hooks in TRAE CLI before use"}
        return _install_hooks(runtime, profile, path, command, remove=remove)


def _install_hooks(runtime, profile, path, command, *, remove):
    if runtime == "trae":
        from . import desktop_hooks

        desktop_hooks.install(path, command, remove=remove,
                              cli=path.resolve() == desktop_hooks.trae_cli_path().resolve())
        return {"runtime": runtime, "path": str(path), "action": "removed" if remove else "installed"}
    if runtime == "antigravity":
        from . import antigravity

        antigravity.install(path, profile, command, remove=remove)
        return {"runtime": runtime, "path": str(path), "action": "removed" if remove else "installed"}
    if runtime in SNAPSHOT_RUNTIMES | {"cursor", "kimi-code", "zcode"}:
        from . import native_hooks

        return native_hooks.install(runtime, profile, path, command, client_argv, remove=remove)
    doc = read_json(path, {})
    if not isinstance(doc, dict) or not isinstance(doc.get("hooks", {}), dict):
        raise ClientError("Existing Agent hook configuration is not a JSON object")
    hooks = doc.setdefault("hooks", {})
    events = ("Stop", "SessionEnd") if runtime in {"claude-code", "qoder"} or remove else ("Stop",)
    for event in events:
        groups = hooks.get(event, [])
        if not isinstance(groups, list):
            raise ClientError(f"Existing {event} hooks are not a list")
        if runtime == "codex" and event == "Stop":
            from .codex_hooks import deduplicate_stop

            groups = deduplicate_stop(groups, command, remove=remove)
            if groups:
                hooks[event] = groups
            else:
                hooks.pop(event, None)
            continue
        if remove:
            for g in groups[:]:
                if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                    prior = g["hooks"]
                    g["hooks"] = [h for h in prior if not isinstance(h, dict) or h.get("command") != command]
                    if prior != g["hooks"] and not g["hooks"]:
                        groups.remove(g)
            if not groups:
                hooks.pop(event, None)
        elif not any(isinstance(g, dict) and isinstance(g.get("hooks"), list)
                     and any(isinstance(h, dict) and h.get("command") == command for h in g["hooks"])
                     for g in groups):
            hooks[event] = [*groups, {"hooks": [{"type": "command", "command": command}]}]
    if path.exists() or not remove:
        atomic_json(path.resolve(), doc)
    result = {"runtime": runtime, "path": str(path), "action": "removed" if remove else "installed"}
    if runtime == "codex" and not remove:
        result["next_step"] = "Open Codex interactively, review and trust the TE Stop hook in /hooks."
    return result


HARNESS_ARTIFACT = re.compile(r"session(?:\.v(\d+))?\.jsonl(\.zstd)?")


def discover_harness(profile, now):
    """Watch DeepSeek Harness JSONL and its native Zstandard representation."""
    from itertools import islice

    from . import deepseek_storage

    cfg = config(profile)
    watch_root = (cfg.get("transcript_roots") or {}).get("deepseek-harness")
    rules = capture_policy(profile, runtime="deepseek-harness")
    cutoffs = list(rules.values())
    global_since = capture_global_policy(profile).get("deepseek-harness")
    if global_since is not None:
        cutoffs.append(global_since)
    if not cutoffs:
        return {}
    if not watch_root:
        watch_root = runtime_root("deepseek-harness")
        if watch_root is None or not watch_root.is_dir():
            return {}
    watch_root = Path(watch_root).resolve()
    state_path = profile_key(profile) / "harness-watch.json"
    prior = read_json(state_path, {})
    touched, visited, skipped = {}, 0, 0
    zstd_missing = False
    since = max(min(cutoffs), watch_start(cfg, "deepseek-harness"), now - MAX_WAIT_SECONDS)
    try:
        workspaces = list(islice(watch_root.iterdir(), 1000))
    except OSError:
        return {"harness_root_unavailable": 1}
    for workspace in workspaces:
        if not workspace.is_dir() or workspace.is_symlink():
            continue
        try:
            folders = list(islice(workspace.iterdir(), 2001))
        except OSError:
            continue
        for folder in folders:
            if not folder.is_dir() or folder.is_symlink() or not SESSION_ID.fullmatch(folder.name):
                continue
            visited += 1
            if visited > 2000:
                break
            try:
                versions = [p for p in islice(folder.iterdir(), 128) if HARNESS_ARTIFACT.fullmatch(p.name)
                            and not p.is_symlink() and p.is_file()]
                if not versions:
                    continue
                def rank(path):
                    version, compressed = HARNESS_ARTIFACT.fullmatch(path.name).groups()
                    return int(version or 0), path.stat().st_mtime_ns, not compressed

                newest = max(versions, key=rank)
                observed = newest.stat()
                if observed.st_mtime < since or not observed.st_size:
                    continue
                key = str(newest)
                signature = [observed.st_mtime_ns, observed.st_size]
                if prior.get(key) == signature:
                    touched[key] = signature
                    continue
                if newest.suffix == ".zstd":
                    if not deepseek_storage._executable():
                        zstd_missing = True
                        continue
                    raw = deepseek_storage.read(newest, 64 * 1024, first_line=True)
                else:
                    with newest.open("rb") as stream:
                        raw = stream.readline(64 * 1024)
                if not raw.endswith(b"\n"):
                    continue
                header = transcripts.harness_header(json.loads(raw))
                if not isinstance(header, dict) or header.get("id") != folder.name:
                    continue
                rule = project_rule(profile, header.get("cwd"), runtime="deepseek-harness")
                if not rule or header.get("origin") == "subagent" or bool(header.get("delegationDepth")):
                    continue
                if enqueue(profile, "deepseek-harness", {"session_id": folder.name, "hook_event_name": "Stop",
                                                         "cwd": header["cwd"], "transcript_path": key}):
                    touched[key] = signature
            except (OSError, ValueError, AttributeError, TypeError):
                skipped += 1
        if visited > 2000:
            break
    if touched != prior:
        atomic_json(state_path, touched)
    return {k: v for k, v in {"harness_scan_limited": int(visited > 2000), "harness_headers_skipped": skipped,
                               "harness_zstd_missing": int(zstd_missing)}.items() if v}


def discover_workbuddy(profile, now):
    """Watch the default WorkBuddy/CodeBuddy JSONL roots (or an explicit transcript root)."""
    cfg = config(profile)
    configured = (cfg.get("transcript_roots") or {}).get("workbuddy")
    rules = capture_policy(profile, runtime="workbuddy")
    cutoffs = list(rules.values())
    global_since = capture_global_policy(profile).get("workbuddy")
    if global_since is not None:
        cutoffs.append(global_since)
    if not cutoffs:
        return {}
    candidates = [Path(configured).expanduser()] if configured else runtime_roots("workbuddy")
    roots = [Path(root).expanduser().resolve() for root in candidates if Path(root).expanduser().is_dir()]
    if not roots:
        return {}
    state_path = profile_key(profile) / "workbuddy-watch.json"
    prior = read_json(state_path, {})
    touched, scanned = {}, 0
    since = max(min(cutoffs), watch_start(cfg, "workbuddy"), now - MAX_WAIT_SECONDS)
    from itertools import islice

    for watch_root in roots:
        for slug in islice(watch_root.iterdir(), 1000):
            if not slug.is_dir() or slug.is_symlink():
                continue
            try:
                files = [p for p in islice(slug.iterdir(), 2001)
                         if p.is_file() and not p.is_symlink() and p.suffix == ".jsonl"]
            except OSError:
                continue
            for path in files:
                scanned += 1
                if scanned > 4000:
                    break
                ident = path.stem
                if not SESSION_ID.fullmatch(ident):
                    continue
                try:
                    observed = path.stat()
                except OSError:
                    continue
                if observed.st_mtime < since or not observed.st_size:
                    continue
                key = str(path)
                signature = [observed.st_mtime_ns, observed.st_size]
                if prior.get(key) == signature:
                    touched[key] = signature
                    continue
                cwd = transcripts.workbuddy_cwd(path)
                rule = project_rule(profile, cwd, runtime="workbuddy") if cwd else None
                if not rule or observed.st_mtime < rule[1]:
                    touched[key] = signature
                    continue
                if enqueue(profile, "workbuddy", {"session_id": ident, "hook_event_name": "Stop",
                                                  "cwd": cwd, "transcript_path": key}):
                    touched[key] = signature
    if touched != prior:
        atomic_json(state_path, touched)
    return {"workbuddy_scan_limited": 1} if scanned > 4000 else {}
