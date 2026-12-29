"""Skill-triggered Session reporting for Trae and other coding Agents."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import receipts, skill_evidence, transcripts
from .http import ApiError
from .local import (
    ClientError,
    atomic_json,
    automatic_connection,
    config,
    evolution_eligible,
    evolution_retry_allowed,
    fingerprint,
    profile_key,
    project_path,
    read_json,
)
from .local import automatic_project_rule as project_rule

SESSION_ID = re.compile(r"[A-Za-z0-9._:-]{1,160}")
MAX_REPORT = 8 * 1024 * 1024


def configured_runtimes(cfg):
    runtimes = cfg.get("runtimes") if isinstance(cfg.get("runtimes"), list) else []
    chosen = [runtime for runtime in runtimes if isinstance(runtime, str) and runtime]
    if chosen:
        return chosen
    return [cfg["runtime"]] if isinstance(cfg.get("runtime"), str) and cfg.get("runtime") else []


def _read_report(source):
    if str(source) == "-":
        raw = sys.stdin.read(MAX_REPORT + 1)
    else:
        path = Path(source).expanduser()
        try:
            if not path.is_file():
                raise ClientError("Report file must be a regular JSON file")
            with path.open(encoding="utf-8") as stream:
                raw = stream.read(MAX_REPORT + 1)
        except OSError as exc:
            raise ClientError("Cannot read the Session report file") from exc
    if len(raw) > MAX_REPORT:
        raise ClientError("Session report exceeds the client limit")
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ClientError("Session report must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ClientError("Session report must be a JSON object")
    return value


def _turns(raw, since, now):
    rows = raw.get("turns")
    if not isinstance(rows, list) or not rows:
        raise ClientError("Session report needs a non-empty turns list")
    normalized = []
    turn_ids = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ClientError(f"Report turn {index} must be an object")
        prompt, answer = row.get("prompt_text"), row.get("response_text")
        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(answer, str) or not answer.strip():
            raise ClientError(f"Report turn {index} needs actual prompt_text and response_text")
        started = transcripts.timestamp(row.get("timestamp")) if row.get("timestamp") else 0
        if row.get("timestamp") and not started:
            raise ClientError(f"Report turn {index} has an invalid timestamp")
        started = started or now
        if started < since:
            continue
        item = {key: row[key] for key in (
            "prompt_text", "response_text", "models", "tool_calls", "tool_results", "evolution_eligible",
        ) if key in row}
        if any(not isinstance(item.get(k, []), list) for k in ("tool_calls", "tool_results")):
            raise ClientError(f"Report turn {index} has an invalid tool list")
        if (key := row.get("turn_id")) is not None:
            if not isinstance(key, str) or not SESSION_ID.fullmatch(key) or key in turn_ids:
                raise ClientError(f"Report turn {index} needs a unique original turn_id")
            turn_ids.add(key)
            item.update(turn_id=key, _native_turn_id=key)
        normalized.append({**item, "timestamp": transcripts.iso(started), "_started": started})
    if not normalized:
        raise ClientError("No completed user/assistant turns after reporting was authorized")
    return normalized


def build_report(raw, *, runtime, project, user, since, tool_content, now=None, profile=None, known=None):
    now = time.time() if now is None else now
    rows = _turns(raw, since, now)
    first = rows[0]
    ident = raw.get("session_id")
    if runtime == "trae":
        native = os.environ.get("TRAE_CHAT_SESSION_ID")
        if native and ident is not None and ident != native:
            raise ClientError("Report session_id does not match the current TRAE_CHAT_SESSION_ID")
        ident = native or ident
        if not ident:
            raise ClientError("TRAE report requires TRAE_CHAT_SESSION_ID or the original chat session_id")
    if ident is None:
        ident = "te-skill-" + fingerprint(
            runtime, str(project), first["prompt_text"], first["response_text"], first["_started"])[:32]
    elif not isinstance(ident, str) or not SESSION_ID.fullmatch(ident):
        raise ClientError("Report session_id must use letters, digits, dot, underscore, colon or dash")
    for row in rows:
        row.pop("_started", None)
    if runtime == "trae" and profile:
        from . import trae_harness

        try:
            trae_harness.scan(profile, now, session_id=ident)
        except (OSError, ValueError):
            pass
        # Merge before applying the outgoing text policy so omitted tool bodies
        # don't suppress otherwise verifiable Skill use.
        trae_harness.merge_report_turns(profile, ident, rows, since=since, project=Path(project).resolve())
    if runtime == "doubao-work" and profile:
        from . import doubao_work

        doubao_work.merge_report_turns(profile, ident, rows, project=str(project), tool_content="text")
    doc = {
        "schema_version": "teamevolver.agent-session.v2",
        "protocol_version": "2.0",
        "session_id": ident,
        "business_time": first["timestamp"],
        "runtime": {"type": runtime},
        "turns": rows,
    }
    catalog = None
    if profile:
        batch = skill_evidence.EvidenceBatch(profile)
        known = known or skill_evidence.observer(profile, runtime, batch=batch)
        catalog = skill_evidence.catalog(profile, runtime, batch=batch)
    settings = config(profile) if profile and runtime != "hermes-agent" else {}
    return transcripts.import_envelope(
        doc, user, tool_content, known=known, project=str(project), catalog=catalog, native_turn_ids=True,
        capture_source="skill-report", eligible=lambda turn: evolution_eligible(settings, turn))


def report_session(api, profile, cfg, *, runtime, project, source, now=None):
    """Validate and submit one Skill-selected conversation segment, without prompting."""
    runtimes = configured_runtimes(cfg)
    if runtime not in runtimes:
        raise ClientError(f"Runtime {runtime!r} is not configured in this TE profile")
    mode = ((cfg.get("features") or {}).get("capture") or {}).get("mode")
    if mode != "auto":
        raise ClientError("Skill reporting requires automatic Session reporting; run configure and choose auto")
    if runtime in {"antigravity", "qoder", "zcode"}:
        raise ClientError(f"{runtime} Sessions use native automatic capture; do not send a duplicate Skill report")
    if runtime in {"workbuddy", "doubao-work"}:
        from . import capture as capture_module

        if any(root.is_dir() for root in capture_module.source_roots(runtime, cfg)):
            raise ClientError(f"{runtime} Sessions are captured automatically from local transcripts; "
                              "use capture recent to check their receipts")
    project = project_path(Path(project).expanduser())
    routing = automatic_connection(str(project), runtime=runtime, include=profile)
    if routing["conflicts"]:
        raise ClientError(f"多个 TE 连接的自动上报范围重叠：{', '.join(routing['conflicts'])}，未上报")
    if routing["profile"] and routing["profile"] != profile:
        raise ClientError(f"当前项目的自动上报连接是 {routing['profile']}，未向 {profile} 上报")
    rule = routing["rule"]
    if rule is None:
        raise ClientError("This project is not authorized for automatic reporting")
    _, since = rule
    raw = _read_report(source)
    deferred = {}
    observed_at = time.time() if now is None else now
    if runtime in {"trae", "qwenwork"}:
        from .desktop_hooks import match_report_rows

        native = os.environ.get("TRAE_CHAT_SESSION_ID") if runtime == "trae" else None
        if native and raw.get("session_id") not in (None, native):
            raise ClientError("Report session_id does not match the current TRAE_CHAT_SESSION_ID")
        ident = native or raw.get("session_id")
        rows = raw.get("turns")
        if runtime == "qwenwork":
            from .capture import watch_start
            from .desktop_journals import qwenwork_covered_rows

            if covered := qwenwork_covered_rows(profile, cfg, ident, project, rule, rows, now or time.time(),
                                               start=watch_start(cfg, runtime)):
                if len(covered) == len(rows):
                    return {"reported": False, "delegated": True, "runtime": runtime, "capture": "native-journal"}
                rows = [row for i, row in enumerate(rows) if i not in covered]
                raw = {**raw, "turns": rows}
        if runtime == "trae":
            from . import capture
            from .trae_cli import covered_rows as rollout_covers

            cutoff = max(since, capture.watch_start(cfg, runtime), observed_at - capture.MAX_WAIT_SECONDS)
            if covered := rollout_covers(cfg, ident, project, rows, cutoff):
                if len(covered) == len(rows):
                    return {"reported": False, "delegated": True, "runtime": runtime, "capture": "native-rollout"}
                rows = [row for i, row in enumerate(rows) if i not in covered]
                raw = {**raw, "turns": rows}
        native_matches = match_report_rows(profile, cfg, runtime, ident, project, rule, rows, observed_at)
        covered = {i for i, (_, _, state) in native_matches.items() if state == "accepted"}
        if covered:
            if len(covered) == len(rows):
                return {"reported": False, "delegated": True, "runtime": runtime, "capture": "native-hooks"}
        if native_matches:
            deferred = {fingerprint(fingerprint(runtime, ident), generation): key
                        for generation, key, state in native_matches.values() if state in {"queued", "incomplete"}}
            raw = {**raw, "turns": [{**row, "turn_id": native_matches[i][0]} if i in native_matches else row
                                   for i, row in enumerate(rows) if i not in covered]}
    if runtime == "deepseek-harness":
        _turns(raw, since, observed_at)  # Reject malformed mixed reports before enqueuing native work.
        covered = _native_deepseek_rows(profile, cfg, raw, project, rule, observed_at)
        if covered:
            rows = raw["turns"]
            if len(covered) == len(rows):
                return {"reported": False, "queued": True, "runtime": runtime, "capture": "native"}
            raw = {**raw, "turns": [row for i, row in enumerate(rows) if i not in covered]}
    payload = build_report(
        raw, runtime=runtime, project=project, user=cfg["user_id"], since=since,
        tool_content=cfg.get("tool_content", "text"), now=now,
        profile=profile)
    from .capture import exclusive

    base = profile_key(profile)
    binding = [cfg["url"], cfg["tenant"], cfg["user_id"]]
    pending = base / "report-outbox" / (fingerprint(binding, payload["session_id"]) + ".json")
    with (exclusive(base / "capture.lock", wait=True), exclusive(base / "report-outbox.lock", wait=True)):
        if config(profile) != cfg or project_rule(profile, str(project), runtime=runtime) != rule:
            raise ClientError("TE 自动上报目标已变更，未上报")
        recorded = _previous_report(profile, cfg, payload)
        if recorded is not None:
            return recorded
        keys = {t.get("client_turn_id") for t in payload["turns"]}
        item = {"binding": binding, "project": str(project), "rule": list(rule),
                "tool_content": cfg.get("tool_content", "text"), "payload": payload}
        if wait := {key: marker for key, marker in deferred.items() if key in keys}:
            from .desktop_hooks import DELIVERY_GRACE

            atomic_json(pending, {**item, "native_wait": wait, "not_before": observed_at + DELIVERY_GRACE})
            return {"reported": False, "queued": True, "delegated": True, "runtime": runtime,
                    "session_id": payload["session_id"], "capture": "native-hooks-pending"}
        atomic_json(pending, item)
        try:
            result = _send_report(api, profile, cfg, payload)
        except ApiError as exc:
            if exc.status in {400, 409, 413, 422}:
                pending.unlink()
                raise
            return {"reported": False, "queued": True, "runtime": runtime, "session_id": payload["session_id"],
                    "error": exc.code}
        except (ClientError, OSError):
            return {"reported": False, "queued": True, "runtime": runtime, "session_id": payload["session_id"],
                    "error": "RECEIPT_UNCONFIRMED"}
        pending.unlink()
    return {
        "reported": True,
        "runtime": runtime,
        "project": str(project),
        "session_id": payload["session_id"],
        "turns": len(payload["turns"]),
        "receipt": result,
    }


def _previous_report(profile, cfg, payload):
    """A repeated delivery of the same observed turns is not a new Session batch."""
    body = payload["turns"]
    source = payload["runtime_context"]["client_source_id"]
    target = receipts.receipt_directory(profile, cfg, source)
    keys = [turn.get("client_turn_id") for turn in body]
    sigs = [receipts.signature(turn) for turn in body]
    seen_keys, legacy = set(), set()
    for path in target.glob("*.json"):
        record = read_json(path, {})
        if record.get("ingestion_id"):
            previous = [key for key in record.get("keys") or [] if key]
            if previous:
                seen_keys.update(previous)
            else:
                legacy.update(record.get("turns") or [])
            if (previous == keys or (not previous and record.get("turns") == sigs)):
                return {"reported": True, "already_received": True, "session_id": record["external_id"],
                        "runtime": payload["runtime"]["type"], "turns": len(body),
                        "receipt": {"ingestion_id": record["ingestion_id"]}}
    if set(keys) & seen_keys or set(sigs) & legacy:
        raise ClientError("Report overlaps accepted turns; send only the new observed turns")
    for path in (profile_key(profile) / "report-outbox").glob("*.json"):
        pending = read_json(path, {})
        if pending.get("binding") != [cfg[k] for k in ("url", "tenant", "user_id")]:
            continue
        previous = transcripts.obj(pending.get("payload"))
        if transcripts.obj(previous.get("runtime_context")).get("client_source_id") != source:
            continue
        previous_keys = [turn.get("client_turn_id") for turn in previous.get("turns") or []]
        if previous_keys == keys:
            runtime = payload["runtime"]["type"]
            result = {"reported": False, "queued": True, "session_id": previous["session_id"], "runtime": runtime}
            if not evolution_retry_allowed(cfg, runtime, previous, [pending.get("project")]):
                result["error"] = "EVOLUTION_SCOPE_CHANGED"
            return result
        if set(previous_keys) & set(keys):
            raise ClientError("Report overlaps queued turns; send only the new observed turns")
    return None


def _native_deepseek_rows(profile, cfg, raw, project, rule, now):
    """Delegate only rows provably present in the latest native journal."""
    from itertools import islice

    from . import capture

    ident = raw.get("session_id")
    if not isinstance(ident, str) or not capture.SESSION_ID.fullmatch(ident):
        raise ClientError("DeepSeek Harness requires its original Session ID for Skill reporting")
    runtime = "deepseek-harness"
    rows = raw["turns"]
    root, = capture.source_roots(runtime, cfg)
    root = root.resolve()
    cutoff = max(rule[1], capture.watch_start(cfg, runtime), now - capture.MAX_WAIT_SECONDS)
    candidates = []
    try:
        for source in islice(root.glob(f"*/{ident}/session*.jsonl*"), 128):
            if (match := capture.HARNESS_ARTIFACT.fullmatch(source.name)) is None or source.is_symlink():
                continue
            if source.resolve() != source or not capture.allowed_source(str(source), runtime, cfg, profile):
                continue
            if (st := source.stat()).st_mtime >= cutoff and st.st_size and source.is_file():
                version, compressed = match.groups()
                candidates.append(((int(version or 0), st.st_mtime_ns, not compressed), source))
        # A session identity must resolve to one workspace folder, not two copies.
        if len({path.parent for _, path in candidates}) != 1:
            return set()
        _, source = max(candidates)
        events = transcripts.source_records(source, runtime=runtime)
    except (OSError, ValueError, TypeError):
        return set()
    header = transcripts.harness_header(events[0]) if events else {}
    cwd = header.get("cwd")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute() or Path(cwd).resolve() != project:
        return set()
    turns = [t for t in transcripts.project_turns(transcripts.deepseek(events, ident), rule[0], cutoff)
             if all(project_rule(profile, p, runtime=runtime) == rule for p in {t.cwd, *t.paths})]
    covered = set()
    for i, raw_row in enumerate(rows):
        row = transcripts.obj(raw_row)
        prompt, response = row.get("prompt_text"), row.get("response_text")
        if not isinstance(prompt, str) or not isinstance(response, str):
            continue
        started = transcripts.timestamp(row.get("timestamp"))
        if started and started < rule[1]:
            continue
        prompt, response = " ".join(prompt.split()), " ".join(response.split())
        matches = [turn for turn in turns if row.get("turn_id") in (None, turn.key)
                   and (not started or abs(started - turn.start) <= 5)
                   and " ".join("\n".join(turn.prompts).split()) == prompt
                   and " ".join(turn.response.split()) == response]
        if len(matches) == 1:
            covered.add(i)
            turns.remove(matches[0])
    if covered and capture.enqueue(profile, runtime, {"session_id": ident, "cwd": cwd,
                                   "hook_event_name": "Stop", "transcript_path": str(source)}):
        return covered
    return set()


def _send_report(api, profile, cfg, payload):
    result = api.request("POST", "/ingest_session", body=payload)[2]
    if not isinstance(result, dict) or not result.get("ingestion_id"):
        raise ClientError("TE did not return a Session receipt")
    receipts.journal(profile, cfg, payload, receipt=result)
    return result


def attempted_turns(profile, cfg, source):
    """Native capture must not resend a turn with an uncertain Skill delivery."""
    binding = [cfg[k] for k in ("url", "tenant", "user_id")]
    keys = set()
    for path in (profile_key(profile) / "report-outbox").glob("*.json"):
        item = transcripts.obj(read_json(path, {}))
        payload = transcripts.obj(item.get("payload"))
        if (item.get("binding") == binding and not item.get("native_wait")
                and payload.get("runtime_context", {}).get("client_source_id") == source):
            keys.update(turn.get("client_turn_id") for turn in payload.get("turns", []))
    return keys


def _settle_unattempted_report(profile, cfg, item, now):
    from .desktop_hooks import defer_for_native

    payload = item["payload"]
    source = payload["runtime_context"]["client_source_id"]
    known, _ = receipts.received_turns(receipts.receipt_directory(profile, cfg, source))
    retained = [turn for turn in payload["turns"] if turn.get("client_turn_id") not in known]
    if not retained:
        return "report_delegated", None
    waits = [item["native_wait"][t["client_turn_id"]] for t in retained if t["client_turn_id"] in item["native_wait"]]
    if waits and defer_for_native(profile, waits, now, item["not_before"]):
        return "report_waiting", None
    if len(retained) != len(payload["turns"]):
        # This packet has never been attempted. Rebase the content digest and
        # starting turn so a pre-existing receipt cannot acknowledge other rows.
        turns = [{**turn, "turn_num": i} for i, turn in enumerate(retained, 1)]
        first = turns[0]
        user = payload["runtime_context"]["user_id"]
        external = "te-client-" + fingerprint(user, source, first["client_turn_id"])
        runtime = dict(payload["runtime"])
        refs = {(ref["skill_id"], ref["version"]): ref for turn in turns
                for ref in [*transcripts.pinned_skill_refs(turn), *(x for x in turn.get("skill_refs", [])
                            if x.get("used") is False and x.get("skill_id") and x.get("version"))]}
        if refs and runtime.get("agent_graph"):
            graph = runtime["agent_graph"]
            root = graph["entry_agent_id"]
            runtime["agent_graph"] = {**graph, "agents": {root: {**graph["agents"][root], "skills": [
                {key: ref[key] for key in ("name", "skill_id", "version")} for ref in refs.values()]}}}
        else:
            runtime.pop("agent_graph", None)
        payload = {**payload, "runtime": runtime, "turns": turns, "business_time": first["timestamp"],
                   "session_id": f"{external}:{source}:{fingerprint(turns)}"}
    return None, payload


def retry_reports(profile, api, *, now=None):
    from .capture import exclusive

    base = profile_key(profile)
    if api is None or not (base / "report-outbox").exists():
        return {}
    counts = {}
    with exclusive(base / "report-outbox.lock", wait=True):
        for path in (base / "report-outbox").glob("*.json"):
            cfg, item = config(profile), read_json(path)
            payload = item["payload"]
            runtime = payload["runtime"]["type"]
            rule = project_rule(profile, item["project"], runtime=runtime)
            if (item["binding"] != [cfg["url"], cfg["tenant"], cfg["user_id"]]
                    or runtime not in configured_runtimes(cfg) or cfg["features"]["capture"]["mode"] != "auto"
                    or item["tool_content"] != cfg.get("tool_content", "text")
                    or not rule or list(rule) != item["rule"]):
                state = "report_revoked"
            elif not evolution_retry_allowed(cfg, runtime, payload, [item["project"]]):
                counts["report_consent_changed"] = counts.get("report_consent_changed", 0) + 1
                continue  # Keep the original bytes for reconciliation, never infer a never-received result.
            else:
                if item.get("native_wait"):
                    state, ready = _settle_unattempted_report(profile, cfg, item, time.time() if now is None else now)
                    if state:
                        counts[state] = counts.get(state, 0) + 1
                        if state == "report_delegated":
                            path.unlink()
                        continue
                    payload = ready
                    item = {key: value for key, value in item.items() if key not in {"native_wait", "not_before"}}
                    atomic_json(path, {**item, "payload": payload})
                try:
                    _send_report(api, profile, cfg, payload)
                    state = "report_sent"
                except ApiError as exc:
                    if exc.status not in {400, 409, 413, 422}:
                        counts[exc.code] = counts.get(exc.code, 0) + 1
                        break
                    state = "report_rejected"
                    atomic_json(base / "capture-issues" / path.name, {"runtime": runtime, "state": state,
                                "session_id": payload["session_id"], "error": exc.code, "observed_at": time.time()})
                except (ClientError, OSError):
                    # Keep the exact packet when delivery or receipt persistence is uncertain.
                    counts["report_receipt_unconfirmed"] = counts.get("report_receipt_unconfirmed", 0) + 1
                    continue
            path.unlink()
            counts[state] = counts.get(state, 0) + 1
    return counts
