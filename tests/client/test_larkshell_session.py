import struct
import time
from os import utime
from unittest.mock import Mock

import pytest

from session_ingestion.push.protocol import normalize_session_envelope
from teamevolver.client import capture, doubao_journal, doubao_work, larkshell_session, leveldb_table
from teamevolver.client.http import ApiError
from teamevolver.client.local import atomic_json, authorize_project, profile_key, read_json, set_runtime_capture_scope
from teamevolver.client.transcripts import iso
from tests.support.client import write_jsonl


def _uint(value):
    return bytes([(value & 127) + 128]) + _uint(value >> 7) if value >= 128 else bytes([value])


def _clone(doc):
    if isinstance(doc, str):
        raw = doc.encode('utf-8')
        return b'S' + _uint(len(raw)) + raw
    if type(doc) is bool:
        return b'T' if doc else b'F'
    if type(doc) is int and 0 <= doc < 2**32:
        return b'U' + _uint(doc)
    if type(doc) in (int, float):
        return b'N' + struct.pack('<d', doc)
    if isinstance(doc, list):
        return b'A' + _uint(len(doc)) + b''.join(map(_clone, doc)) + b'$\x00' + _uint(len(doc))
    if isinstance(doc, dict):
        return (b'o' + b''.join(_clone(k) + _clone(v) for k, v in doc.items()) + b'{' + _uint(len(doc)))
    raise TypeError


def _packet(workspace, ident, project, *, key_name='fixture', other_agent=None, with_reply=None):
    request = {'client_meta': {'conversation_id': ident}, 'option': {'general_task_param': {
        'runtime_type': 2,
        'client_option': {'workspace': str(project), 'agent_workspace': {
            'agent_workspace': str(other_agent or workspace)}},
        'agent_task_param': {'runtime_type': 2, 'workspace': str(project)},
    }}}
    task = {'sessionId': key_name, 'requestQuery': {'syncTask': request}}
    if with_reply:
        sent_at, prompt, answer, reply_id = with_reply
        def block(text):
            return {'block_type': 10000, 'is_finish': True, 'content': {'text_block': {'text': text}}}
        request['option']['create_time_ms'] = int(sent_at) * 1000
        request['messages'] = [{'local_message_id': 'local-1', 'content_block': [block(prompt)]}]
        message = {'sessionId': key_name, 'conversationId': ident, 'contentStatus': 2}
        task['sentMessages'] = {'out': {**message, 'extra': {'conversation_id': ident, 'local_message_id': 'local-1',
                                                           'message_id': 'out'}}}
        task['receivedMessages'] = {'in': {**message, 'extra': {'conversation_id': ident, 'stage': 1, 'status': 4,
                                    'reply_id': reply_id, 'create_time': int((sent_at + 1) * 1000),
                                    'content_blocks_v2': {'text-1': block(answer)}}}}
    record = {'state': {'mainTaskDataMap': {key_name: task}, 'subTaskDataMap': {}}, 'version': 0}
    return b'\x01\xff\x15\xfe' + bytes(12) + b'\xff\x0f' + _clone(record)


def _key(key_suffix='default-chat-im-protocol-store'):
    label = ('im-sdk:user:fixture:' + key_suffix).encode('utf-16-be')
    return b'\x00\x01\x01\x01\x01' + _uint(len(label) // 2) + label


def _record(value, *, key_suffix='default-chat-im-protocol-store'):
    key = _key(key_suffix)
    body = struct.pack('<QI', 1, 1) + b'\x01' + _uint(len(key)) + key + _uint(len(value)) + value
    return struct.pack('<IHB', doubao_journal._masked_crc(1, body), len(body), 1) + body


def _table(value, *, compressed=True):
    """A single Chromium data block and its index, using valid SSTable framing."""
    def entry(key, value):
        return b'\x00' + _uint(len(key)) + _uint(len(value)) + key + value + struct.pack('<II', 0, 1)

    def frame(data, compress=False):
        if compress:
            tag = bytes([244]) + (len(data) - 1).to_bytes(2, 'little')
            data = _uint(len(data)) + tag + data
        mode = int(compress)
        return data + struct.pack('<BI', mode, doubao_journal._masked_crc(data[0], data[1:] + bytes([mode])))

    data = frame(entry(_key() + struct.pack('<Q', 257), value), compressed)
    index = frame(entry(b'z', _uint(0) + _uint(len(data) - 5)))
    footer = b'\x00\x01' + _uint(len(data)) + _uint(len(index) - 5)
    return data + index + footer.ljust(40, b'\0') + bytes.fromhex('57fb808b247547db')


@pytest.fixture
def lark_task(tmp_path, monkeypatch):
    monkeypatch.setenv('TEAMEVOLVER_CLIENT_HOME', str(tmp_path / 'client'))
    user = tmp_path / 'LarkShell/aha/users/one'
    workspace = user / 'doubao/.doubao/agent_mode/workspace'
    ident = '38462363327798530'
    system = workspace / f'.sessions/{ident}/agents/m_fixture/system'
    system.mkdir(parents=True)
    db = user / 'profile_explorer/IndexedDB/ahalet_doubao-chat_0.indexeddb.leveldb'
    db.mkdir(parents=True)
    project = tmp_path / '工作区'
    project.mkdir()
    return workspace, system, db, ident, project


def _configure(workspace, project):
    cfg = {'url': 'http://localhost:52110', 'user_id': 'alice', 'tenant': 'alpha', 'runtimes': ['doubao-work'],
           'features': {'capture': {'mode': 'auto'}}, 'transcript_roots': {'doubao-work': str(workspace)}}
    atomic_json(profile_key('fixture') / 'config.json', cfg)
    set_runtime_capture_scope('fixture', 'doubao-work', scope='project', project=project)


@pytest.mark.parametrize('revoke', [False, True])
def test_exact_larkshell_live_request_projects_the_turns_and_does_not_resend(lark_task, revoke):
    workspace, system, db, ident, project = lark_task
    _configure(workspace, project)
    now = time.time() + 1
    (system / 'assignment.md').write_text(f'## [{iso(now)}] 需求\nRepeated\n'
                                          f'## [{iso(now + 1)}] 需求\nRepeated\n')
    write_jsonl(system / 'trajectory.jsonl', [
        {'role': 'user', 'content': 'Repeated'},
        {'role': 'assistant', 'tool_calls': [{'id': 'read-1', 'type': 'function', 'function': {
            'name': 'Read', 'arguments': {'file_path': 'check.txt'}}}]},
        {'role': 'tool', 'tool_call_id': 'read-1', 'content': 'fixture'},
        {'role': 'assistant', 'content': 'First response'},
        {'role': 'user', 'content': 'Repeated'},
        {'role': 'assistant', 'content': 'Second response'},
    ])
    utime(system / 'trajectory.jsonl', (now, now))
    (db / '000100.log').write_bytes(_record(_packet(workspace, ident, project)))
    api = Mock()
    api.request.return_value = (202, {}, {'ingestion_id': 'received'})
    assert capture.drain('fixture', api, now=now + 4) == {'waiting': 2}
    api.request.assert_not_called()
    # The app can compact the project binding and rewrite the transcript in
    # the gap between discovery and a successful network attempt.
    (db / '000100.log').unlink()
    (system / 'trajectory.jsonl').unlink()
    if revoke:
        authorize_project('fixture', project, False, runtime='doubao-work')
        assert capture.drain('fixture', api, now=now + 5) == {'disabled': 2}
        api.request.assert_not_called()
        return
    late = now + capture.QUIET_SECONDS + 10
    assert capture.drain('fixture', api, now=late) == {'sent': 2}
    actual = [normalize_session_envelope(c.kwargs['body'])['turns'][0] for c in api.request.call_args_list]
    actual.sort(key=lambda t: t['response_text'])
    assert [t['response_text'] for t in actual] == ['First response', 'Second response']
    assert len({t['client_turn_id'] for t in actual}) == 2
    assert actual[0]['tool_calls'][0]['id'] == actual[0]['tool_results'][0]['tool_call_id'] == 'read-1'
    assert capture.drain('fixture', api, now=late + 1) == {}
    assert api.request.call_count == 2


@pytest.mark.parametrize('rotate_before_final', [False, True])
def test_edited_draft_waits_for_new_reply_and_retry_keeps_first_sent_bytes(lark_task, rotate_before_final):
    workspace, system, db, ident, project = lark_task
    _configure(workspace, project)
    start = time.time() + 1
    assignment = system / 'assignment.md'
    assignment.write_text(f'## [{iso(start)}] 需求\nRequest\n')
    (db / '000100.log').write_bytes(_record(_packet(workspace, ident, project)))
    trajectory = system / 'trajectory.jsonl'
    text = [{'role': 'user', 'content': 'Request'}, {'role': 'assistant', 'content': 'Intermediate'}]
    tool = [{'role': 'assistant', 'tool_calls': [{'id': 'r', 'function': {
        'name': 'Read', 'arguments': {'file_path': 'check.txt'}}}]},
        {'role': 'tool', 'tool_call_id': 'r', 'content': 'Observed'}]

    def write(rows, at):
        write_jsonl(trajectory, rows)
        utime(trajectory, (at, at))

    base = profile_key('fixture')
    api = Mock()
    write(text, start)
    assert capture.drain('fixture', api, now=start + 3) == {'waiting': 1}
    marker, = (base / 'capture-inbox').glob('*.json')
    assert read_json(marker)['packet']['payload']['turns'][0]['response_text'] == 'Intermediate'
    # More tools arrived after the apparent final text. The old settle
    # window has elapsed, but no final response may be sent yet.
    after_first_window = start + capture.QUIET_SECONDS + 5
    write([*text, *tool], after_first_window - 3)
    assert capture.drain('fixture', api, now=after_first_window) == {'waiting': 1}
    api.request.assert_not_called()
    if rotate_before_final:
        trajectory.unlink()
        assignment.unlink()
        assert capture.drain('fixture', api, now=after_first_window + capture.QUIET_SECONDS) == {'waiting': 1}
        api.request.assert_not_called()
        return
    write([*text, *tool, {'role': 'assistant', 'content': 'Final'}], after_first_window)
    assert capture.drain('fixture', api, now=after_first_window + 3) == {'waiting': 1}
    prepared = read_json(marker)['packet']['payload']
    turn, = prepared['turns']
    assert turn['response_text'] == 'Final' and turn['tool_results'][0]['tool_call_id'] == 'r'
    send_at = after_first_window + capture.QUIET_SECONDS + 4
    api.request.side_effect = ApiError(0, None)
    assert capture.drain('fixture', api, now=send_at) == {'TE_UNREACHABLE': 1, 'queued': 1}
    assert api.request.call_args.kwargs['body'] == prepared
    pending, = (base / 'capture-pending').glob('*.json')
    assert read_json(pending)['payload'] == prepared
    write([*text, *tool, {'role': 'assistant', 'content': 'Changed after attempt'}], send_at + 1)
    api.request.side_effect = None
    api.request.return_value = (202, {}, {'ingestion_id': 'confirmed'})
    assert capture.drain('fixture', api, now=send_at + 4) == {'sent': 1}
    assert api.request.call_args.kwargs['body'] == prepared
    assert capture.drain('fixture', api, now=send_at + 5) == {}
    assert api.request.call_count == 2


def test_only_exact_valid_local_protocol_records_can_bind(lark_task):
    workspace, system, db, ident, project = lark_task
    candidate = db / '000100.log'
    packet = _packet(workspace, ident, project)
    candidate.write_bytes(_record(packet, key_suffix='other-store') + _record(packet)[:-1])
    assert not list(larkshell_session.project_bindings(db, workspace, {ident}))
    candidate.write_bytes(_record(_packet(workspace, ident, project, other_agent=workspace.parent)) +
                          _record(_packet(workspace, 'different', project)))
    assert doubao_work.resolve_cwd(system.parents[2], workspace, exact=True) == ''
    candidate.write_bytes(_record(packet) + _record(_packet(workspace, ident, project.parent)))
    assert doubao_work.resolve_cwd(system.parents[2], workspace, exact=True) == ''
    candidate.write_bytes(_record(packet))
    assert list(larkshell_session.project_bindings(db, workspace, {ident})) == [(ident, str(project))]
    assert doubao_work.resolve_cwd(system.parents[2], workspace, exact=True) == str(project)


def test_compacted_reply_restores_only_missing_terminal_text_and_preserves_native_tools(lark_task):
    workspace, system, db, ident, project = lark_task
    _configure(workspace, project)
    start = time.time() + 1
    assignment = system / 'assignment.md'
    assignment.write_text(f'## [{iso(start)}] 需求\nRead contract\n'
                          f'## [{iso(start + 10)}] 需求\nContinue\n')
    trajectory = system / 'trajectory.jsonl'
    write_jsonl(trajectory, [
        {'role': 'user', 'content': 'Read contract'},
        {'role': 'assistant', 'tool_calls': [{'id': 'native-read', 'function': {
            'name': 'Read', 'arguments': {'file_path': 'check.txt'}}}]},
        {'role': 'tool', 'tool_call_id': 'native-read', 'content': 'Fixture observed'},
        {'role': 'user', 'content': 'Continue'},
        {'role': 'assistant', 'content': 'Second response'},
    ])
    utime(trajectory, (start + 12, start + 12))
    table = db / '000101.ldb'
    good = _table(_packet(workspace, ident, project, with_reply=(start, 'Read contract', 'Exact answer', 'out')))
    corrupted = bytearray(good)
    corrupted[15] ^= 1
    assert not list(leveldb_table.values(bytes(corrupted), larkshell_session._protocol_key))
    table.write_bytes(_table(_packet(workspace, ident, project, with_reply=(start, 'Read contract', 'Wrong', 'else'))))
    api = Mock()
    api.request.return_value = (202, {}, {'ingestion_id': 'accepted'})
    assert capture.drain('fixture', api, quiet=0, now=start + 14) == {'sent': 1}
    turn, = api.request.call_args.kwargs['body']['turns']
    assert turn['prompt_text'] == 'Continue'
    table.write_bytes(good)  # Only the protocol store advanced; the transcript is unchanged.
    assert capture.drain('fixture', api, quiet=0, now=start + 17) == {'sent': 1}
    turn, = api.request.call_args.kwargs['body']['turns']
    assert turn['response_text'] == 'Exact answer' and turn['capture']['status'] == 'native'
    assert turn['tool_calls'][0]['id'] == turn['tool_results'][0]['tool_call_id'] == 'native-read'
    assert capture.drain('fixture', api, quiet=0, now=start + 19) == {}
    assert api.request.call_count == 2


def test_raw_snappy_repeated_copies_and_bounds():
    assert leveldb_table._snappy(b'\x0a\x04ab\x11\x02') == b'ababababab'
    for broken in (b'\x01\x00', b'\x02\x01\x00', b'\x01\x04ab'):
        with pytest.raises(ValueError):
            leveldb_table._snappy(broken)
