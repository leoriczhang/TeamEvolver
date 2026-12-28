"""Recheck idle native transcripts previously observed by this profile's trusted hooks."""
import json
from collections import Counter
from itertools import groupby
from pathlib import Path

from . import agent_threads, capture, receipts, transcripts
from .local import ClientError, atomic_json, config, evolution_retry_allowed, fingerprint, profile_key, read_json
from .local import automatic_project_rule as project_rule


def _adopt_old_sources(profile, cfg, base):
    """Old cursors have no path. Link only files that reproduce an exact existing cursor key."""
    unseen = {p.stem for p in (base / "capture-cursors").glob("*.json")} - {
        p.stem for p in (base / "capture-sources").glob("*.json")}
    for runtime in ("codex", "claude-code"):
        if not unseen or not capture._runtime_auto(cfg, runtime):
            continue
        root = Path((cfg.get("transcript_roots") or {}).get(runtime) or capture.runtime_root(runtime))
        for name in root.glob("**/rollout-*.jsonl" if runtime == "codex" else "*/*.jsonl"):
            if not unseen:
                break
            if not capture.allowed_source(str(name), runtime, cfg, profile):
                continue
            try:
                with name.open("rb") as stream:
                    for _ in range(32):
                        line = stream.readline(256 * 1024)
                        if not line.endswith(b"\n"):
                            break
                        row = json.loads(line)
                        meta = row.get("payload") if row.get("type") == "session_meta" else {}
                        if runtime == "claude-code":
                            meta = {"id": row.get("sessionId"), "cwd": row.get("cwd")}
                        if not meta or not meta.get("id") or not meta.get("cwd"):
                            continue
                        rule = project_rule(profile, meta["cwd"], runtime=runtime)
                        if rule and (marker := capture._marker(cfg, runtime, meta["id"], rule)) in unseen:
                            atomic_json(base / "capture-sources" / f"{marker}.json", {
                                "runtime": runtime, "path": str(name), "id": meta["id"],
                                "root": rule[0], "since": rule[1],
                            })
                            unseen.remove(marker)
                        break
            except (OSError, ValueError, AttributeError):
                continue


def sweep(profile, api, now, *, force=False):
    base, cfg = profile_key(profile), config(profile)
    state_path = base / "capture-reconciliation.json"
    prior = read_json(state_path, {})
    if not force and now - prior.get("checked_at", 0) < 300:
        return {}
    with capture.exclusive(base / "capture.lock"):
        if not prior.get("migrated"):
            _adopt_old_sources(profile, cfg, base)
        files = prior.get("files", {})
        summary = Counter()
        for record in (base / "capture-sources").glob("*.json"):
            marker, item = record.stem, read_json(record)
            runtime, ident, root, since = (item[k] for k in ("runtime", "id", "root", "since"))
            rule = (root, since)

            def authorized():
                return (config(profile) == cfg and capture._runtime_auto(cfg, runtime)
                        and project_rule(profile, root, runtime=runtime) == rule
                        and capture._marker(cfg, runtime, ident, rule) == marker)

            if not authorized():
                continue
            pending_path = base / "repair-pending" / f"{marker}.json"
            if not pending_path.exists() and any((base / "capture-inbox").glob(f"{marker}.*.json")):
                continue
            path = capture.allowed_source(item["path"], runtime, cfg, profile)
            if not path or not path.is_file():
                summary["source_unavailable"] += 1
                continue
            try:
                stat = path.stat()
                stamp = [stat.st_mtime_ns, stat.st_size]
                stamp = [*stamp, *_child_stamp(path, runtime, ident)]
                if now - stat.st_mtime < capture.QUIET_SECONDS or files.get(marker, {}).get("stamp") == stamp:
                    continue
                parsed = transcripts.project_turns(transcripts.parse(path, runtime, ident, scope_root=root), root, 0)
                scoped = [t for t in parsed if all(project_rule(profile, p, runtime=runtime) == rule
                                                   for p in {t.cwd, *t.paths})]
                for turn in scoped:
                    owned = agent_threads.filter_targets(
                        turn, lambda p: project_rule(profile, p, runtime=runtime) == rule)
                    turn.paths.update(owned)
                eligible = [t for t in scoped if t.start >= since]
                source = fingerprint(runtime, ident)
                user = cfg["user_id"]
                starts = ["te-client-" + fingerprint(user, source, t.key) for t in eligible]
                sigs = [receipts.signature(transcripts.adapt_turn(t, 1, "omit", lambda *args: None)) for t in eligible]
                keys = [fingerprint(source, t.key) for t in eligible]
                batches = list(receipts.remote_batches(api, user, starts, source))
                states = list(receipts.coverage_states(batches, source, sigs, keys, starts))
                cursor_path = base / "capture-cursors" / f"{marker}.json"
                cursor = read_json(cursor_path, {})
                if cursor and cursor.get("turn") not in {t.key for t in eligible}:
                    summary["source_changed"] += 1
                    continue
                # A previous unknown outcome is reconciled by the original queue; do not replace its bytes.
                if (base / "capture-pending" / f"{marker}.json").exists():
                    summary["pending_requires_review"] += 1
                    continue
                groups = [[t for t, _ in group] for state, group in groupby(zip(eligible, states),
                          key=lambda pair: pair[1]) if state == "missing"]
                known = _child_receipts(profile, cfg, source)
                groups.extend([turn] for turn, state, key in zip(eligible, states, keys)
                              if state in {"accepted", "archived"} and key in known and any(
                                  agent_threads.child_identity(source, child) not in known[key]
                                  for child in turn.children))
                previous = read_json(pending_path, {})
                if previous.get("payload"):
                    packet = previous["payload"]
                    mode = cfg.get("tool_content", "text")
                    if not authorized() or previous.get("tool_content") != mode or any(
                            project_rule(profile, p, runtime=runtime) != rule for p in previous.get("paths", [])):
                        pending_path.unlink(missing_ok=True)
                        summary["repair_revoked"] += 1
                        continue
                    found = next((batch for batch in batches if batch["external_id"] == previous["external_id"]), None)
                    if not found and not evolution_retry_allowed(cfg, runtime, packet, previous.get("paths", ())):
                        summary["repair_consent_changed"] += 1
                        continue
                    result = found or api.request("POST", "/ingest_session", body=packet)[2]
                    receipts.journal(profile, cfg, packet, receipt=result, pre_scope=len(scoped) - len(eligible))
                    pending_path.unlink()
                    summary["recovered_packets"] += 1
                    continue
                if previous:
                    pinned = [t for t in eligible if t.key in previous["keys"]]
                    covered = [s for t, s in zip(eligible, states) if t.key in previous["keys"]]
                    if [t.key for t in pinned] != previous["keys"] or "needs_review" in covered:
                        raise ClientError("Unknown repair outcome; verify the original range")
                    if all(s in {"archived", "accepted"} for s in covered):
                        pending_path.unlink()
                        previous = {}
                    elif all(s == "missing" for s in covered):
                        # Retry exactly the pinned batch; process newer turns in a separate range.
                        groups = [pinned] + [[t for t in group if t.key not in previous["keys"]] for group in groups]
                    else:
                        raise ClientError("Partial receipt for an uncertain repair; verify the original range")
                for turns in filter(None, groups):
                    augmenting = len(turns) == 1 and any(
                        key == fingerprint(source, turns[0].key) and state in {"accepted", "archived"}
                        for key, state in zip(keys, states))
                    if not previous:
                        turns = agent_threads.ready_prefix(turns, now)
                        if not turns:
                            continue
                        agent_threads.mark_unavailable(turns)
                    if not authorized() or path.stat().st_mtime_ns != stamp[0]:
                        raise ClientError("Source or authorization changed during reconciliation")
                    payload = transcripts.envelope(runtime, ident, user, turns, fit_tool_text=augmenting,
                                                   **capture.evidence_options(
                        profile, runtime, cfg.get("tool_content", "text"), compat=bool(previous)))
                    pin = {"keys": [t.key for t in turns], "external_id": payload["session_id"]}
                    if previous and pin != previous:
                        raise ClientError("Repair retry bytes have changed")
                    pin.update(payload=payload, tool_content=cfg.get("tool_content", "text"),
                               paths=sorted({p for turn in turns for p in {turn.cwd, *turn.paths}}))
                    atomic_json(pending_path, pin)
                    result = api.request("POST", "/ingest_session", body=payload)[2]
                    receipts.journal(profile, cfg, payload, receipt=result, pre_scope=len(scoped) - len(eligible))
                    pending_path.unlink()
                    previous = {}
                    summary["enriched_delegations" if augmenting else "recovered_turns"] += len(turns)
                # Future Stop hooks should start after the latest verified receipt, never leap a disputed turn.
                if eligible and "needs_review" not in states and authorized():
                    last = eligible[-1]
                    if cursor.get("turn") != last.key:
                        # Store the receipt that actually covers the last turn (including pre-upgrade batches).
                        for batch in receipts.remote_batches(api, user, starts, source):
                            if any(e["signature"] == sigs[-1] and e["key"] in (None, keys[-1])
                                   for e in batch["received"]):
                                atomic_json(cursor_path, {"turn": last.key, "external_id": batch["external_id"],
                                                          "ingestion_id": batch["ingestion_id"],
                                                          "accepted_at": now, "runtime": runtime})
                                break
                # Child files can appear after the parent journal stops changing,
                # including after a first partial packet has already been sent.
                needs_followup = (now - stat.st_mtime < capture.MAX_WAIT_SECONDS
                                  and agent_threads.has_child_gap(eligible))
                files[marker] = {"stamp": None if needs_followup else stamp, "source": source,
                                 "before_authorization": len(scoped) - len(eligible),
                                 "needs_review": states.count("needs_review")}
                summary["checked_sessions"] += 1
            except (ClientError, OSError, ValueError) as exc:
                summary[getattr(exc, "code", "reconciliation_failed")] += 1
        atomic_json(state_path, {"checked_at": now, "files": files, "migrated": True, "outcome": dict(summary)})
        return dict(summary)


def _child_receipts(profile, cfg, source):
    result = {}
    for file in receipts.receipt_directory(profile, cfg, source).glob("*.json"):
        receipt = read_json(file, {})
        if receipt.get("ingestion_id"):
            for key, children in receipt.get("children", {}).items():
                result.setdefault(key, set()).update(children)
    return result


def _child_stamp(path, runtime, ident):
    if runtime != "claude-code" or not capture.SESSION_ID.fullmatch(ident):
        return []
    folder = path.parent / ident / "subagents"
    if not folder.is_dir() or folder.is_symlink():
        return []
    return [fingerprint([(file.name, st.st_mtime_ns, st.st_size)
                         for file in sorted(folder.glob("agent-*.jsonl"))[:500]
                         if not file.is_symlink() and (st := file.stat())])]
