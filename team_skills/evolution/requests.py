"""Main-thread requests shared by Skill planning and reference experience."""
from __future__ import annotations

import hashlib
import json
import re

from teamevolver.logging_runtime import redact

_REMINDER = re.compile(r"<system-reminder\b[^>]*>.*?</system-reminder>", re.I | re.S)
_CONTINUATION = re.compile(
    r"(?:(?:请)?继续(?:吧|执行|完成|上一个任务|之前的任务)?|接着做|"
    r"(?:please )?continue(?: (?:the task|from where you left off))?|"
    r"resume(?: (?:the task|from where you left off))?)[\s.!。！]*", re.I,
)
_AUTO_TEMPLATE = re.compile(
    r"^(?:请继续执行该会话原来的用户需求|继续当前用户原先授权的任务|从当前会话的中断处继续原任务)"
)
_SYNTHETIC = {"system", "developer", "assistant", "tool", "scheduler", "automation",
              "auto_continue", "automatic_continuation"}


def substantive(text):
    return bool(text) and not _CONTINUATION.fullmatch(text) and not _AUTO_TEMPLATE.match(text)


def _requests(session):
    if "_sop_turns" in session and not session.get("turns"):
        # Old projections may include automation. Reuse the filtered turn numbers
        # if they were captured alongside the full-length excerpts.
        allowed = {r["turn"] for r in session.get("_experience_user_inputs", [])}
        for row in session["_sop_turns"]:
            if "_experience_user_inputs" not in session or row["turn"] in allowed:
                yield row["turn"], row["text"]
        return
    for index, turn in enumerate(session.get("turns") or [], 1):
        if not isinstance(turn, dict) or not isinstance(turn.get("prompt_text"), str):
            continue
        origin = str(turn.get("prompt_role") or turn.get("prompt_origin") or "").strip().lower()
        if origin not in _SYNTHETIC and turn.get("is_auto_continuation") is not True:
            yield index, turn["prompt_text"]


def user_turns(session, *, limit=4000):
    rows = []
    for number, value in _requests(session):
        text = _REMINDER.sub("", value).strip()
        if substantive(text):
            rows.append({"turn": number, "text": text[:limit]})
    return rows


def request_key(session):
    """Compare actual inputs, never delivery text, temporary instructions or run IDs."""
    if not session.get("turns") and session.get("_request_key"):
        return session["_request_key"]
    prompts = [" ".join(row["text"].split()) for row in user_turns(session, limit=None)]
    if not prompts:
        return ""
    materials = sorted({m["sha256"] for m in session.get("source_materials") or []
                        if isinstance(m, dict) and isinstance(m.get("sha256"), str) and m["sha256"]})
    return hashlib.sha256(json.dumps([prompts, materials], ensure_ascii=False).encode()).hexdigest()


def title_hint(session):
    """Untrusted task context for disambiguation, never a user quote."""
    title = session.get("title") or (session.get("meta") or {}).get("title")
    return redact(title[:240])[:120] if isinstance(title, str) else ""
