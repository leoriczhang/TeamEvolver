"""Resolve a LarkShell task's project from its exact local IndexedDB request.

Use only the local chat protocol store's CRC-checked writes. Do not load the
browser database, read other origins, or infer association from nearby strings.
"""

import re
import stat
import struct
from itertools import islice

from .doubao_journal import writes
from .leveldb_table import values
from .transcripts import obj, timestamp

_SOURCE = re.compile(r"[0-9]+\.(?:log|ldb)\Z")
_SESSION = re.compile(r"[a-zA-Z0-9._-]{1,160}\Z")
_STORE_PREFIX = "im-sdk:user:".encode("utf-16-be")
_STORE_SUFFIX = ":default-chat-im-protocol-store".encode("utf-16-be")
_LIMIT = 24 * 1024 * 1024


class _Clone:
    """Bounded reader for the JSON-like subset of V8 structured clone v15."""

    def __init__(self, data):
        self.data = data
        self.offset = 0
        self.refs = []
        self.budget = 100_000

    def read(self, count):
        end = self.offset + count
        if end > len(self.data):
            raise ValueError("Truncated clone")
        data = self.data[self.offset:end]
        self.offset = end
        return data

    def uint(self):
        result = 0
        for shift in range(0, 35, 7):
            byte = self.read(1)[0]
            result |= (byte & 127) << shift
            if byte < 128 and result < 2**32:
                return result
        raise ValueError("Invalid clone integer")

    def tag(self):
        while (tag := bytes(self.read(1))) == b"\x00":
            pass
        return tag

    def value(self, depth=0, tag=None):
        self.budget -= 1
        if depth > 64 or self.budget < 0:
            raise ValueError("Clone complexity limit")
        tag = tag if tag is not None else self.tag()
        if tag in (b"_", b"0", b"-"):
            return None
        if tag in (b"F", b"T"):
            return tag == b"T"
        if tag in (b"I", b"U"):
            number = self.uint()
            return (number >> 1) ^ -(number & 1) if tag == b"I" else number
        if tag in (b"N", b"D"):
            number, = struct.unpack("<d", self.read(8))
            if tag == b"D":
                self.refs.append(number)
            return number
        if tag in (b'"', b"S", b"c"):
            encoding = {b'"': "latin-1", b"S": "utf-8", b"c": "utf-16-le"}[tag]
            return bytes(self.read(self.uint())).decode(encoding)
        if tag == b"^":
            return self.refs[self.uint()]
        if tag not in (b"o", b"A", b"a"):
            raise ValueError("Unsupported clone tag")
        length = self.uint() if tag != b"o" else 0
        if length > self.budget:
            raise ValueError("Clone array limit")
        result = [] if tag == b"A" else {}
        self.refs.append(result)
        if tag == b"A":
            result.extend(self.value(depth + 1) for _ in range(length))
        closing = {b"A": b"$", b"a": b"@", b"o": b"{"}[tag]
        count = 0
        while (field := self.tag()) != closing:
            key = self.value(depth + 1, field)
            if type(key) not in (str, int):
                raise ValueError("Invalid clone property")
            value = self.value(depth + 1)
            if isinstance(result, dict):
                if str(key) in result:
                    raise ValueError("Duplicate clone property")
                result[str(key)] = value
            count += 1
        if self.uint() != count or tag != b"o" and self.uint() != length:
            raise ValueError("Invalid clone length")
        return result


def _decode(data):
    reader = _Clone(data)
    reader.uint()  # IndexedDB record version.
    if reader.read(3) != b"\xff\x15\xfe":
        return {}
    trailer_at, trailer_size = struct.unpack(">QI", reader.read(12))
    start = reader.offset
    if trailer_at:
        if trailer_at < 2 or start + trailer_at + trailer_size != len(data):
            return {}
        reader.data = data[:start + trailer_at]
    elif trailer_size:
        return {}
    if reader.read(2) != b"\xff\x0f":
        return {}
    result = reader.value()
    return obj(result) if reader.offset == len(reader.data) else {}


def _local_requests(record, workspace, wanted):
    state = obj(obj(record).get("state"))
    for key, task in obj(state.get("mainTaskDataMap")).items():
        task = obj(task)
        if task.get("sessionId") != key:
            continue
        request = obj(obj(task.get("requestQuery")).get("syncTask"))
        ident = obj(request.get("client_meta")).get("conversation_id")
        if not isinstance(ident, str) or not _SESSION.fullmatch(ident) or wanted is not None and ident not in wanted:
            continue
        params = obj(obj(request.get("option")).get("general_task_param"))
        client, agent = obj(params.get("client_option")), obj(params.get("agent_task_param"))
        cwd = client.get("workspace")
        if (params.get("runtime_type") == agent.get("runtime_type") == 2
                and obj(client.get("agent_workspace")).get("agent_workspace") == str(workspace)
                and isinstance(cwd, str) and cwd.startswith("/") and len(cwd) <= 4096
                and "\x00" not in cwd and cwd == agent.get("workspace")):
            yield ident, cwd, task, request


def _protocol_key(key):
    # IndexedDB data key: db/store/index IDs, then a typed UTF-16 string key.
    if len(key) > 512 or bytes(key[:5]) != b"\x00\x01\x01\x01\x01":
        return False
    reader = _Clone(key[5:])
    try:
        text = bytes(reader.read(2 * reader.uint()))
    except ValueError:
        return False
    return reader.offset == len(reader.data) and text.startswith(_STORE_PREFIX) and text.endswith(_STORE_SUFFIX)


def storage_stamp(workspace):
    if len(workspace.parents) < 4:
        return []
    rows = []
    for path in _sources(directory_for(workspace)):
        try:
            st = path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                rows.append([path.name, st.st_ino, st.st_size, st.st_mtime_ns])
        except OSError:
            continue
    return rows


def _sources(directory):
    try:
        if directory.is_symlink() or not directory.is_dir():
            return []
        return sorted((p for p in islice(directory.iterdir(), 256) if _SOURCE.fullmatch(p.name)), reverse=True)[:8]
    except OSError:
        return []


def _records(directory, wanted):
    needles = None if wanted is None else tuple(ident.encode() for ident in wanted)
    total = 0
    for path in _sources(directory):
        try:
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size + total > _LIMIT:
                continue
            with path.open("rb") as stream:
                data = stream.read(st.st_size)
        except OSError:
            continue
        total += len(data)
        table = path.suffix == ".ldb"
        if not table and needles is not None and not any(ident in data for ident in needles):
            continue
        for key, value in values(data, _protocol_key) if table else writes(data):
            if value is None or len(value) > _LIMIT or not _protocol_key(key):
                continue
            blob = bytes(value)
            if needles is not None and not any(ident in blob for ident in needles):
                continue
            try:
                record = _decode(blob)
            except (ValueError, IndexError, struct.error):
                continue
            yield record


def directory_for(workspace):
    return workspace.parents[3] / "profile_explorer/IndexedDB/ahalet_doubao-chat_0.indexeddb.leveldb"


def project_bindings(directory, workspace, wanted=None):
    """Return explicit project bindings from local requests, including compacted writes."""
    for record in _records(directory, wanted):
        for ident, cwd, _, _ in _local_requests(record, workspace, wanted):
            yield ident, cwd


def _visible_blocks(blocks):
    if isinstance(blocks, dict):
        blocks = list(blocks.values())
    if not isinstance(blocks, list):
        return []
    return [view for view in blocks if obj(view).get("block_type") == 10000 and not view.get("parent_id")]


def _texts(blocks):
    return "\n".join(text.strip() for view in _visible_blocks(blocks)
                     if isinstance(text := obj(obj(view.get("content")).get("text_block")).get("text"), str)
                     and text.strip())


def completed_replies(directory, workspace, ident, cwd):
    """Yield only final answers with an exact original user/assistant message edge."""
    wanted = {ident}
    for record in _records(directory, wanted):
        for _, project, task, request in _local_requests(record, workspace, wanted):
            if project != cwd:
                continue
            replies, sent = obj(task.get("receivedMessages")), obj(task.get("sentMessages"))
            if len(replies) != 1 or len(sent) != 1:
                continue
            reply, user = obj(next(iter(replies.values()))), obj(next(iter(sent.values())))
            out, inp = obj(reply.get("extra")), obj(user.get("extra"))
            local_id, message_id = inp.get("local_message_id"), inp.get("message_id")
            if (not isinstance(local_id, str) or not local_id or not isinstance(message_id, str) or not message_id
                    or out.get("reply_id") != message_id or reply.get("contentStatus") != 2
                    or out.get("stage") != 1 or out.get("status") != 4 or out.get("is_regen")
                    or any(m.get("conversationId") != ident or m.get("sessionId") != task["sessionId"]
                           for m in (reply, user))):
                continue
            messages = request.get("messages")
            if not isinstance(messages, list) or len(messages) != 1 or not isinstance(messages[0], dict):
                continue
            original, = messages
            if original.get("local_message_id") != local_id:
                continue
            start_ms = obj(request.get("option")).get("create_time_ms")
            start = timestamp(start_ms)
            completed = timestamp(out.get("create_time"))
            prompt = _texts(original.get("content_block"))
            answer = _texts(out.get("content_blocks_v2"))
            if (prompt and answer and start and completed >= start
                    and out.get("conversation_id") == inp.get("conversation_id") == ident
                    and all(block.get("is_finish") is True for block in _visible_blocks(out.get("content_blocks_v2")))):
                yield message_id, start, completed, prompt, answer
