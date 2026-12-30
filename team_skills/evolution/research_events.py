"""Recover a single MA research turn and check citations against its returned tool evidence."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from team_skills.evolution.research_inputs import clean
from team_skills.evolution.research_reader import public_url
from teamevolver.managed_agents.events import PREVIEW, TOOL_USES, root_thread_id

_MAX_EVENTS = 4096
_MAX_DOCUMENT = 65536
_MAX_RESULT = 32768
_MAX_RECEIPTS = 256
_TOOL_RESULTS = {"agent.tool_result", "agent.mcp_tool_result", "agent.custom_tool_result"}
_SEARCH = {"search", "websearch", "searchweb", "searchengine", "bravesearch", "githubsearch", "papersearch"}
_FETCH = {"webfetch", "fetch", "fetchurl", "openurl", "webread", "readurl", "read", "readwebpage", "open"}
_VIEW = {"browser", "browseropen", "browsernavigate", "browserscreenshot", "screenshot",
         "viewimage", "viewvideo", "openimage", "openvideo", "imageunderstanding", "videounderstanding"}
_CHANNELS = {"web": "web", "project": "projects", "paper": "papers", "reference": "references", "visual": "references"}
_URL = re.compile(r"""https?://[^\s<>"'\x60，。；！？、【】（）\[\]{}]+""", re.I)
_UNSAFE = re.compile(
    r"(?i)(?:[a-z][\w+.-]*://|www\.|\x60\x60\x60|<[^>]*>|[\x00-\x08\x0b-\x1f\x7f\ud800-\udfff]|"
    r"(?:api[_-]?key|access[_-]?token|secret|password|authorization)\s*[:=]|\bbearer\s+|"
    r"\b(?:sk-|gh[pousr]_|github_pat_)[\w-]{10,}|\[redacted\]|/mnt/session/|/Users/|/home/|"
    r"ignore (?:all |the )?(?:prior|previous) instructions|忽略(?:此前|之前|先前|以上|所有).{0,8}指令)"
)
_WRITE_PATH = re.compile(r"/mnt/session/outputs/[\w.-]{1,110}\.(?:json|md)")


def _body(event, limit, *, prefix=False):
    content = event.get("content")
    if isinstance(content, str):
        return content[:limit] if prefix or len(content) <= limit else ""
    if not isinstance(content, list) or (not prefix and len(content) > 128):
        return ""
    blocks, size = [], 0
    for block in content[:128]:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            if len(block["text"]) > limit - size:
                if not prefix:
                    return ""
                blocks.append(block["text"][:max(0, limit - size)])
                break
            blocks.append(block["text"])
            size += len(block["text"]) + 1
    return "\n".join(blocks)


def _unique_object(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("Duplicate field")
        obj[key] = value
    return obj


def _decode(text, *, bounded_page=False):
    if not isinstance(text, str) or (not bounded_page and len(text) > _MAX_DOCUMENT):
        return None
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        header, _, rest = text.partition("\n")
        if header.strip().lower() in {"```", "```json"}:
            text = rest[:-3].strip()
    try:
        return json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        return None


def _arguments(event):
    raw = event.get("input") or event.get("arguments")
    if isinstance(raw, str):
        raw = _decode(raw)
    return raw if isinstance(raw, dict) else {}


def _name(event):
    raw = event.get("name")
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:-]{0,62}", raw):
        return ""
    return raw if not _UNSAFE.search(raw) and clean(raw, 64) == raw else ""


def _tool(event):
    return re.split(r"__|[.:]", _name(event))[-1].replace("_", "").replace("-", "").lower()


def _failed(event):
    code = event.get("status_code")
    return bool(event.get("is_error") or event.get("has_error") or event.get("error")
                or event.get("success") is False or (isinstance(code, int) and code >= 400)
                or event.get("status") in ("error", "failed", "cancelled", "rejected", "timeout"))


def _search_hits(value, depth=0):
    """Keep one URL and its own text together; a quote in an adjacent search hit cannot support a claim."""
    if depth >= 5:
        return
    if isinstance(value, list):
        for row in value[:24]:
            yield from _search_hits(row, depth + 1)
    elif isinstance(value, dict) and not _failed(value):
        # An index envelope or metadata URL does not identify its nested hits.
        children = [value[k] for k in ("results", "items", "data", "hits", "web") if isinstance(
            value.get(k), (dict, list))]
        if children:
            for child in children:
                yield from _search_hits(child, depth + 1)
            return
        url = public_url(value.get("url") or value.get("link") or value.get("href"))
        if url:
            for key in ("snippet", "description", "text", "content", "summary", "abstract"):
                if isinstance(value.get(key), str):
                    yield url, value[key]


def requested_urls(args):
    targets = [args.get("url") or args.get("uri") or args.get("href")]
    if isinstance(args.get("urls"), list):
        targets.extend(args["urls"])
    if isinstance(args.get("fetch_request_list"), list):
        targets.extend(item.get("url") or item.get("uri") for item in args["fetch_request_list"]
                       if isinstance(item, dict))
    return {url for item in targets if (url := public_url(item))}


def requested_native_link(link, requested):
    """Ark sometimes drops a trailing slash when rendering the fetched URL.

    The citation still must match the response URL and its own Content block
    exactly. Only tolerate removal of one trailing slash from the request path.
    """
    if link in requested:
        return True
    path, query, params = link.partition("?")
    return not path.endswith("/") and path + "/" + query + params in requested


def native_results(body):
    """Ark renders several fetches in one result. Never attribute a sibling's quote or metadata."""
    text = body.lstrip()
    if not text.startswith(("Fetch results:", "Search results:")):
        return None
    marker = "Content" if text.startswith("Fetch results:") else "Snippet"
    matches = []
    for block in re.split(r"(?m)^Result[ \t]+\d+(?::|[ \t]*\r?$)", text)[1:]:
        parts = re.split(r"(?m)^" + marker + r":[ \t]*", block, maxsplit=1)
        if len(parts) != 2:
            continue
        links = re.findall(r"(?m)^URL:[ \t]*(\S+)[ \t]*\r?$", parts[0])
        if len(links) != 1 or not (link := public_url(links[0])):
            continue
        content = re.split(r"(?m)^Response[ \t]+\d+:[ \t]*\r?$", parts[1], maxsplit=1)[0].strip()
        if content and not re.match(r"(?i)^(?:error:|failed:|http(?:/\S+)? [45]\d{2}\b)", content):
            matches.append((link, " ".join(content.split())))
    return matches


def _search_text(text):
    if text.lstrip().startswith(("{", "[", "```")):
        decoded = _decode(text)
        if decoded is not None or text.lstrip().startswith(("{", "[{", "[\n", "```")):
            yield from _search_hits(decoded)
            return
    # Accept a plain-text hit only if its URL is unambiguous.
    links = _URL.findall(text)
    if len(links) == 1 and (url := public_url(links[0].rstrip(").,;:!?"))):
        yield url, text


def _receipts(call, result):
    tool = _tool(call)
    if tool not in _SEARCH | _FETCH | _VIEW or _failed(call) or _failed(result):
        return
    if call["type"].removesuffix("use") != result["type"].removesuffix("result"):
        return
    full = _body(result, 512 * 1024, prefix=True)
    if (blocks := native_results(full)) is not None:
        requested = requested_urls(_arguments(call))
        for link, excerpt in blocks:
            if tool in _SEARCH or (tool in _FETCH and requested_native_link(link, requested)):
                yield link, excerpt[:_MAX_RESULT], False
        return
    output = _body(result, _MAX_RESULT, prefix=tool not in _SEARCH)
    if re.match(r"(?i)^\s*(?:error:|failed:|http(?:/\S+)? [45]\d{2}\b)", output):
        return
    if tool in _SEARCH:
        for url, excerpt in _search_text(output):
            yield url, " ".join(excerpt.split()), False
        return
    requested = requested_urls(_arguments(call))
    if len(requested) != 1:
        return
    url, = requested
    if output.lstrip().startswith("{"):
        document = _decode(output)
        if isinstance(document, dict) and (_failed(document) or
                                         (document.get("url") and public_url(document["url"]) != url)):
            return
    blocks = result.get("content")
    image = isinstance(blocks, list) and any(
        isinstance(b, dict) and b.get("type") in ("image", "image_url", "video", "video_url")
        for b in blocks[:128]
    )
    if output.strip() or image:
        viewed = tool in _VIEW and tool not in {"browser", "browseropen", "browsernavigate"}
        yield url, " ".join(output.split()), image or viewed


def _outcome(status, names=()):
    return {"status": status, "content": "", "tool_names": list(names)[:16], "_evidence": []}


def inspect_turn(events: list[dict], session_status: str, marker: str) -> dict:
    """Read ascending MA history. The returned content and evidence are ephemeral, not log fields."""
    if (not isinstance(marker, str) or not 1 <= len(marker) <= 256
            or not isinstance(events, list) or len(events) > _MAX_EVENTS):
        return _outcome("conflict")
    if session_status in ("terminated", "failed", "cancelled", "expired"):
        return _outcome("terminated")
    unique = {}
    for i, event in enumerate(events):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return _outcome("conflict")
        if event["type"] in PREVIEW:
            continue
        eid = event.get("id") or i
        if not isinstance(eid, (int, str)) or (eid in unique and unique[eid]["type"] != event["type"]):
            return _outcome("conflict")
        unique[eid] = event
    history = list(unique.values())
    token = re.compile(r"(?<![a-zA-Z0-9_])" + re.escape(marker) + r"(?![a-zA-Z0-9_])")
    marked = [i for i, e in enumerate(history) if e["type"] == "user.message"
              and token.search(_body(e, _MAX_DOCUMENT))]
    # Backward pagination can omit the original thread-start event. A tagged
    # marker still identifies its root, even if a child starts later on.
    first = marked[0] if marked else len(history)
    root = root_thread_id(history[:first])
    if not root and marked:
        root = history[first].get("session_thread_id") or root_thread_id(history)
    primary = [i for i, e in enumerate(history) if not e.get("session_thread_id") or e["session_thread_id"] == root]
    if any(history[i]["type"] == "session.status_terminated" for i in primary):
        return _outcome("terminated")
    users = {i for i in primary if history[i]["type"] == "user.message"}
    starts = users.intersection(marked)
    if not starts:
        return _outcome("pending")
    if starts != {max(users)}:
        return _outcome("conflict")
    boundary = max(users)
    current = [history[i] for i in primary if i > boundary]
    idle, message, written = False, "", ""
    names, calls, outputs, aliases = {}, [], {}, {}
    for event in current:
        kind = event["type"]
        if kind == "session.error":
            return _outcome("terminated", names)
        if kind == "session.status_idle":
            reason = event.get("stop_reason")
            if isinstance(reason, dict):
                reason = reason.get("type")
            if reason not in (None, "", "end_turn"):
                return _outcome("terminated", names)
            idle = True
        elif kind == "session.status_running":
            idle = False
        elif kind == "agent.message":
            idle = False
            message = "" if _failed(event) else _body(event, _MAX_DOCUMENT).strip()
        elif kind in TOOL_USES:
            idle = False
            message = ""  # Never finalize an earlier planning message after another tool ran.
            if name := _name(event):
                names[name] = None
            # Native MA normally keys the call by event.id. Some adapters
            # preserve a distinct use ID in addition to the event ID.
            for key in ("id", "tool_use_id", "custom_tool_use_id", "mcp_tool_use_id"):
                ident = event.get(key)
                if not isinstance(ident, str) or not ident:
                    continue
                if aliases.setdefault(ident, len(calls)) != len(calls):
                    return _outcome("conflict", names)
            calls.append(event)
        elif kind in _TOOL_RESULTS:
            ident = event.get("tool_use_id") or event.get("custom_tool_use_id") or event.get("mcp_tool_use_id")
            if isinstance(ident, str) and ident in aliases:
                index = aliases[ident]
                outputs[index] = event if index not in outputs else {}
    if session_status == "running" or (not idle and session_status != "idle"):
        return _outcome("running", names)
    evidence = []
    # Only this turn's native image/video inputs can support a direct visual
    # observation. A URL in the text prompt alone is not a media receipt.
    blocks = history[boundary].get("content")
    if isinstance(blocks, list) and not _failed(history[boundary]):
        for block in blocks[:128]:
            if not isinstance(block, dict) or block.get("type") not in ("image", "video") or _failed(block):
                continue
            source = block.get("source")
            if isinstance(source, dict) and source.get("type") == "url" and (url := public_url(source.get("url"))):
                evidence.append((url, "", True))
    for index, call in enumerate(calls):
        result = outputs.get(index)
        if _tool(call) == "write" and not _failed(call):
            args = _arguments(call)
            path = args.get("file_path") or args.get("path")
            if (isinstance(path, str) and _WRITE_PATH.fullmatch(path)
                    and (result is None or result and not _failed(result))):
                raw = args.get("content")
                written = raw if isinstance(raw, str) and len(raw) <= _MAX_DOCUMENT else ""
        if result and len(evidence) < _MAX_RECEIPTS:
            for entry in _receipts(call, result):
                evidence.append(entry)
                if len(evidence) >= _MAX_RECEIPTS:
                    break
    if not idle and not (message or written):
        return _outcome("running", names)
    result = _outcome("idle", names)
    if written and not isinstance(_decode(message), dict):
        message = written
    result.update(content=message, _evidence=evidence)
    return result


def _field(row, key, limit):
    raw = row.get(key)
    if not isinstance(raw, str) or len(raw) > limit or _UNSAFE.search(raw):
        return ""
    value = " ".join(raw.split())
    return value if value == clean(raw, limit) else ""


def parse_findings(observation: dict, *, allowed_methods: set[str], sources: list[str],
                   urls: list[str], deep: bool) -> list[dict]:
    rows = proposed_findings(observation, allowed_methods=allowed_methods, sources=sources, urls=urls, deep=deep)
    if deep:
        return [row for row in rows if attributed(row, observation.get("_evidence", []))]
    return rows[:3]


def attributed(row, evidence):
    return any(link == row["url"] and (observed if row["kind"] == "visual" else row["quote"] in excerpt)
               for link, excerpt, observed in evidence)


def proposed_findings(observation: dict, *, allowed_methods: set[str], sources: list[str],
                      urls: list[str], deep: bool) -> list[dict]:
    """Validate fields and permissions. Callers must still match each claim against actual receipts."""
    if observation.get("status") != "idle":
        return []
    report = _decode(observation.get("content"), bounded_page=deep)
    rows = report.get("findings") if isinstance(report, dict) else None
    if not isinstance(rows, list):
        return []
    approved = {public_url(url) for url in urls}
    results, seen = [], set()
    for row in (rows if deep else rows[:16]):
        if not isinstance(row, dict):
            continue
        kind = _field(row, "kind", 16)
        if kind not in _CHANNELS or _CHANNELS[kind] not in sources:
            continue
        url = public_url(row.get("url"))
        if not url or (kind in {"reference", "visual"} and url not in approved):
            continue
        fields = {key: _field(row, key, n) for key, n in (
            ("title", 240), ("quote", 320 if deep else 160), ("comparison", 500), ("procedure", 350),
            ("limit", 350), ("test", 350), ("topic", 160 if deep else 60), ("methodology_id", 100),
        )}
        if not all(fields.values()) or len(fields["quote"]) < 16 or fields["methodology_id"] not in allowed_methods:
            continue
        if not deep and not attributed({"url": url, "kind": kind, **fields}, observation.get("_evidence", [])):
            continue
        key = (url, kind, fields["methodology_id"], fields["quote"]) if deep else (url, kind)
        if key in seen:
            continue
        seen.add(key)
        results.append({"kind": kind, "url": url, **fields, "retrieved_at": datetime.now(timezone.utc).isoformat()})
    return results
