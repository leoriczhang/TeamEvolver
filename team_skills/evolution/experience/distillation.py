"""Select Session evidence and distill it into reference notes."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone

from openai import APIError

from session_ingestion.trace_coverage import trace_coverage
from team_skills.evolution.experience.evidence import excerpt, production_receipts, turn_evidence
from team_skills.evolution.experience.notes import REQUEST_FRAMING, experience_filename
from team_skills.evolution.methodology import MethodologyOutputError, _ask, _text
from team_skills.evolution.repository import digest
from team_skills.evolution.requests import substantive, title_hint, user_turns
from team_skills.evolution.session_processing import task_groups
from team_skills.evolution.source_context import varying_instructions
from team_skills.library.publication_policy import experience_path, safe_experience_markdown
from team_skills.prompt_studio.catalog import effective_prompt
from teamevolver.observability.langfuse import private_trace_content
from teamevolver.prompt_runtime import selected
from teamevolver.prompts.experience.distillation import ASSESS_USER_APPROVAL, AUTO_DISTILL, MANUAL_DISTILL

logger = logging.getLogger(__name__)
ADMISSION_VERSION = "three-user-turns-or-model-approval-v3"
MIN_USER_TURNS = 3
_APPROVAL_BATCH_SIZE = 8


def experience_user_inputs(session):
    if "_experience_user_inputs" in session and not session.get("turns"):
        return [row for row in session["_experience_user_inputs"] if substantive(row["text"])]
    raw = {i: turn for i, turn in enumerate(session.get("turns") or [], 1) if isinstance(turn, dict)}
    result = []
    for row in user_turns(session):
        number = row["turn"]
        result.append({"turn": number, "text": excerpt(row["text"], 1000),
                       "preceding_response": excerpt(raw.get(number - 1, {}).get("response_text"), 380)})
    return result


async def admitted_sessions(llm, sessions):
    """Admit by turn count or model-identified user approval."""
    sessions = {session["session_id"]: session for session in sessions}
    admitted, pending = set(), []
    for sid, session in sessions.items():
        turns = experience_user_inputs(session)
        if len(turns) >= MIN_USER_TURNS:
            admitted.add(sid)
        elif any(turn["turn"] > 1 or turn["preceding_response"] for turn in turns):
            pending.append({"session_id": sid, "turns": turns})

    async def review(batch):
        eligible = {
            (row["session_id"], turn["turn"]): turn["text"]
            for row in batch for turn in row["turns"]
            if turn["turn"] > 1 or turn["preceding_response"]
        }
        try:
            approvals = await _ask(llm, selected("experience_approval", ASSESS_USER_APPROVAL),
                                   {"sessions": batch}, "approvals")
        except (APIError, MethodologyOutputError, RuntimeError, TimeoutError) as exc:
            logger.warning("Could not assess user approval for %d short sessions: %s", len(batch), type(exc).__name__)
            return
        for row in approvals:
            sid, turn, quote = row.get("session_id"), row.get("turn"), row.get("quote")
            if (isinstance(sid, str) and type(turn) is int and isinstance(quote, str)
                    and quote.strip() and quote.strip() in eligible.get((sid, turn), "")):
                admitted.add(sid)
    await asyncio.gather(*(review(pending[start:start + _APPROVAL_BATCH_SIZE])
                           for start in range(0, len(pending), _APPROVAL_BATCH_SIZE)))
    return {sid: session for sid, session in sessions.items() if sid in admitted}


def _business_order(session):
    value = session.get("business_time")
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            value = None
    if not isinstance(value, datetime):
        value = datetime.min
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc), session["session_id"])


async def distill(llm, *, name, sessions, published, current_ma_prompt=None, checkpoint=None, rejected_points=None):
    sources = {s["session_id"]: s for s in sorted(sessions, key=_business_order, reverse=True)}
    if not sources:
        return []
    by_session = {sid: experience_user_inputs(s) for sid, s in sources.items()}
    single = {sid for sid, turns in by_session.items() if len(turns) == 1}
    signals = {}
    evidence = []
    for sid, session in sources.items():
        requests = {row["turn"]: row["text"] for row in by_session[sid]}
        if not requests:
            continue
        turns = session.get("turns") or []
        for index, turn in enumerate(turns):
            if not isinstance(turn, dict):
                continue
            receipts = production_receipts(turn)
            roles = {row["role"] for row in receipts}
            if not roles.intersection({"implementation", "research"}) and not {"appearance", "verification"} <= roles:
                continue
            key = f"r{len(evidence) + 1}"
            signals[key] = {"session_id": sid, "turn": index + 1}
            evidence.append({"id": key, "turn": index + 1, "case": sid, "kind": "production",
                             **turn_evidence(turn, receipts), "user": requests.get(index + 1, "")})
    covered = {(row["case"], row["turn"]) for row in evidence}
    while any(by_session.values()):
        for sid, items in by_session.items():
            if not items:
                continue
            turn = items.pop()
            if (sid, turn["turn"]) in covered:
                continue
            key = f"s{len(evidence) + 1}"
            signals[key] = {"session_id": sid, "turn": turn["turn"]}
            # Non-media tasks may have a visible answer or a verified tool
            # result without matching any specialized production receipt.
            turns = sources[sid].get("turns") or []
            outcome = turn_evidence(turns[turn["turn"] - 1], []) if turns else {}
            evidence.append({"id": key, "turn": turn["turn"], "case": sid, **outcome,
                             "kind": "opening_request" if turn["turn"] == 1 else "followup",
                             "user": turn["text"], "preceding_response": turn["preceding_response"]})
    openings = opening_user_requests(sources.values())
    coverage = {sid: trace_coverage(s) for sid, s in sources.items()}
    for row in evidence:
        observed = coverage[row["case"]]
        if any(observed.values()):
            row["trace_coverage"] = observed
        if row["case"] in single:
            row["requires_result"] = True
    evidence = [r for r in evidence if not r.get("requires_result") or _results(r)]
    if not evidence:
        return []
    return await distill_batches(llm, name=name, published=published, sources=sources,
                                 evidence_key="signals", prompt=effective_prompt("experience_auto", AUTO_DISTILL),
                                 signals=signals, evidence=evidence,
                                 quotes=[row[k] for row in evidence for k in ("user", "assistant") if k in row],
                                 checkpoint=checkpoint, track_recurrence=True, opening_requests=openings,
                                 current_ma_prompt=current_ma_prompt, rejected_points=rejected_points)


async def distill_selected(llm, *, name, sessions, published, checkpoint=None, current_ma_prompt=None):
    sessions = list((await admitted_sessions(llm, sessions)).values())
    # Keep the opening request and recent turns from each selected Session.
    indexed = {
        s["session_id"]: [
            (i, turn) for i, turn in enumerate(s.get("turns") or [], 1)
            if isinstance(turn, dict) and any(turn.get(k) for k in ("prompt_text", "response_text", "tool_results"))
        ] for s in sessions
    }
    turns, signals = [], {}
    coverage = {s["session_id"]: trace_coverage(s) for s in sessions}
    requests = {s["session_id"]: {r["turn"]: r["text"] for r in experience_user_inputs(s)} for s in sessions}

    def add_turn(case, sid, item):
        number, turn = item
        ident = f"t{len(turns) + 1}"
        signals[ident] = {"session_id": sid, "turn": number}
        turns.append({"id": ident, "case": case, "turn": number, **turn_evidence(turn),
                      **({"trace_coverage": coverage[sid]} if any(coverage[sid].values()) else {}),
                      "user": requests[sid].get(number, "")})

    for case, (sid, queue) in enumerate(indexed.items(), 1):
        if queue:
            add_turn(case, sid, queue.pop(0))
    while any(indexed.values()):
        for case, (sid, queue) in enumerate(indexed.items(), 1):
            if queue:
                add_turn(case, sid, queue.pop())
    if not turns:
        return []
    turns.sort(key=lambda t: (t["case"], t["turn"]))
    return await distill_batches(llm, name=name, published=published,
                                 sources={s["session_id"]: s for s in sessions},
                                 evidence_key="turns", prompt=effective_prompt("experience_manual", MANUAL_DISTILL),
                                 signals=signals, evidence=turns,
                                 quotes=[t[key] for t in turns for key in ("user", "assistant")],
                                 checkpoint=checkpoint, track_recurrence=True,
                                 opening_requests=opening_user_requests(sessions), current_ma_prompt=current_ma_prompt)


def _results(row):
    """Return excerpts from this turn, excluding prompt echoes and failed tools."""
    answer = row.get("assistant")
    values = [answer] if answer != row.get("user") else []
    for field in ("tool_receipts", "production_receipts"):
        values.extend(receipt.get("result") for receipt in row.get(field, []))
    return [value for value in values if isinstance(value, str) and value.strip()]


def _grounded(note, required):
    ids = note.get("signal_ids")
    if not isinstance(ids, list):
        return False
    quotes = note.get("result_quotes")
    for key in ids:
        if not isinstance(key, str) or key not in required:
            continue
        quote = quotes.get(key) if isinstance(quotes, dict) else None
        if not isinstance(quote, str) or not quote.strip() or not any(
            quote.strip() in output for output in required[key]
        ):
            return False
    return True


async def distill_batches(llm, *, name, published, sources, evidence_key, prompt, signals, evidence, quotes,
                          checkpoint=None, track_recurrence=False, opening_requests=None, current_ma_prompt=None,
                          rejected_points=None):
    """Review every input, shrinking slow windows and retaining completed notes on retry."""
    result, known = [], dict(published)
    varying = varying_instructions(sources.values())
    tasks = task_groups(sources.values())
    labels = {}
    for row in evidence:
        sid = signals[row["id"]]["session_id"]
        row["task_group"] = labels.setdefault(tasks[sid], len(labels) + 1)
        if evidence_key == "signals" and (title := title_hint(sources[sid])):
            row["title_hint"] = title
        if sid in varying:
            row["same_version_system_varies"] = True

    async def review(batch):
        selected = {row["id"]: signals[row["id"]] for row in batch}
        priority = {event["path"] for row in batch for event in row.get("skill_file_events", [])
                    if event.get("name") == name and event.get("action") == "read" and event.get("path")}
        payload = {**published_context(name, known, priority=priority), evidence_key: batch}
        if any(r.get("trace_coverage") for r in batch):
            payload["evidence_limits"] = (
                "缺失的工具记录不能由推测补齐。点名或读取不证明版本、执行或成功。仅将用户纠正用于适用边界、"
                "检查项和验收约束，执行方法必须有可核对的结果。失败输出不能当作成功依据。"
            )
        if rejected_points:
            payload["rejected_points"] = rejected_points
        if current_ma_prompt:
            from team_skills.evolution.source_context import contract_card
            from teamevolver.prompts.ma.evolution import DISTILLATION_SOURCE_PROMPT_GUIDANCE

            session_ids = dict.fromkeys(item["session_id"] for item in selected.values())
            payload.update(
                ma_prompt_context_guidance=DISTILLATION_SOURCE_PROMPT_GUIDANCE,
                current_ma_skill_prompt=current_ma_prompt,
                historical_session_prompt_contracts=contract_card([sources[sid] for sid in session_ids]),
            )
        openings = opening_requests or {}
        context = {row["id"]: openings[sid] for row in batch
                   if (sid := selected[row["id"]]["session_id"]) in openings
                   and openings[sid] not in (row.get("user"), row.get("quote"))}
        if context:
            payload["opening_requests"] = context

        async def extract():
            with private_trace_content(bool(current_ma_prompt)):
                proposed = await _ask(llm, prompt, payload, "notes")
            required = {row["id"]: _results(row) for row in batch if row.get("requires_result")}
            grounded = [note for note in proposed if _grounded(note, required)]
            return [{k: v for k, v in note.items() if k != "signal_ids"} for note in
                    render_notes(known, sources, selected, grounded, [*quotes, *openings.values()],
                                 track_recurrence=track_recurrence)]

        try:
            if checkpoint is None:
                notes = await extract()
            else:
                key = digest({"prompt": prompt, "input": payload, "sources": selected})
                notes = await checkpoint(key, extract)
        except (TimeoutError, MethodologyOutputError):
            if len(batch) == 1:
                raise
            middle = len(batch) // 2
            await review(batch[:middle])
            await review(batch[middle:])
            return
        known.update({note["path"]: note["markdown"].encode() for note in notes})
        result.extend(notes)

    window, chars = [], 0
    for row in evidence:
        size = len(json.dumps(row, ensure_ascii=False))
        if window and (len(window) >= 16 or chars + size > 25_000):
            await review(window)
            window, chars = [], 0
        window.append(row)
        chars += size
    if window:
        await review(window)
    return result


def opening_user_requests(sessions):
    return {s["session_id"]: excerpt(turns[0]["text"], 650)
            for s in sessions if (turns := experience_user_inputs(s)) and turns[0]["turn"] == 1}


def published_context(name, published, *, priority=()):
    notes = {}
    selected = {path for path in published if experience_path(path)}
    remaining = 24_000
    for path in sorted(selected, key=lambda p: (p not in priority, p)):
        data = published[path]
        snippet = data.decode("utf-8", errors="replace")[:1200]
        if len(path) + len(snippet) > remaining:
            continue
        notes[path] = snippet
        remaining -= len(path) + len(snippet)
    return {
        "skill": name,
        "skill_md": published["SKILL.md"].decode("utf-8", errors="replace")[:36000],
        "existing_notes": notes,
        **({"omitted_note_count": len(selected) - len(notes)} if len(notes) < len(selected) else {}),
    }


def render_notes(published, sources, signals, proposed, quotes, *, track_recurrence=False):
    result, seen = [], set(published.values())
    by_body = {}
    used = {path for path in published if experience_path(path)}
    long_quotes = {" ".join(quote.split()) for quote in quotes if len(quote.strip()) >= 16}
    long_quotes.discard("")
    for row in proposed:
        ids = row.get("signal_ids")
        if not isinstance(ids, list):
            continue
        keys = list(dict.fromkeys(k for k in ids if isinstance(k, str) and k in signals))
        evidence = [signals[key] for key in keys]
        title, when = (" ".join(_text(row, key).split()) for key in ("title", "when"))
        procedure, check = (_text(row, key, limit=8_000) for key in ("procedure", "check"))
        if not evidence or not all((title, when, procedure, check)):
            continue
        if any(re.search(r"(?m)^[ \t]{0,3}#{1,6}(?:[ \t]|$)", section) for section in (procedure, check)):
            continue
        markdown = f"# {title}\n\n适用情形：{when}\n\n## 做法\n\n{procedure}\n\n## 核验\n\n{check}\n"
        if REQUEST_FRAMING.search(markdown):
            continue
        plain = " ".join(markdown.split())
        if any(quote in plain for quote in long_quotes):
            continue
        if any(sid in markdown for sid in sources if len(sid) >= 8):
            continue
        body = markdown.encode()
        if (not track_recurrence and body in seen) or not safe_experience_markdown(markdown):
            continue
        refs = [{"session_id": s["session_id"], "turn": s["turn"]} for s in evidence]
        if body in by_body:
            previous = by_body[body]["sources"]
            previous.extend(ref for ref in refs if ref not in previous)
            previous_keys = by_body[body]["signal_ids"]
            previous_keys.extend(key for key in keys if key not in previous_keys)
            continue
        trigger = row.get("trigger")
        if trigger is not None and trigger not in ("task", "stage", "state"):
            continue
        directory = f"experience/{trigger}/" if trigger else "experience/"
        path = experience_filename(title, used, directory=directory)
        seen.add(body)
        by_body[body] = {"path": path, "markdown": markdown, "sources": refs, "signal_ids": keys}
        result.append(by_body[body])
    return result
