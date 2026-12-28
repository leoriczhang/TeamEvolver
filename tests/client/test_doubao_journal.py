import json
import os
import struct
import time
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import normalize_session_envelope
from teamevolver.client import capture
from teamevolver.client import doubao_journal as wal
from teamevolver.client import doubao_work as dw
from teamevolver.client.http import ApiError
from teamevolver.client.local import atomic_json, profile_key, read_json, set_runtime_capture_scope
from teamevolver.client.transcripts import iso
from tests.support.client import write_jsonl


def _field(data):
    value, size = bytearray(), len(data)
    while size >= 128:
        value.append((size & 127) | 128)
        size >>= 7
    value.append(size)
    return bytes(value) + data


def _batch(key, content, *, count=1):
    return struct.pack("<QI", 1, count) + b"\x01" + _field(key) + _field(content)


def _record(data, kind=1):
    return struct.pack("<IHB", wal._masked_crc(kind, data), len(data), kind) + data


def _log(batch):
    width = 32 * 1024 - 7
    parts = [batch[index:index + width] for index in range(0, len(batch), width)]
    if len(parts) == 1:
        return _record(batch)
    return b"".join(_record(part, 2 if not i else 4 if i == len(parts) - 1 else 3)
                    for i, part in enumerate(parts))


def _task(tmp_path, ident="chat"):
    workspace = tmp_path / "Default/.doubaowork/agent_mode/workspace"
    system = workspace / f".sessions/{ident}/agents/m_agent/system"
    system.mkdir(parents=True)
    db = workspace.parents[2] / "saman_shell_db_storage"
    db.mkdir(exist_ok=True)
    return workspace, system / "trajectory.jsonl", db / "000009.log"


def _packet(path, work, project, ident, run, after, index, rows, **meta):
    key = f"append_workspace_trajectory_memory_{run}_{index}"
    operation = {"type": "write_file", "mode": "append", "sequence": int(after * 1e9),
                 "path": path.relative_to(work).as_posix(), "content": "\n".join(map(json.dumps, rows)) + "\n"}
    return {"body": {"cmd_call": {"name": "local.workspace.apply", "type": 6003, "id": key, "agent_meta": {
        "conversation_id": ident, "agent_type": "main_agent", "agent_workspace": str(work),
        "project_directory": str(project), "agent_id": run, "unique_key": run, "msg_id": f"{run}:message:{index}",
        **meta}, "input": json.dumps({"request_id": key, "workspace": {
            "session_id": ident, "agent_id": "m_agent", "root": str(work)}, "operations": [operation]})}}}


def _write(path, packets):
    path.write_bytes(_log(_batch(wal._KEY, json.dumps({"queue": {"packets": packets}}).encode())))


def _rows(label, answer, *, tool=False):
    output = [{"role": "user", "content": label}]
    if tool:
        output.extend([{"role": "assistant", "tool_calls": [
            {"id": "read", "function": {"name": "Read", "arguments": {"file_path": "check.txt"}}},
            {"id": "missing", "function": {"name": "Read", "arguments": {"file_path": "missing.txt"}}}]},
            {"role": "tool", "tool_call_id": "read", "content": "observed"},
            {"role": "tool", "tool_call_id": "missing", "content": "File does not exist. Note: test fixture"}])
    return [*output, {"role": "assistant", "content": answer}]


def test_wal_fragments_crc_exact_key_and_partial_batch():
    # Independent CRC32C vector: the record type byte is ASCII '1'.
    assert wal._masked_crc(ord("1"), b"23456789") == 0xC78AB0E5
    value = b"a" * 75_000
    good = _log(_batch(wal._KEY, value))
    assert list(map(bytes, wal._transport(good))) == [value]
    corrupted = bytearray(good)
    corrupted[32 * 1024 + 10] ^= 1
    assert not list(wal._transport(corrupted))
    assert not list(wal._transport(good[:-1]))
    assert not list(wal._transport(_log(_batch(wal._KEY, b"x", count=2))))
    assert not list(wal._transport(_log(_batch(wal._KEY + b"-other", value))))


def test_native_scopes_and_repeated_prompt_have_distinct_assignments(tmp_path):
    workspace, source, log = _task(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    start = time.time() - 60
    label = "Repeated request"
    assignments = f"## [{iso(start)}] 需求\n{label}\n## [{iso(start + 20)}] 需求\n{label}\n"
    source.with_name("assignment.md").write_text(assignments)
    write_jsonl(source, _rows(label, "Second"))
    rows = _rows(label, "First", tool=True)
    args = (source, workspace, project, "chat")
    tombstone = _packet(*args, "foreign", start + 6, 0, _rows(label, "FOREIGN"), agent_type="child_agent")
    outside = _packet(*args, "foreign", start + 8, 1, _rows(label, "FOREIGN"), conversation_id="other")
    delayed = _packet(*args, "one", start + 22, 3, [{"role": "assistant", "content": "STALE OTHER TURN"}])
    first = [_packet(*args, "one", start + 1, 0, rows[:1]), _packet(*args, "one", start + 2, 1, rows[1:])]
    second = _packet(*args, "two", start + 21, 0, _rows(label, "Second"))
    _write(log, [second, *first, first[-1], tombstone, outside, delayed])
    turns = dw.parse(source, "chat")
    assert [(turn.prompts[0], turn.response) for turn in turns] == [(label, "First"), (label, "Second")]
    assert len({t.key for t in turns}) == 2
    assert turns[0].completed == start + 2
    assert turns[0].results["missing"][1] and not turns[0].results["read"][1]
    assert not dw.parse(source, "other")
    # Conflicting project metadata cannot authorize a native Session.
    outsider = tmp_path / "other"
    outsider.mkdir()
    _write(log, [*first, _packet(source, workspace, outsider, "chat", "two", start + 21, 0, _rows(label, "Second"))])
    assert not wal.Journal(workspace).project("chat")


def test_live_packet_pins_before_network_attempt_and_survives_source_rotation(tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_CLIENT_HOME", str(tmp_path / "te"))
    workspace, source, log = _task(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    base = profile_key("test")
    config = {"url": "http://127.0.0.1:52110", "user_id": "alice", "tenant": "alpha", "runtimes": ["doubao-work"],
              "features": {"capture": {"mode": "auto"}}, "transcript_roots": {"doubao-work": str(workspace)}}
    atomic_json(base / "config.json", config)
    set_runtime_capture_scope("test", "doubao-work", scope="project", project=project)
    start = time.time() + 1
    source.with_name("assignment.md").write_text(f"## [{iso(start - 90)}] 需求\nHistory\n"
                                                   f"## [{iso(start)}] 需求\nRequest\n")
    write_jsonl(source, _rows("History", "Ignore"))
    rows = _rows("Request", "Observed answer", tool=True)
    args = (source, workspace, project, "chat", "run")
    _write(log, [_packet(*args, start + 1, 0, rows[:-1])])
    os.utime(source, (start + 1, start + 1))
    api = Mock()
    api.request.side_effect = ApiError(0, None)
    assert capture.drain("test", api, now=start + 3) == {}
    assert not list((base / "capture-inbox").glob("*.json"))
    _write(log, [_packet(*args, start + 1, 0, rows[:-1]), _packet(*args, start + 2, 1, rows[-1:])])

    def fail(*args, **kwargs):
        packet, = [read_json(p)["packet"] for p in (base / "capture-inbox").glob("*.json")]
        assert packet["payload"] == kwargs["body"]
        raise ApiError(0, None)

    api.request.side_effect = fail
    assert capture.drain("test", api, now=start + 4).get("TE_UNREACHABLE") == 1
    packet, = [read_json(p)["packet"] for p in (base / "capture-inbox").glob("*.json")]
    doc = normalize_session_envelope(packet["payload"])
    assert [turn["prompt_text"] for turn in doc["turns"]] == ["Request"]
    accepted = api.request.call_args.kwargs["body"]
    log.unlink()
    source.unlink()
    lost_receipt = Mock()
    lost_receipt.request.return_value = (202, {}, {})
    assert capture.drain("test", lost_receipt, now=start + 7) == {"receipt_unconfirmed": 1}
    assert lost_receipt.request.call_args.kwargs["body"] == accepted
    online = Mock()
    online.request.return_value = (202, {}, {"ingestion_id": "received"})
    assert capture.drain("test", online, now=start + 8) == {"sent": 1}
    assert online.request.call_args.kwargs["body"] == accepted
    assert capture.drain("test", online, now=start + 9) == {}
    online.request.assert_called_once()


def test_disk_only_latest_is_not_fast_tracked_without_native_completion(tmp_path):
    workspace, source, log = _task(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    start = time.time() - 5
    source.with_name("assignment.md").write_text(f"## [{iso(start)}] 需求\nRequest\n")
    rows = _rows("Request", "Answer")
    write_jsonl(source, rows)
    packet = _packet(source, workspace, project, "chat", "run", start + 1, 0, rows[:1])
    _write(log, [packet])
    turn, = dw.parse(source, "chat")
    assert turn.capture_gaps == [dw.COMPLETION_UNCONFIRMED]
    meta = {**packet["body"]["cmd_call"]["agent_meta"], "status_attempt_at_ms": {"1": int((start + 2) * 1000)}}
    _write(log, [packet, {"body": {"agent_finished": {"type": 6004, "status": 1, "agent_meta": meta}}}])
    completed, = dw.parse(source, "chat")
    assert completed.key == turn.key and not completed.capture_gaps


@pytest.mark.parametrize("variant", [
    "exact", "batch", "foreign-run", "no-dispatch", "ambiguous", "late", "stale", "no-anchor",
])
def test_standalone_uses_exact_local_dispatch_completion_when_wal_rotates(tmp_path, variant):
    workspace, source, transport = _task(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    start = time.time() - 9
    source.with_name("assignment.md").write_text(f"## [{iso(start)}] 需求\nRequest\n")
    observed = _rows("Request", "Answer", tool=True)
    write_jsonl(source, observed)
    args = source, workspace, project, "chat", "run"
    # The transport log still proves the project and original prompt, but its
    # final assistant append and the explicit finished packet are missing.
    _write(transport, [_packet(*args, start + 1, 0, observed[:-1] if variant != "no-anchor" else [])])
    f = workspace.parents[3] / "sdk_storage/log/saman_frontend_2026.1228.0.log"
    f.parent.mkdir(parents=True)
    fields = {"conversation_id": "chat", "agent_type": "main_agent",
              "agent_id": "other" if variant == "foreign-run" else "run"}
    finish_delay = {"late": 92000, "stale": .5}.get(variant, 3)
    events = [
        ("command_received", {**fields, "seq": "4", "command": 6004, "status": 1}),
        ("dispatch_emit", {**fields, "seq": "4", "command": 6004, "stage": "emit", "status": "dispatched",
                           "plugin_ids": '["agent-finished"]', "packet_count": 1, "batch_packet_count": 1}),
        ("fetch_miss", {**fields, "finished_seq": "4", "stage": "watch_removed", "reason": "finished_and_drained",
                        "client_time_ms": int((start + finish_delay) * 1000)}),
    ]
    if variant == "no-dispatch":
        events.pop(1)
    if variant == "batch":
        events[1][1].update(seq="3", calls=json.dumps([{**fields, "seq": "4"}]))
    if variant == "ambiguous":
        events.append((events[-1][0], {**events[-1][1], "client_time_ms": int((start + 4) * 1000)}))
    f.write_text("".join(f'[neotix]  "Event: multi_env_{kind} '
                        + json.dumps(event, separators=(",", ":")) + '", source: ws (0)\n' for kind, event in events))
    first = wal.Journal(workspace)
    assert first.project("chat") == str(project)
    assert not first.finished
    turn, = dw.parse(source, "chat", journal=first, exact=True)
    assert set(turn.calls) == set(turn.results) == {"read", "missing"}
    if variant in {"exact", "batch"}:
        assert not turn.capture_gaps
        assert abs(turn.completed - start - 3) < .002
    else:
        assert turn.capture_gaps == [dw.COMPLETION_UNCONFIRMED]
