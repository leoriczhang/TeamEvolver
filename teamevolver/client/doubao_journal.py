"""Project a Doubao desktop task's own workspace operations from the local WAL.

This reads immutable log bytes directly. Opening LevelDB itself would take the
app's lock; interpreting its latest key/value would lose the retired packets.
"""

import json
import re
import stat
import struct
from itertools import islice
from pathlib import Path

from .transcripts import obj

_BLOCK = 32 * 1024
_FILE_LIMIT = 32 * 1024 * 1024
_READ_LIMIT = 64 * 1024 * 1024
_KEY = b"agent:multi_env:transport:v1"
_LOG = re.compile(r"[0-9]+\.log\Z")
_SESSION = re.compile(r"[A-Za-z0-9._-]{1,160}\Z")
_CRC_TABLE = []
for initial in range(256):
    crc = initial
    for _ in range(8):
        crc = (crc >> 1) ^ (0x82F63B78 if crc & 1 else 0)
    _CRC_TABLE.append(crc)


def _masked_crc(record_type, data):
    crc = _CRC_TABLE[(0xFFFFFFFF ^ record_type) & 255] ^ 0xFFFFFF
    for byte in data:
        crc = _CRC_TABLE[(crc ^ byte) & 255] ^ (crc >> 8)
    crc ^= 0xFFFFFFFF
    return (((crc >> 15) | (crc << 17)) + 0xA282EAD8) & 0xFFFFFFFF


def _records(data):
    """Read complete LevelDB log records, including records spanning 32 KiB blocks."""
    fragment = None
    pos = 0
    while pos + 7 <= len(data):
        end = min(((pos // _BLOCK) + 1) * _BLOCK, len(data))
        if pos + 7 > end:
            pos = end
            continue
        checksum, size, kind = struct.unpack_from("<IHB", data, pos)
        pos += 7
        if size == kind == 0 or pos + size > end:
            fragment, pos = None, end
            continue
        part = memoryview(data)[pos:pos + size]
        pos += size
        if _masked_crc(kind, part) != checksum:
            fragment = None
            continue
        if kind == 1:
            fragment = None
            yield part
        elif kind == 2:
            fragment = bytearray(part)
        elif kind in (3, 4) and fragment is not None:
            fragment.extend(part)
            if kind == 4:
                yield memoryview(fragment)
                fragment = None
        else:
            fragment = None


def _slice(data, index):
    size = 0
    for shift in range(0, 35, 7):
        value = data[index]
        index += 1
        size |= (value & 0x7F) << shift
        if value < 0x80:
            end = index + size
            if end > len(data):
                raise ValueError("Truncated LevelDB batch")
            return data[index:end], end
    raise ValueError("Invalid LevelDB value length")


def writes(data):
    """Yield only operations from complete, CRC-checked LevelDB write batches."""
    for batch in _records(data):
        if len(batch) < 12:
            continue
        _, count = struct.unpack_from("<QI", batch)
        if count > 10_000:
            continue
        index = 12
        updates = []
        try:
            for _ in range(count):
                kind = batch[index]
                key, index = _slice(batch, index + 1)
                if kind == 0:
                    updates.append((key, None))
                    continue
                if kind != 1:
                    raise ValueError("Unsupported batch operation")
                value, index = _slice(batch, index)
                updates.append((key, value))
        except (ValueError, IndexError):
            continue
        if index == len(batch):
            yield from updates


def _transport(data):
    for key, value in writes(data):
        if key == _KEY and value is not None:
            yield value


def is_standalone(workspace):
    return tuple(workspace.parts[-3:]) == (".doubaowork", "agent_mode", "workspace")


class Journal:
    @staticmethod
    def _logs(workspace):
        if not is_standalone(workspace) or len(workspace.parents) < 3:
            return []
        db = workspace.parents[2] / "saman_shell_db_storage"
        if db.is_symlink() or not db.is_dir():
            return []
        return sorted((path for path in islice(db.iterdir(), 4096) if _LOG.fullmatch(path.name)), reverse=True)[:24]

    @classmethod
    def stamp(cls, workspace):
        result = []
        for path in cls._logs(workspace):
            try:
                st = path.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                    result.append([path.name, st.st_size, st.st_mtime_ns])
            except OSError:
                continue
        return result

    @classmethod
    def completion_stamp(cls, workspace):
        from . import doubao_completion

        return doubao_completion.stamp(workspace) if is_standalone(workspace) else []

    def __init__(self, workspace):
        self.workspace = Path(workspace).resolve()
        self.records = {}
        self.finished = {}
        self._local_finished = None
        total = 0
        for path in self._logs(workspace):
            try:
                if path.is_symlink() or not path.is_file():
                    continue
                st = path.stat()
                if st.st_nlink != 1 or st.st_size > _FILE_LIMIT or total + st.st_size > _READ_LIMIT:
                    continue
                with path.open("rb") as stream:
                    data = stream.read(st.st_size)
            except OSError:
                continue
            total += len(data)
            for value in _transport(data):
                self._put(value)

    def _put(self, value):
        try:
            doc = obj(json.loads(bytes(value)))
        except (ValueError, UnicodeError):
            return
        packets = obj(doc.get("queue")).get("packets")
        for packet in packets if isinstance(packets, list) else ():
            body = obj(obj(packet).get("body"))
            finished = obj(body.get("agent_finished"))
            if finished.get("type") == 6004 and type(finished.get("status")) is int and finished["status"] == 1:
                meta = obj(finished.get("agent_meta"))
                if self._belongs(meta):
                    ident, run = meta["conversation_id"], self._run(meta)
                    at = obj(meta.get("status_attempt_at_ms")).get("1")
                    if run and type(at) is int and at > 0:
                        ends = self.finished.setdefault(ident, {})
                        ends[run] = min(ends.get(run, at), at)
            call = obj(body.get("cmd_call"))
            meta = obj(call.get("agent_meta"))
            ident, call_id = meta.get("conversation_id"), call.get("id")
            if (not self._belongs(meta) or not isinstance(call_id, str)
                    or call.get("name") != "local.workspace.apply" or call.get("type") != 6003):
                continue
            records = self.records.setdefault(ident, {})
            if (call_id in records or len(records) < 12_000) and isinstance(call.get("input"), str):
                data = meta.get("project_directory"), call["input"], self._run(meta)
                if call_id in records and records[call_id] != data:
                    records[call_id] = (None, "", None)
                else:
                    records.setdefault(call_id, data)

    def completion(self, ident, *, local=False):
        from . import doubao_completion

        native = self.finished.get(ident, {})
        if not local or not self.records.get(ident) or not is_standalone(self.workspace):
            return native
        if self._local_finished is None:
            self._local_finished = doubao_completion.finished(self.workspace, set(self.records))
        return {**self._local_finished.get(ident, {}), **native}

    def _belongs(self, meta):
        return (meta.get("agent_type") == "main_agent" and meta.get("agent_workspace") == str(self.workspace)
                and isinstance(ident := meta.get("conversation_id"), str) and bool(_SESSION.fullmatch(ident)))

    @staticmethod
    def _run(meta):
        run = meta.get("agent_id")
        if (isinstance(run, str) and run and run == meta.get("unique_key")
                and isinstance(msg := meta.get("msg_id"), str) and msg.startswith(run + ":")):
            return run
        return None

    def project(self, ident):
        directories = {cwd for cwd, _, _ in self.records.get(ident, {}).values()
                       if isinstance(cwd, str) and Path(cwd).is_absolute()}
        if len(directories) != 1:
            return ""
        cwd = Path(next(iter(directories)))
        return str(cwd.resolve()) if cwd.is_dir() else ""

    def entries(self, ident, path):
        """Return native app writes in their explicit trajectory sequence, not transport order."""
        if not self.records.get(ident) or not path.is_relative_to(self.workspace):
            return []
        native = path.relative_to(self.workspace).as_posix()
        writes = {}
        for key, (_, encoded, run) in self.records.get(ident, {}).items():
            if not run or not key.startswith("append_workspace_trajectory_memory_"):
                continue
            try:
                data = obj(json.loads(encoded))
                scope = obj(data.get("workspace"))
                ops = data.get("operations")
                if (data.get("request_id") != key or scope != {"root": str(self.workspace), "session_id": ident,
                        "agent_id": path.parents[1].name} or not isinstance(ops, list)):
                    continue
                for operation in ops:
                    op = obj(operation)
                    value, seq = op.get("content"), op.get("sequence")
                    if (op.get("type") != "write_file" or op.get("path") != native or op.get("mode") != "append"
                            or not isinstance(value, str) or type(seq) is not int or seq <= 0):
                        continue
                    update = (run, value)
                    if seq in writes and writes[seq] != update:
                        return []  # No safe ordering for a conflicting native operation.
                    writes[seq] = update
            except (ValueError, TypeError):
                continue
        result = []
        for seq in sorted(writes):
            run, content = writes[seq]
            for line in content.splitlines():
                try:
                    if (row := obj(json.loads(line))).get("role") in {"user", "assistant", "tool"}:
                        result.append((seq, run, row))
                except ValueError:
                    continue
        return result
