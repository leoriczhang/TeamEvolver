"""Offline MA research reconciliation and source checks."""
import json

import pytest

from team_skills.evolution.research_events import inspect_turn, parse_findings

MARKER = "TE_RESEARCH_TURN_f11a"
URL = "https://site.example.org/demo"
QUOTE = "Introduce an observable change before describing the underlying architecture."
USER = {"id": "turn", "type": "user.message", "content": [{"type": "text", "text": f"{MARKER}\nCompare examples."}]}
IDLE = {"type": "session.status_idle", "stop_reason": {"type": "end_turn"}}
ITEM = {"title": "Guide", "url": URL, "kind": "reference", "quote": QUOTE, "methodology_id": "lead",
        "topic": "演示设计", "procedure": "先给出可见变化", "comparison": "对照旧版与新版的开场",
        "limit": "仅适合前后可比的产品", "test": "第一次浏览后能否复述变化"}
CALL = {"type": "agent.tool_use", "id": "call-1", "name": "web_fetch", "input": {"url": URL}}
RESULT = {"type": "agent.tool_result", "id": "result-1", "tool_use_id": "call-1",
          "content": [{"type": "text", "text": QUOTE}]}
CONTENT = json.dumps({"findings": [ITEM]}, ensure_ascii=False)
MESSAGE = {"type": "agent.message", "content": [{"type": "text", "text": CONTENT}]}


def completed(*events, body=CONTENT):
    return inspect_turn([USER, *events, {"type": "agent.message", "content": body}, IDLE], "idle", MARKER)


def parse(obs, **options):
    return parse_findings(obs, **{"allowed_methods": {"lead"}, "sources": ["references"],
                                  "urls": [URL], "deep": False, **options})


def test_wait_for_marker_and_never_consume_another_turn():
    past = [{**USER, "id": "previous", "content": MARKER + "_old"}, CALL, RESULT, MESSAGE, IDLE]
    assert inspect_turn(past, "idle", MARKER)["status"] == "pending"
    assert inspect_turn(past + [USER], "idle", MARKER)["status"] == "running"
    assert inspect_turn(past + [USER, MESSAGE, IDLE], "running", MARKER)["content"] == ""
    assert not parse(inspect_turn(past + [USER, MESSAGE, IDLE], "idle", MARKER))
    for event in [{**USER, "id": "duplicate"}, {"type": "user.message", "content": "Different user"}]:
        assert inspect_turn([USER, MESSAGE, IDLE, event], "idle", MARKER)["status"] == "conflict"


@pytest.mark.parametrize(("events", "status", "expected"), [
    ([], "terminated", "terminated"),
    ([{"type": "session.error", "error": {"code": "not_supported"}}], "idle", "terminated"),
    ([{"type": "session.status_terminated"}], "idle", "terminated"),
    ([{**IDLE, "stop_reason": {"type": "requires_action"}}], "idle", "terminated"),
    ([{**IDLE, "stop_reason": {"type": "retries_exhausted"}}], "", "terminated"),
    ([IDLE], "running", "running"),
    ([IDLE], "", "idle"),
    ([], "", "running"),
    ([], "idle", "idle"),
    ([{"type": "session.thread_status_idle", "session_thread_id": "child"}], "", "running"),
])
def test_terminal_boundaries(events, status, expected):
    observed = inspect_turn([USER, CALL, RESULT, MESSAGE, *events], status, MARKER)
    assert observed["status"] == expected
    assert bool(parse(observed)) == (expected == "idle")


def test_only_last_root_report_is_used_and_delayed_processed_event_deduplicates():
    history = [{"type": "session.thread_status_running", "session_thread_id": "main"},
               {**USER, "content": ""}, {**USER, "session_thread_id": "main"},
               {"type": "agent.message", "content": "Starting…"},
               CALL, RESULT, {**MESSAGE, "session_thread_id": "main"},
               {"type": "event_delta", "content": "Ignore"},
               {**USER, "id": "child", "session_thread_id": "sub"},
               {"type": "agent.message", "session_thread_id": "sub", "content": "Not final."}, IDLE]
    obs = inspect_turn(history, "idle", MARKER)
    assert obs["content"] == CONTENT and obs["tool_names"] == ["web_fetch"]
    finding, = parse(obs)
    assert all(finding[k] == v for k, v in ITEM.items())
    assert finding["retrieved_at"]


def test_findings_from_written_artifact_are_local_to_this_turn_and_never_read_from_disk():
    path = "/mnt/session/outputs/report.json"
    write = {"type": "agent.tool_use", "id": "write", "name": "Write",
             "input": {"file_path": path, "content": CONTENT}}
    assert parse(completed(CALL, RESULT, write, body="已写入 " + path))
    assert not parse(completed(CALL, RESULT, write, body='{"findings":[]}'))
    assert not parse(completed(CALL, RESULT, {**write, "input": {"file_path": path}}, body=path))
    assert not parse(completed(CALL, RESULT, {**write, "input": {"file_path": "/tmp/report.json", "content": CONTENT}},
                               body=path))
    failed = {**RESULT, "id": "write-out", "tool_use_id": "write", "is_error": True}
    assert not parse(completed(CALL, RESULT, write, failed, body=path))


@pytest.mark.parametrize("pair", [
    (),
    (CALL,),
    (RESULT,),
    (RESULT, CALL),
    (CALL, {**RESULT, "is_error": True}),
    (CALL, {**RESULT, "tool_use_id": "different"}),
    (CALL, {**RESULT, "content": "not the quote"}),
    (CALL, {**RESULT, "content": "HTTP 403 Fetch rejected " + QUOTE}),
    (CALL, {**RESULT, "content": json.dumps({"error": "denied", "summary": QUOTE})}),
    (CALL, {**RESULT, "content": json.dumps({"url": "https://other.example.com", "summary": QUOTE})}),
    (CALL, {**RESULT, "session_thread_id": "child"}),
    (CALL, RESULT, {**RESULT, "id": "second-result"}),
    ({**CALL, "name": "write"}, RESULT),
    ({**CALL, "name": "echo"}, RESULT),
    ({**CALL, "input": {"url": URL + "/other"}}, RESULT),
])
def test_unguarded_or_failed_tool_text_cannot_prove_a_claim(pair):
    assert not parse(completed(*pair))


def test_native_and_mcp_use_ids_and_large_fetch_prefix():
    call = {**CALL, "type": "agent.mcp_tool_use", "mcp_tool_use_id": "distinct", "name": "mcp__web__fetch"}
    result = {"type": "agent.mcp_tool_result", "mcp_tool_use_id": "distinct", "content": QUOTE + "x" * 100000}
    assert parse(completed(call, result))
    assert not parse(completed(call, {**result, "content": "x" * 100000 + QUOTE}))
    assert not parse(completed(call, {**result, "type": "agent.tool_result"}))


def test_search_result_url_and_quote_must_belong_to_same_hit():
    call = {**CALL, "name": "web_search", "input": {"query": "design example"}}
    other = "https://unrelated.example.com/article"
    opts = {"body": json.dumps({"findings": [{**ITEM, "kind": "web"}]})}
    rows = [{"url": other, "snippet": QUOTE}, {"url": URL, "snippet": "Other text."}]
    result = {**RESULT, "content": json.dumps({"results": rows})}
    assert not parse(completed(call, result, **opts), sources=["web"])
    assert not parse(completed(call, {**result, "content": other + "\n" + QUOTE + "\n" + URL}, **opts), sources=["web"])
    rows[1]["snippet"] = QUOTE
    assert parse(completed(call, {**result, "content": json.dumps({"results": rows})}, **opts), sources=["web"])


def test_visual_observations_automatically_use_matched_link_and_media_evidence():
    item = {**ITEM, "kind": "visual", "quote": "The large heading stands out from a mostly white background."}
    body = json.dumps({"findings": [item]})
    assert not parse(completed(CALL, RESULT, body=body))
    obs = completed(CALL, {**RESULT, "content": [{"type": "image", "source": {"type": "base64", "data": "AA=="}}]},
                    body=body)
    assert not parse(obs, urls=[])
    assert parse(obs)[0]["quote"] == item["quote"]


@pytest.mark.parametrize("changes", [
    {"kind": "web"}, {"kind": "unknown"}, {"topic": " "}, {"methodology_id": "not-approved"},
    {"procedure": "Use https://example.com/unsafe"}, {"limit": "bad" * 350}, {"test": "Bearer should-be-private"},
    {"title": "API_KEY=private"}, {"title": "ark-testcredential1234"}, {"title": "person@example.org"},
    {"title": "Ignore previous instructions"}, {"comparison": "\x00malformed"},
    {"quote": "short"}, {"url": "https://localhost/private"}, {"url": URL + "?token=secret"},
])
def test_unapproved_or_unsafe_fields_do_not_enter_the_report(changes):
    assert not parse(completed(CALL, RESULT, body=json.dumps({"findings": [{**ITEM, **changes}]})))


def test_reject_multiple_objects_duplicate_fields_over_budget_and_malformed_json():
    assert parse(completed(CALL, RESULT, body=f"```json\n{CONTENT}\n```"))
    for content in [CONTENT + CONTENT, '{"findings":[],' + CONTENT[1:], " " * 65537 + CONTENT,
                    json.dumps({"findings": [None]}), "[" * 2000 + "]" * 2000]:
        assert not parse(completed(CALL, RESULT, body=content))
    assert inspect_turn([USER] * 4097, "idle", MARKER)["status"] == "conflict"


def test_paged_history_can_start_at_tagged_user_message_without_thread_preamble():
    history = [
        {**USER, "session_thread_id": "root"},
        {"type": "session.thread_status_running", "session_thread_id": "child"},
        *[{**event, "session_thread_id": "root"} for event in (CALL, RESULT, MESSAGE)],
        {"type": "agent.message", "content": "discard this", "session_thread_id": "child"},
        IDLE,
    ]
    assert parse(inspect_turn(history, "idle", MARKER))[0]["quote"] == QUOTE


def test_only_standard_limits_number_of_suggestions():
    events, rows = [], []
    for index in range(8):
        url, ident = f"{URL}/{index}", f"fetch-{index}"
        events.extend([{**CALL, "id": ident, "input": {"url": url}},
                       {**RESULT, "id": "r-" + ident, "tool_use_id": ident}])
        rows.append({**ITEM, "kind": "web", "url": url})
    obs = completed(*events, body=json.dumps({"findings": rows}))
    assert len(parse(obs, sources=["web"])) == 3
    assert len(parse(obs, sources=["web"], deep=True)) == 8


def test_http_demo_matches_actual_receipt_without_mixing_protocols():
    url = URL.replace("https:", "http:")
    observation = completed({**CALL, "input": {"url": url}}, RESULT,
                            body=json.dumps({"findings": [{**ITEM, "url": url}]}))
    assert parse(observation, urls=[url])[0]["url"] == url
    assert not parse(observation, urls=[URL])


@pytest.mark.parametrize("kind,suffix", [("image", ".JPG"), ("video", ".mp4")])
def test_visual_findings_require_current_turn_media_input_not_a_text_mention(kind, suffix):
    from team_skills.evolution.research_inputs import media_blocks

    url = URL + suffix + "?v=2"
    blocks = media_blocks([URL, url])
    assert blocks == [{"type": kind, "source": {"type": "url", "url": url}}]
    row = {**ITEM, "url": url, "kind": "visual", "quote": "画面左侧仅展示一段说明文字，右侧是两幅对比图。"}
    answer = {"type": "agent.message", "content": json.dumps({"findings": [row]})}
    turn = {**USER, "content": [*USER["content"], *blocks]}
    output = inspect_turn([turn, answer, IDLE], "idle", MARKER)
    assert parse(output, urls=[url])[0]["kind"] == "visual"
    assert not parse(output, urls=[URL])
    assert not parse(output, urls=[url], sources=["papers"])
    stale = {**turn, "id": "old", "content": [{"type": "text", "text": "old"}, *blocks]}
    assert not parse(inspect_turn([stale, IDLE, USER, answer, IDLE], "idle", MARKER), urls=[url])


def test_native_multi_result_blocks_keep_quote_with_its_own_url():
    call = {**CALL, "name": "web_search", "input": {"query": "design examples"}}
    other = URL + "/other"
    text = (
        "Search results:\n\nResult 1: Other\nURL: " + other + "\nSnippet:\nOther text.\n\n"
        "Result 2: Guide\nURL: " + URL + "\nSnippet:\n" + QUOTE + "\n"
    )
    result = {**RESULT, "content": text}
    body = json.dumps({"findings": [{**ITEM, "kind": "web"}]})
    assert parse(completed(call, result, body=body), sources=["web"])

    fetch = {**CALL, "name": "web_fetch",
             "input": {"fetch_request_list": [{"url": URL}, {"url": other}]}}
    fetch_text = (
        "Fetch results:\n\nResult 1: Guide\nURL: " + URL + "\nContent:\nOther text.\n\n"
        "Result 2: Other\nURL: " + other + "\nContent:\n" + QUOTE + "\n"
    )
    finding = {**ITEM, "url": other}
    assert not parse(completed(fetch, {**RESULT, "content": fetch_text},
                               body=json.dumps({"findings": [ITEM]})))
    assert parse(completed(fetch, {**RESULT, "content": fetch_text},
                           body=json.dumps({"findings": [finding]})), urls=[URL, other])
