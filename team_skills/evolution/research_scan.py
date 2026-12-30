"""Read a long MA turn backwards without retaining raw web, media or conversation bodies."""
from __future__ import annotations

import json
import re
import time

from teamevolver.managed_agents import MAError
from teamevolver.managed_agents.client import _bounded
from teamevolver.managed_agents.events import TOOL_USES, text

from .repository import digest
from .research_events import (
    _FETCH,
    _TOOL_RESULTS,
    _VIEW,
    _arguments,
    _body,
    _decode,
    _failed,
    _name,
    _tool,
    native_results,
    requested_native_link,
    requested_urls,
)
from .research_reader import public_url
from .research_study import decode_output

_PAGE_BYTES = 8 * 1024 * 1024


async def latest_user(client, sid, token):
    """For a managed continuation check the last user, not all of the previous research."""
    page = await client.request("GET", f"sessions/{sid}/events",
                                params={"order": "desc", "limit": 1, "types": ["user.message"]})
    event = next((e for e in page.get("data", []) if e.get("type") == "user.message"), {})
    return bool(token and text(event).split("\n", 1)[0] == token)


def _result(event, rows):
    if _failed(event):
        return {}
    body = _body(event, _PAGE_BYTES)
    if re.match(r"(?i)^\s*(?:error:|failed:|http(?:/\S+)? [45]\d\d\b)", body):
        return {}
    if (blocks := native_results(body)) is not None:
        if not body.lstrip().startswith("Fetch results:"):
            return {}
        matches = [i for i, row in enumerate(rows, 1) if row["kind"] != "visual" and any(
            row["url"] == link and row["quote"] in excerpt for link, excerpt in blocks)]
        return {"type": event["type"], "matches": matches, "scoped": True} if matches else {}
    document = _decode(body, bounded_page=True) if body.lstrip().startswith("{") else None
    actual = ""
    if isinstance(document, dict):
        if _failed(document):
            return {}
        if document.get("url"):
            actual = public_url(document["url"])
            if not actual:
                return {}
    content = event.get("content")
    visual = isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") in {"image", "image_url", "video", "video_url"} for b in content
    )
    collapsed = " ".join(body.split())
    matches = [i for i, row in enumerate(rows, 1) if (not actual or row["url"] == actual)
               and (visual if row["kind"] == "visual" else row["quote"] in collapsed)]
    return {"type": event["type"], "matches": matches} if matches else {}


def _events(study, scan, events, token):
    """Reverse order means the final answer arrives before its evidence, even across pages."""
    for event in events:
        kind = event["type"]
        thread = event.get("session_thread_id")
        if kind in {"session.status_terminated", "session.error", "user.interrupt"}:
            return "conflict"
        if kind == "session.status_idle":
            reason = event.get("stop_reason")
            if isinstance(reason, dict):
                reason = reason.get("type")
            if reason not in (None, "", "end_turn"):
                return "conflict"
            scan["idle"] = True
        if kind not in TOOL_USES | _TOOL_RESULTS | {"agent.message", "user.message"}:
            continue
        if thread:
            if scan.setdefault("thread", thread) != thread:
                return "conflict"
        if kind == "agent.message" and "output" not in scan:
            if _failed(event):
                return "conflict"
            try:
                scan["output"] = decode_output(study, _body(event, _PAGE_BYTES))
            except (ValueError, TypeError):
                # Scan through to the initiating message before allowing any correction.
                scan["output"] = None
        rows = (scan.get("output") or {}).get("rows", study["candidates"])
        if kind == "user.message":
            if text(event).split("\n", 1)[0] != token:
                return "conflict"
            if "output" not in scan:
                return "empty" if scan.get("idle") else "pending"
            if not _failed(event) and isinstance(event.get("content"), list):
                media = {public_url(b["source"].get("url")) for b in event["content"]
                         if isinstance(b, dict) and b.get("type") in ("image", "video") and not _failed(b)
                         and isinstance(b.get("source"), dict) and b["source"].get("type") == "url"}
                scan["verified"].extend(i for i, row in enumerate(rows, 1)
                                        if row["kind"] == "visual" and row["url"] in media)
            return "idle"
        if kind in _TOOL_RESULTS:
            key = event.get("tool_use_id") or event.get("custom_tool_use_id") or event.get("mcp_tool_use_id")
            if key:
                ident = digest(key)
                scan["pending"][ident] = {} if ident in scan["pending"] else _result(event, rows)
        if kind in TOOL_USES:
            if "output" not in scan:
                return "conflict"
            if (name := _name(event)) and name not in study["tool_names"]:
                study["tool_names"].append(name)
            ids = {digest(event[k]) for k in ("id", "tool_use_id", "custom_tool_use_id", "mcp_tool_use_id")
                   if event.get(k)}
            receipts = [scan["pending"].pop(key) for key in ids if key in scan["pending"]]
            if _failed(event) or _tool(event) not in _FETCH | _VIEW or len(receipts) != 1:
                continue
            receipt = receipts[0]
            if not receipt or kind.removesuffix("use") != receipt["type"].removesuffix("result"):
                continue
            targets = requested_urls(_arguments(event))
            if receipt.get("scoped"):
                scan["verified"].extend(i for i in receipt["matches"]
                                        if requested_native_link(rows[i-1]["url"], targets))
            elif len(targets) == 1:
                scan["verified"].extend(i for i in receipt["matches"] if rows[i-1]["url"] in targets)
    return ""


async def read_stage(client, sid, token, study, checkpoint):
    """Yield a Worker slot between batches. No page, tool, elapsed time or total byte budget."""
    scan = study.setdefault("scan", {"pending": {}, "verified": [], "page": "", "limit": 50})
    start = time.monotonic()
    while True:
        params = {"order": "desc", "limit": scan["limit"]}
        if scan["page"]:
            params["page"] = scan["page"]
        async with client.http.stream("GET", f"sessions/{sid}/events", params=params) as response:
            if response.status_code != 200:
                raise MAError(response.status_code, "EventsUnavailable")
            try:
                page = json.loads(await _bounded(response, _PAGE_BYTES))
            except MAError as exc:
                if exc.status != 413 or scan["limit"] == 1:
                    raise
                scan["limit"] = max(1, scan["limit"] // 2)
                continue
        status = _events(study, scan, page.get("data") or [], token)
        if status:
            if status == "idle" and params.get("page") and not await latest_user(client, sid, token):
                return "conflict"
            return status
        cursor = page.get("next_page")
        if not cursor:
            return "pending"
        if cursor == scan["page"] or not isinstance(cursor, str):
            return "conflict"
        scan["page"] = cursor
        if time.monotonic() - start >= 5:
            await checkpoint()
            return "paging"
