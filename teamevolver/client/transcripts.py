"""Translate observed runtime records to a small, bounded Session v2 projection."""

from __future__ import annotations

import json
import re
import stat
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .file_access import add_receipt
from .local import ClientError, fingerprint

RUNTIMES = ("codex", "claude-code", "deepseek-harness", "opencode", "cursor", "qoder", "hermes-agent", "pi-agent",
            "kimi-code", "workbuddy", "doubao-work", "antigravity", "trae", "qwenwork", "zcode")
MAX_SOURCE = 64 * 1024 * 1024
MAX_PAYLOAD = 8 * 1024 * 1024
LIMIT_TEXT = 48_000
TRUNCATED_TEXT = "\n[truncated by TE client]"
NATIVE_SKILL_ACTIVATION = object()  # An explicit native event, not an absent tool result.
_SECRET_VALUE = r'''(?:"[^"\s\n]*"|'[^'\s\n]*'|`[^`\s\n]*`|[^\s,;，；&}()\[\]{}"'`\\<>]+)'''
_SECRET_NAME = (
    r"(?<![A-Za-z0-9])"
    r"(?:api[_-]?key|access[_-]?key|secret[_-]?key|private[_-]?key|tenant[_-]?key|te[_-]?key|"
    r"client[_-]?secret|api[_-]?secret|api[_-]?token|access[_-]?token|refresh[_-]?token|auth[_-]?token|"
    r"bearer[_-]?token|session[_-]?token|id[_-]?token|client[_-]?token|oauth[_-]?token|personal[_-]?token|"
    r"password|passwd|credential|authorization)"
    r"(?![A-Za-z0-9_])"
)
_BARE_SECRET_NAME = r"(?<![A-Za-z0-9_.])(?:token|secret)(?![A-Za-z0-9_])"
_KEY_NAME = (
    r"(?<![A-Za-z0-9])(?:(?:my|your|the|tenant|api|access|secret|app|auth|signing|master|encryption|租户|我的)\s*key|"
    r"(?:te|tenant|my|app|auth|signing|master|encryption|租户)[_-]key)(?![A-Za-z0-9_])"
)
_RULES = (
    ("private_key", re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)"),
        "whole"),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_./+=-]+"), "whole"),
    ("basic_auth", re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{10,}\b"), "whole"),
    ("known_secret_prefix", re.compile(
        r"(?<![A-Za-z0-9_/\\+=-])(?:(?:tevc_|tevt_)[A-Za-z0-9_-]{8,}|"
        r"(?:sk-(?:ant-)?|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|ASIA|AIza|glpat-|hf_|pypi-|dop_v1_|shpat_)"
        r"[A-Za-z0-9-]{8,}|npm_[A-Za-z0-9]{20,})(?![A-Za-z0-9_/\\+=-]|\.[A-Za-z0-9])"), "whole"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "whole"),
    ("secret_assignment", re.compile(
        r'''(?i)(["']?''' + _SECRET_NAME + r'''["']?[ \t]*(?:[:=：]|是|为)(?![=>])[ \t]*)('''
        + _SECRET_VALUE + r''')'''), "validated"),
    ("key_assignment", re.compile(
        r'''(?i)(["']?''' + _KEY_NAME + r'''["']?[ \t]*(?:[:=：]|是|为)(?![=>])[ \t]*)('''
        + _SECRET_VALUE + r''')'''), "validated"),
    ("bare_secret_assignment", re.compile(
        r'''(?i)(["']?''' + _BARE_SECRET_NAME + r'''["']?[ \t]*(?:是|为)[ \t]*)('''
        + _SECRET_VALUE + r''')'''), "validated"),
    ("chinese_secret", re.compile(
        r'''(?i)((?:API[ \t]*)?(?:密钥|秘钥|令牌|密码|口令|凭证|授权码)["']?[ \t]*(?:[:=：]|是|为)(?![=>])[ \t]*)('''
        + _SECRET_VALUE + r''')'''), "validated"),
    ("url_query_secret", re.compile(
        r'''(?i)([?&](?:token|secret|api_key|apikey|api-key|access_token|refresh_token|key|password|signature|sig)=)'''
        + r'''([^&\s#"']+)'''), "validated_url"),
    ("url_credentials", re.compile(r"(?<=://)[^/\s]+:[^/\s]+@"), "url"),
)
_RULE_NEEDLES = {
    "private_key": ("-----begin",),
    "bearer_token": ("bearer",),
    "basic_auth": ("basic",),
    "known_secret_prefix": (
        "tevc_", "tevt_", "sk-", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
        "github_pat_", "xoxb-", "xoxa-", "xoxp-", "xoxr-", "xoxs-", "akia",
        "asia", "aiza", "glpat-", "hf_", "npm_", "pypi-", "dop_v1_", "shpat_",
    ),
    "jwt": ("eyj",),
    "secret_assignment": (
        "api_key", "api-key", "apikey", "access_key", "access-key", "accesskey",
        "secret_key", "secret-key", "secretkey", "private_key", "private-key",
        "privatekey", "tenant_key", "tenant-key", "tenantkey", "te_key", "te-key",
        "tekey", "client_secret", "client-secret", "clientsecret", "api_secret",
        "api-secret", "apisecret", "api_token", "api-token", "apitoken",
        "access_token", "access-token", "accesstoken", "refresh_token",
        "refresh-token", "refreshtoken", "auth_token", "auth-token", "authtoken",
        "bearer_token", "bearer-token", "bearertoken", "session_token",
        "session-token", "sessiontoken", "id_token", "id-token", "idtoken",
        "client_token", "client-token", "clienttoken", "oauth_token", "oauth-token",
        "oauthtoken", "personal_token", "personal-token", "personaltoken",
        "password", "passwd", "credential", "authorization",
    ),
    "key_assignment": (
        "my key", "your key", "the key", "tenant key", "api key", "access key",
        "secret key", "租户 key", "我的 key", "我的key", "租户key", "_key", "-key",
    ),
    "bare_secret_assignment": ("token", "secret"),
    "chinese_secret": ("密钥", "秘钥", "令牌", "密码", "口令", "凭证", "授权码"),
    "url_query_secret": (
        "?token=", "&token=", "?secret=", "&secret=", "?api_key=", "&api_key=",
        "?apikey=", "&apikey=", "?api-key=", "&api-key=", "?access_token=",
        "&access_token=", "?refresh_token=", "&refresh_token=", "?key=", "&key=",
        "?password=", "&password=", "?signature=", "&signature=", "?sig=", "&sig=",
    ),
    "url_credentials": ("://",),
}
_PLACEHOLDER_VALUES = {
    "example", "demo", "test", "placeholder", "redacted", "none", "null", "true", "false",
    "undefined", "bearer", "basic", "token", "secret", "password", "api_key", "apikey",
    "raise", "return", "pass", "break", "continue", "import", "from", "class", "def",
    "async", "await", "yield", "lambda", "self", "this", "str", "int", "float", "bool",
    "bytes", "dict", "list", "set", "tuple", "any", "object", "optional", "string", "number",
    "unknown", "unset", "empty",
}


def _sensitive_value(raw, allow_word=False):
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'`":
        value = value[1:-1]
    if not value or value == "[redacted]" or value.startswith("[omitted"):
        return False
    if value.startswith("<") and value.endswith(">"):
        return False
    if value.lower() in _PLACEHOLDER_VALUES:
        return False
    if len(value) < 3 or any(ch.isspace() for ch in value):
        return False
    if any(ch in value for ch in "()[]{},\"'`\\<>"):
        return False
    if not allow_word and value.isalpha():
        return False
    if value.startswith("$") or value.startswith("os.") or value.startswith("env."):
        return False
    if "::" in value:
        return False
    return True


def _replace(pattern, mode, value):
    pieces, last, replaced = [], 0, 0
    for match in pattern.finditer(value):
        if mode in ("validated", "validated_url"):
            if match.lastindex and match.lastindex >= 2 and not _sensitive_value(
                match.group(2), allow_word=(mode == "validated_url")
            ):
                continue
        if mode == "url":
            replacement = "[redacted]@"
        else:
            replacement = (match.group(1) if pattern.groups else "") + "[redacted]"
        if replacement == match.group(0):
            continue
        pieces.append(value[last:match.start()])
        pieces.append(replacement)
        last = match.end()
        replaced += 1
    if not replaced:
        return value
    pieces.append(value[last:])
    return "".join(pieces)


def _redact_text(value):
    if not isinstance(value, str) or not value:
        return value
    lower = value.lower()
    for category, pattern, mode in _RULES:
        if not any(needle in lower for needle in _RULE_NEEDLES[category]):
            continue
        value = _replace(pattern, mode, value)
    return value


def clean(value, mode="text"):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False) if value is not None else ""
    if mode == "omit":
        return "[omitted by local capture policy]" if value else ""
    value = _redact_text(value)
    if len(value) > LIMIT_TEXT:
        value = value[:LIMIT_TEXT] + TRUNCATED_TEXT
    return value


def timestamp(value):
    try:
        if type(value) in (int, float):
            if value > 10_000_000_000:
                value /= 1000
            return datetime.fromtimestamp(value, timezone.utc).timestamp()
        actual = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return actual.timestamp() if actual.tzinfo is not None else 0
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return 0


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def obj(value):
    return value if isinstance(value, dict) else {}


def text_blocks(value):
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(p["text"] for p in value if isinstance(p, dict)
                         and p.get("type") in {"text", "Text", "input_text", "output_text"}
                         and isinstance(p.get("text"), str))
    return ""


def tool_result_content(value):
    """Keep text and structured results, not known native binary/media blocks."""
    if isinstance(value, list):
        blocks = [block for block in value if obj(block).get("type") not in {
            "image", "image_url", "input_image", "file", "attachment", "resource", "thinking", "reasoning",
        }]
        if all(isinstance(block, str) for block in blocks):
            return "\n".join(blocks)
        if all(obj(block).get("type") in {"text", "Text", "input_text", "output_text"} for block in blocks):
            return text_blocks(blocks)
        return blocks
    return value


@dataclass
class Turn:
    key: str
    start: float
    cwd: str = ""
    prompts: list = field(default_factory=list)
    response: str = ""
    calls: dict = field(default_factory=dict)
    results: dict = field(default_factory=dict)
    completed: float = 0
    paths: set = field(default_factory=set)
    models: list = field(default_factory=list)
    activations: list = field(default_factory=list)
    capture_source: str = ""
    children: list[AgentThread] = field(default_factory=list)
    delegations: list[dict] = field(default_factory=list)
    waiting_for_children: bool = False
    capture_gaps: list[str] = field(default_factory=list)
    skill_read_witnesses: dict[str, str] = field(default_factory=dict)
    evolution_opt_out: bool = False

    def observe_model(self, value):
        if isinstance(value, str) and value.strip() and value.strip() != "<synthetic>":
            name = clean(value.strip())
            if name not in self.models:
                self.models.append(name)

    def call(self, ident, name, arguments):
        if not isinstance(ident, str) or not ident or not isinstance(name, str) or not name:
            return
        self.calls[ident] = (name, arguments)

    def result(self, ident, content, error=False):
        if isinstance(ident, str) and ident:
            self.results[ident] = (content, error)


@dataclass
class AgentThread:
    identifier: str
    name: str
    parent_call_id: str
    turn: Turn


def source_records(path, *, runtime=None):
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise ClientError("Transcript is not a regular file")
        if runtime == "deepseek-harness" and path.suffix == ".zstd":
            from . import deepseek_storage

            data = deepseek_storage.read(path, MAX_SOURCE)
        else:
            with path.open("rb") as stream:
                data = stream.read(MAX_SOURCE + 1)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise ClientError("Cannot read runtime transcript") from exc
    if len(data) > MAX_SOURCE:
        raise ClientError("Transcript exceeds 64 MiB; import a bounded Session v2 export instead")
    if data.startswith(b"\x28\xb5\x2f\xfd"):
        raise ClientError("Compressed Harness transcript: export logical JSONL, or use Session v2 import")
    rows = []
    # Tail can still be getting appended. Invalid complete rows fail closed.
    for i, line in enumerate(data.splitlines(keepends=True), 1):
        try:
            value = json.loads(line) if line.strip() else None
        except (ValueError, UnicodeError) as exc:
            if not line.endswith(b"\n"):
                break
            raise ClientError(f"Unsupported or damaged transcript at line {i}") from exc
        if isinstance(value, dict):
            rows.append(value)
    return rows


def parse(path, runtime, native_id, *, scope_root=None):
    if runtime not in RUNTIMES:
        raise ClientError("Unknown runtime")
    if runtime == "doubao-work":
        from . import doubao_work

        return doubao_work.parse(path, native_id, exact=scope_root is not None)
    if runtime == "qwenwork":
        from .desktop_journals import parse as qwenwork

        return qwenwork(path, native_id)
    if runtime == "zcode":
        from .desktop_journals import parse_zcode

        return parse_zcode(path, native_id)
    records = source_records(path, runtime=runtime)
    if runtime == "antigravity":
        from . import antigravity

        if path.name not in antigravity.TRANSCRIPTS or not path.parent.parent.parent.name == native_id:
            raise ClientError("Select the Antigravity transcript.jsonl or transcript_full.jsonl for this conversation")
        return antigravity.parse(records)
    if runtime == "workbuddy":
        parsed = workbuddy(records, native_id, fallback_cwd=workbuddy_cwd(path))
    elif runtime == "trae":
        from . import trae_cli

        parsed = trae_cli.parse(records, native_id)
    else:
        if runtime == "qoder":
            from .qoder_capture import parse as parser
        else:
            parser = {"codex": codex, "claude-code": claude, "deepseek-harness": deepseek}.get(runtime)
        if not parser:
            from . import native_sessions

            return native_sessions.parse(path, records, runtime, native_id)
        parsed = parser(records, native_id)
    if scope_root and parsed:
        from .agent_threads import enrich

        return enrich(runtime, Path(path), records, native_id, parsed, root=scope_root)
    return parsed


def codex(rows, ident, *, parent=None):
    meta = next((obj(r.get("payload")) for r in rows if r.get("type") == "session_meta"), {})
    if meta.get("id") != ident:
        return []
    # Forks can contain an indistinguishable inherited prefix. Don't import it automatically.
    spawn = obj(obj(obj(meta.get("source")).get("subagent")).get("thread_spawn"))
    if meta.get("forked_from_id") or (parent is None and (meta.get("parent_thread_id") or spawn)):
        raise ClientError("Codex fork needs a selected Session v2 export")
    if parent is not None and (spawn.get("parent_thread_id") != parent or
                               meta.get("parent_thread_id", parent) != parent):
        return []
    turns, turn, cwd = [], None, meta.get("cwd", "")
    early_prompts = []
    for row in rows:
        p = obj(row.get("payload"))
        event, kind, time = row.get("type"), p.get("type"), timestamp(row.get("timestamp"))
        if event == "turn_context":
            cwd = p.get("cwd") or cwd
            if turn and p.get("turn_id") in (None, turn.key):
                if cwd:
                    turn.paths.add(cwd)
                turn.observe_model(p.get("model"))
        if event == "event_msg" and kind in {"task_started", "turn_started"}:
            key = p.get("turn_id")
            queued = [v for at, v in early_prompts if 0 <= time - at <= 10]
            turn = (Turn(key, timestamp(p.get("started_at")) or time, cwd, queued)
                    if isinstance(key, str) and key else None)
            early_prompts.clear()
        if not turn:
            if event == "event_msg" and kind == "user_message" and isinstance(p.get("message"), str):
                early_prompts.append((time, p["message"]))
            continue
        if event == "event_msg":
            if kind == "user_message" and isinstance(p.get("message"), str):
                if not turn.prompts or turn.prompts[-1] != p["message"]:
                    turn.prompts.append(p["message"])
            elif kind == "item_completed" and p.get("turn_id") == turn.key:
                item = obj(p.get("item"))
                if item.get("type") in {"UserMessage", "user_message"}:
                    message = text_blocks(item.get("content"))
                    if message and (not turn.prompts or turn.prompts[-1] != message):
                        turn.prompts.append(message)
                elif item.get("type") in {"AgentMessage", "agent_message"} and item.get("phase") == "final_answer":
                    turn.response = text_blocks(item.get("content")) or turn.response
            elif kind == "agent_message" and p.get("phase") in (None, "final_answer"):
                turn.response = p.get("message", "")
            elif kind in {"task_complete", "turn_complete"} and turn.key == p.get("turn_id"):
                turn.completed = timestamp(p.get("completed_at")) or time
                turn.response = p.get("last_agent_message") or turn.response
                if not p.get("error") and turn.completed:
                    turns.append(turn)
                turn = None
            elif kind == "turn_aborted":
                turn = None
        elif event == "response_item":
            if p.get("role") == "assistant":
                turn.observe_model(p.get("model"))
            if kind in {"function_call", "custom_tool_call"}:
                turn.call(p.get("call_id"), p.get("name"), p.get("arguments", p.get("input")))
            elif kind in {"function_call_output", "custom_tool_call_output"}:
                output = p.get("output")
                if isinstance(output, dict):
                    content = output.get("content", output.get("output"))
                    turn.result(p.get("call_id"), content, output.get("success") is False)
                else:
                    exit_code = (re.search(r"(?m)^Process exited with code (-?\d+)\s*$", output)
                                 if isinstance(output, str) else None)
                    turn.result(p.get("call_id"), output, bool(exit_code and int(exit_code.group(1))))
            elif kind == "message" and p.get("role") == "assistant" and p.get("phase") == "final_answer":
                turn.response = text_blocks(p.get("content")) or turn.response
            elif parent is not None and kind == "message" and p.get("role") == "user":
                details = obj(p.get("internal_chat_message_metadata_passthrough"))
                if details.get("turn_id") == turn.key and details.get("content_item_kinds") == ["user.text"]:
                    content = text_blocks(p.get("content"))
                    if content and (not turn.prompts or content != turn.prompts[-1]):
                        turn.prompts.append(content)
    return turns


def claude(rows, ident, *, require_results=True):
    turns, turn = [], None
    for row in rows:
        if row.get("sessionId") != ident or row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
            continue
        kind, msg, time = row.get("type"), obj(row.get("message")), timestamp(row.get("timestamp"))
        content = msg.get("content")
        if kind == "user" and isinstance(content, list) and any(
                obj(block).get("type") == "tool_result" for block in content):
            if turn:
                for block in content:
                    if obj(block).get("type") == "tool_result":
                        turn.result(block.get("tool_use_id"), tool_result_content(block.get("content")),
                                    block.get("is_error"))
        elif kind == "user" and (prompt := text_blocks(content)) and not prompt.lstrip().startswith((
                "<local-command-", "<command-", "<system-reminder>", "[Request interrupted")):
            if prompt.startswith("<task-notification>") and (row.get("turnOrigin") == "task_notification" or
                    obj(row.get("origin")).get("kind") == "task-notification"):
                turn = None  # A background result is not a new user request.
                continue
            key = row.get("uuid")
            turn = Turn(key, time, row.get("cwd", ""), [prompt]) if isinstance(key, str) and key else None
            if turn:
                turns.append(turn)
        elif kind == "assistant" and turn:
            if not row.get("isApiErrorMessage"):
                turn.observe_model(msg.get("model"))
            for block in content if isinstance(content, list) else ():
                if obj(block).get("type") == "tool_use":
                    turn.call(block.get("id"), block.get("name"), block.get("input"))
                    turn.completed = 0
            if answer := text_blocks(content):
                turn.response = answer
                if not any(obj(block).get("type") == "tool_use" for block in content if isinstance(content, list)):
                    # Stop/SessionEnd is the lifecycle confirmation; streaming rows may omit stop_reason.
                    if msg.get("stop_reason") not in {"tool_use", "pause_turn"} and not row.get("isApiErrorMessage"):
                        turn.completed = time
        if turn and isinstance(row.get("cwd"), str) and row["cwd"]:
            turn.paths.add(row["cwd"])
    return [t for t in turns if t.completed and (not require_results or set(t.calls) <= set(t.results))]


def harness_header(row):
    return obj(row.get("header")) or obj(obj(row.get("data")).get("header")) or row


def deepseek(rows, ident, *, parent=None):
    turns, turn = [], None
    header = harness_header(rows[0]) if rows else {}
    is_child = header.get("origin") == "subagent" and bool(header.get("delegationDepth"))
    if ((header.get("id") or header.get("sessionId")) != ident or
            (parent is None and (is_child or header.get("delegationDepth") or header.get("origin") == "subagent")) or
            (parent is not None and (not is_child or header.get("parentSession") != parent))):
        return []
    inherited = max((r.get("seq", -1) for r in rows if r.get("type") == "session/end-seed"
                     and obj(r.get("data")).get("inherited") is True), default=-1)
    cwd, model, last_call = header.get("cwd", ""), None, None
    pending_activations = []
    for row in rows:
        kind, d, seq = row.get("type"), obj(row.get("data")), row.get("seq")
        if not isinstance(seq, int) or seq <= inherited:
            continue
        time = timestamp(row.get("time"))
        if (kind in {"working-directory/change", "working-directory/changed", "cwd/change", "cwd/changed"}
                and isinstance(d.get("cwd"), str)):
            cwd = d["cwd"]
            if turn:
                turn.paths.add(cwd)
        if kind == "turn/start":
            turn = Turn(str(seq), time, cwd)
            last_call = None
            turn.activations.extend(pending_activations)
            pending_activations.clear()
        if kind == "request/context" and isinstance(d.get("model"), str):
            model = d["model"]
        if kind == "user/message":
            source = obj((obj(d.get("message")) or d).get("source"))
            if source.get("kind") == "skill-invocation" and isinstance(source.get("name"), str):
                (turn.activations if turn else pending_activations).append((f"event-{seq}", source["name"]))
        if not turn:
            continue
        if kind == "user/message":
            message = obj(d.get("message")) or d
            raw_source = message.get("source")
            source = obj(raw_source).get("kind", obj(raw_source).get("type", raw_source))
            if source in (None, "human", "user", "prompt", "inbox", "input", "direct"):
                turn.prompts.append(text_blocks(message.get("content")))
            elif parent is not None and source == "agent-message" and obj(raw_source).get("senderSessionId") == parent:
                # The native subagent wrapper contains metadata and tool instructions;
                # the requested text comes from the verified parent spawn call instead.
                continue
        elif kind == "assistant/message" and not d.get("interrupted"):
            message = obj(d.get("message")) or d
            turn.observe_model(message.get("model") or model)
            turn.response = text_blocks(message.get("content")) or turn.response
        elif kind == "tool/call":
            turn.call(d.get("callId"), d.get("name"), d.get("arguments"))
            last_call = d.get("callId") if d.get("name") == "subagent" else None
        elif kind == "subagent/catalog" and last_call and isinstance(d.get("childId"), str):
            turn.delegations.append({"id": d["childId"], "call": last_call, "name": d.get("name"),
                                     "created": d.get("childCreatedAt")})
            last_call = None
        elif kind == "tool/result":
            m = obj(d.get("message")) or d
            turn.result(m.get("callId") or m.get("toolCallId"), tool_result_content(m.get("content")), m.get("isError"))
            tool_cwd = obj(d.get("meta")).get("cwd")
            if isinstance(tool_cwd, str) and Path(tool_cwd).is_absolute():
                turn.paths.add(tool_cwd)
        elif kind == "turn/end":
            reason = obj(d.get("reason")).get("kind", d.get("reason"))
            if reason in {"complete", "completed", "success", "done", "stop"} and time:
                turn.completed = time
                turns.append(turn)
            turn = None
    return turns


_WORKBUDDY_USER_QUERY = re.compile(r"<user_query>(.*?)</user_query>", re.DOTALL)


def _workbuddy_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            text = block.get("text")
            if not isinstance(text, str) and isinstance(block.get("data"), dict):
                text = block["data"].get("text")
            if isinstance(text, str) and text:
                parts.append(text)
        return "\n".join(parts)
    if isinstance(content, dict):
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return ""


def workbuddy_cwd(path):
    """Recover the working directory from transcript rows or the Claude-style project slug."""
    try:
        with Path(path).open("rb") as stream:
            for _ in range(20):
                line = stream.readline(64 * 1024)
                if not line:
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                for item in (row, obj(row.get("item")), obj(row.get("payload"))):
                    cwd = item.get("cwd")
                    if isinstance(cwd, str) and cwd:
                        return cwd
    except OSError:
        pass
    slug = Path(path).parent.name
    if slug:
        candidate = "/" + slug.lstrip("-").replace("-", "/")
        if Path(candidate).exists():
            return candidate
    return ""


def _workbuddy_complete(turn):
    return bool(turn and turn.response and turn.completed and set(turn.calls) <= set(turn.results))


def workbuddy(rows, ident, *, fallback_cwd=""):
    """Parse WorkBuddy/CodeBuddy JSONL items (OpenAI Agents SDK style, one file per session)."""
    items = []
    for row in rows or []:
        row = obj(row)
        if not row:
            continue
        if row.get("sessionId") not in (None, ident) or row.get("session_id") not in (None, ident):
            return []
        items.append(obj(row.get("item")) or obj(row.get("payload")) or row)
    turns, turn = [], None
    for item in items:
        kind = str(item.get("type") or "").strip().lower()
        if kind in {"reasoning", "file-history-snapshot", "compaction"}:
            continue
        at = timestamp(item.get("timestamp") or item.get("createdAt") or item.get("time") or item.get("ts"))
        cwd = str(item.get("cwd") or fallback_cwd or "")
        role = str(item.get("role") or "").strip().lower()
        provider = obj(item.get("providerData"))
        if kind in {"message", "user", "assistant"}:
            text = _workbuddy_text(item.get("content") if "content" in item else item.get("text"))
            if role == "user" or kind == "user":
                if text.strip():
                    match = _WORKBUDDY_USER_QUERY.search(text)
                    if match:
                        text = match.group(1)
                    if _workbuddy_complete(turn):
                        turns.append(turn)
                    key = item.get("id") or item.get("uuid")
                    turn = Turn(str(key) if isinstance(key, (str, int)) else str(len(turns) + 1),
                                at, cwd, [text.strip()])
            elif turn and (role == "assistant" or kind == "assistant"):
                if item.get("status") in {"incomplete", "cancelled", "error"} or provider.get("error"):
                    turn.response, turn.completed = "", 0
                elif text.strip():
                    turn.response, turn.completed = text.strip(), at
        elif kind in {"function_call", "tool_call", "tool_use"}:
            if turn:
                turn.call(item.get("call_id") or item.get("callId") or item.get("tool_call_id") or item.get("id"),
                          item.get("name") or item.get("tool_name"),
                          item.get("arguments") if item.get("arguments") is not None else item.get("input"))
                turn.response, turn.completed = "", 0
        elif kind in {"function_call_result", "tool_result", "tool_call_result"}:
            if turn:
                output = item.get("output")
                if output is None:
                    output = item.get("content")
                if output is None:
                    output = item.get("result")
                if isinstance(output, dict) and (body := _workbuddy_text(output)):
                    output = body
                turn.result(item.get("call_id") or item.get("callId") or item.get("tool_call_id") or item.get("id"),
                            tool_result_content(output), bool(item.get("is_error") or item.get("error") or
                                         item.get("status") in {"incomplete", "failed", "error"}))
        elif turn and kind == "acp-terminal-state":
            if item.get("stopReason") != "end_turn":
                turn.response, turn.completed = "", 0
            elif at and turn.response:
                turn.completed = at
        if turn and cwd and not turn.cwd:
            turn.cwd = cwd
        if turn and cwd:
            turn.paths.add(cwd)
        if turn and role != "user" and item.get("status") not in {"incomplete", "error"}:
            turn.observe_model(provider.get("model") or provider.get("requestModelId"))
    return [*turns, turn] if _workbuddy_complete(turn) else turns


def project_turns(turns, root, since):
    return [t for t in turns if t.start and t.start >= since and t.completed >= t.start
            and any(t.prompts) and t.response and t.cwd
            and all(Path(p).is_absolute() and Path(p).resolve().is_relative_to(root) for p in {t.cwd, *t.paths})]


def adapt_turn(turn, num, mode, known, *, injected=None, catalog=(), legacy_refs=False):
    calls, results, refs, files = [], [], [], []
    file_events = None if legacy_refs else getattr(known, "file_events", None)

    def observe(name, args, result, event_id):
        found = known(turn, name, args, result)
        observed = [found] if isinstance(found, dict) else list(found or [])
        if file_events and event_id in turn.calls and 0 < len(clean(event_id)) <= 512:
            for receipt in file_events(turn, name, args, result, observed):
                receipt = {**receipt, "event_id": clean(event_id)}
                if receipt in files:
                    continue
                if not add_receipt(files, receipt):
                    break
                if receipt["action"] != "search" and receipt["kind"] != "entry" and receipt.get("version"):
                    observed.append({**receipt, "source": "tool-path"})
        for ref in observed:
            entry = {"name": ref["name"], "used": True, "source": ref.get("source", "tool-path"),
                     "event_id": clean(event_id)}
            if ref.get("skill_id"):
                entry["skill_id"] = ref["skill_id"]
                if "source" in ref:
                    # Null means use was observed but the actual version was not pinned.
                    entry["version"] = ref.get("version")
            if legacy_refs and entry["name"] in {ref["name"] for ref in refs}:
                refs[:] = [ref for ref in refs if ref["name"] != entry["name"]]
            if entry not in refs:
                refs.append(entry)

    for call_id, (name, args) in turn.calls.items():
        calls.append({"id": clean(call_id), "type": "function", "function": {
            "name": clean(name), "arguments": clean(args, mode)}})
        if call_id not in turn.results:
            continue
        result, error = turn.results[call_id]
        results.append({"tool_call_id": clean(call_id), "tool_name": clean(name),
                        "content": clean(result, mode), "has_error": bool(error)})
        if not error:
            observe(name, args, turn.skill_read_witnesses.get(call_id, result), call_id)
    for event_id, name, *details in turn.activations:
        if details:
            path, body = details
            observe("activate_skill", {"name": name, "path": path}, body, event_id)
        else:
            observe("skill", {"name": name}, NATIVE_SKILL_ACTIVATION, event_id)
    result = {"turn_num": num, "timestamp": iso(turn.start), "prompt_text": clean("\n".join(turn.prompts)),
              "response_text": clean(turn.response), "tool_calls": calls, "tool_results": results}
    if turn.models:
        result["models"] = turn.models
    unpaired = sum(ident not in turn.results for ident in turn.calls)
    gaps = list(dict.fromkeys(turn.capture_gaps))
    if not legacy_refs and (any(c["function"]["arguments"].endswith(TRUNCATED_TEXT) for c in calls) or
                            any(r["content"].endswith(TRUNCATED_TEXT) for r in results)):
        gaps.append("tool-content-truncated")
    if turn.capture_source or gaps or (unpaired and not legacy_refs):
        partial = turn.capture_source == "skill-report" or unpaired or gaps
        result["capture"] = {"source": turn.capture_source or "native-trajectory",
                             "status": "partial" if partial else "native", "unpaired_tool_calls": unpaired}
        if gaps:
            result["capture"]["gaps"] = list(dict.fromkeys(gaps))
    if files:
        result["skill_file_events"] = files
    if refs:
        result["used_skills"] = list(dict.fromkeys(ref["name"] for ref in refs))
    if catalog or refs:
        result["skill_refs"] = [*refs, *({**ref, "source": "configured", "used": False} for ref in catalog)]
    names = list(dict.fromkeys([
        *(str(name).strip() for name in injected or [] if str(name or "").strip()),
        *(ref["name"] for ref in catalog),
    ]))
    if names:
        result["injected_skills"] = names
    return result


def envelope(runtime, ident, user, turns, *, known=lambda *args: None, tool_content="text", legacy=False,
             injected=None, catalog=None, legacy_refs=False, fit_tool_text=False, eligible=None):
    if not turns:
        raise ClientError("No completed user/assistant turns in the selected range")
    refs, observed, configured, agents = {}, {}, {}, {}

    def lookup(*args):
        ref = known(*args)
        if isinstance(ref, dict):  # Existing callers and pinned pre-upgrade batches.
            current = refs.setdefault(ref["name"], ref.copy())
            if current.get("version") != ref.get("version"):
                current.pop("version", None)
        return ref

    lookup.file_events = getattr(known, "file_events", None)
    source = fingerprint(runtime, ident)
    rows = []
    for n, turn in enumerate(turns, 1):
        extra = (injected(turn) if callable(injected)
                 else injected[n - 1] if isinstance(injected, (list, tuple)) and n - 1 < len(injected) else None)
        available = catalog(turn) if catalog else []
        for ref in available:
            configured[(ref["skill_id"], ref.get("version"))] = ref
        row = adapt_turn(turn, n, tool_content, lookup, injected=extra, catalog=available, legacy_refs=legacy_refs)
        if turn.evolution_opt_out or (eligible is not None and not eligible(turn)):
            row["evolution_eligible"] = False
        if not legacy_refs:
            for ref in pinned_skill_refs(row):
                observed[(ref["skill_id"], ref["version"])] = ref
        if turn.children and not legacy:
            from .agent_threads import wire_threads

            row["agent_threads"] = wire_threads(source, turn, tool_content, known, catalog, agents)
        rows.append(row)
    doc = {
        "schema_version": "teamevolver.agent-session.v2", "protocol_version": "2.0",
        "session_id": "te-client-" + fingerprint(user, source, turns[0].key),
        "business_time": iso(turns[0].start), "runtime": {"type": runtime},
        "runtime_context": {"user_id": user, "client_source_id": source},
        "turns": rows,
    }
    if refs or observed or configured or agents:
        fixed = {**configured, **observed}
        doc["runtime"]["agent_graph"] = {"entry_agent_id": "main", "agents": {
            "main": {"name": runtime, "skills": [*fixed.values(), *(
                ref for ref in refs.values() if (ref["skill_id"], ref.get("version")) not in fixed)]}, **agents}}
    if not legacy:
        for row, turn in zip(doc["turns"], turns):
            row["client_turn_id"] = fingerprint(source, turn.key)
        if fit_tool_text:
            doc["session_id"] += ":" + source + ":" + ("0" * 64)  # Reserve the eventual wire ID size.
            try:
                check_size(doc)
            except PayloadTooLarge:
                from .agent_threads import trim_tool_text

                trim_tool_text(doc)
            doc["session_id"] = doc["session_id"][:-64] + fingerprint(doc["turns"])
        else:
            doc["session_id"] += ":" + source + ":" + fingerprint(doc["turns"])
    return check_size(doc)


def pinned_skill_refs(row):
    return [{k: ref[k] for k in ("name", "skill_id", "version")} for ref in row.get("skill_refs", [])
            if ref.get("used") and ref.get("skill_id") and ref.get("version")]


class PayloadTooLarge(ClientError):
    pass


def check_size(doc):
    if len(json.dumps(doc, ensure_ascii=False, allow_nan=False).encode()) > MAX_PAYLOAD:
        raise PayloadTooLarge("TE Session exceeds the client limit; choose a smaller evidence range")
    return doc


def import_envelope(raw, user, tool_content, *, known=None, project=None, injected=None, catalog=None,
                    native_turn_ids=False, capture_source="", eligible=None):
    """Accept the portable v2 format with an explicit projection, never opaque raw attachments."""
    raw = obj(raw)
    runtime = obj(raw.get("runtime")).get("type")
    ident = raw.get("session_id")
    start = timestamp(raw.get("business_time"))
    if (raw.get("schema_version") != "teamevolver.agent-session.v2" or raw.get("protocol_version") != "2.0"
            or not isinstance(runtime, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,48}", runtime)
            or runtime == "managed-agents" or not isinstance(ident, str) or not 1 <= len(ident) <= 4096
            or not start or not isinstance(raw.get("turns"), list)):
        raise ClientError("Import requires Session v2, an external Session ID, runtime type, and business_time")
    turns = []
    for i, row in enumerate(raw["turns"], 1):
        row = obj(row)
        prompt, answer = row.get("prompt_text"), row.get("response_text")
        if not isinstance(prompt, str) or not prompt.strip() or not isinstance(answer, str) or not answer.strip():
            raise ClientError(f"Import turn {i} needs observed prompt_text and response_text")
        if "evolution_eligible" in row and type(row["evolution_eligible"]) is not bool:
            raise ClientError(f"Import turn {i} needs a boolean evolution_eligible")
        started = timestamp(row.get("timestamp")) or start
        key = row.get("_native_turn_id") if native_turn_ids else None
        turn = Turn(key or fingerprint(started, prompt, answer), started, prompts=[prompt], response=answer,
                    completed=started, capture_source=capture_source,
                    evolution_opt_out=row.get("evolution_eligible") is False)
        models = row.get("models", [])
        if not isinstance(models, list) or any(not isinstance(m, str) or not m.strip() for m in models):
            raise ClientError(f"Import turn {i} needs a list of observed model names")
        for name in models:
            turn.observe_model(name)
        if project:
            turn.cwd = project
            turn.paths.add(project)
        if any(not isinstance(row.get(k, []), list) for k in ("tool_calls", "tool_results")):
            raise ClientError(f"Import turn {i} has an invalid tool list")
        for call in row.get("tool_calls") or []:
            call = obj(call)
            function = obj(call.get("function"))
            turn.call(call.get("id"), function.get("name"), function.get("arguments"))
        for result in row.get("tool_results") or []:
            result = obj(result)
            if isinstance(result.get("tool_call_id"), str) and result["tool_call_id"] in turn.calls:
                turn.result(result.get("tool_call_id"), result.get("content"),
                            result.get("has_error", result.get("is_error")))
        turns.append(turn)
    return envelope(runtime, ident, user, turns, known=known or (lambda *args: None), tool_content=tool_content,
                    injected=injected, catalog=catalog, eligible=eligible)
