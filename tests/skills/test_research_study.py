"""Deterministic stress and grounding checks for an open-ended cloud research job."""
import json
from types import SimpleNamespace

import httpx
import pytest

from team_skills.config import SkillsModuleConfig
from team_skills.evolution import research_scan
from team_skills.evolution.research import ResearchClient
from team_skills.evolution.research_inputs import brief
from team_skills.evolution.research_study import decode_output, initial, skill_outline, stage_prompt, transition
from tests.support.ma_research import CLOUD, QUOTE, REFERENCE

TOKEN = "TE_RESEARCH_TURN_one"
SECOND = "https://example.net/independent"
ROW = {"kind": "web", "methodology_id": "lead", "url": REFERENCE, "title": "Study", "quote": QUOTE,
       "procedure": "先展示结果", "topic": "对照", "test": "换材料后能否复述", "limit": "前后可比",
       "comparison": "原先没有明确对照"}
QUESTION = {"methodology_id": "lead", "question": "如何展示变化", "acceptance": "能复述变化", "alternative": "检查文案"}
ONE = {"id": 1, "partner": 2, "verdict": "keep", "reason": "明确给出了适用的对照步骤", "counterexample": "缺少基线"}
TWO = {**ONE, "id": 2, "partner": 1}


def active():
    study = initial({})
    study.update(channels=["web"], urls=[], brief={"policy": "read only", "goal": {"methods": [QUESTION]}})
    transition(study, {"diagnosis": "缺少对比", "questions": [QUESTION]}, set())
    return study


def step(study, verified=(), **response):
    return transition(study, decode_output(study, json.dumps(response)), set(verified))


def test_deep_study_reopens_missing_evidence_then_synthesizes_only_verified_ids():
    study = active()
    assert not step(study, [1], findings=[ROW])
    assert not step(study, [1], reviews=[ONE], gap="再查独立佐证")
    assert study["round"] == 2 and "再查独立佐证" in stage_prompt(study, TOKEN)
    other = {**ROW, "url": SECOND, "quote": "A different independent source that agrees with the reference."}
    assert not step(study, [1], findings=[other])
    assert not step(study, [1, 2], reviews=[ONE, TWO])
    assert study["stage"] == "synthesize" and len(study["findings"]) == 2
    with pytest.raises(ValueError):
        step(study, decision="不接受无效编号", selection=[{"id": 99, "rationale": "无效"}])
    assert step(study, decision="先优化顺序", selection=[{"id": 1, "rationale": "有两种材料共证", "procedure": "篡改"}])
    accepted, = study["findings"]
    assert accepted["corroboration"]["url"] == SECOND
    assert accepted["procedure"] == ROW["procedure"] and accepted["counterexample"] == ONE["counterexample"]


@pytest.mark.parametrize("url,quote,ids,change", [
    (REFERENCE + "/another", QUOTE + " other", [1, 2], {}),
    (SECOND, QUOTE, [1, 2], {}),
    (SECOND, QUOTE + " other", [1], {}),
    (SECOND, QUOTE + " other", [1, 2], {"counterexample": ""}),
    (SECOND, QUOTE + " other", [1, 2], {"verdict": "drop"}),
])
def test_republication_same_site_missing_receipt_or_counterexample_cannot_corroborate(url, quote, ids, change):
    study = active()
    assert not step(study, [1, 2], findings=[ROW, {**ROW, "url": url, "quote": quote}])
    assert step(study, ids, reviews=[ONE, {**TWO, **change}], exhausted=True)
    assert not study["findings"] and study["answers"][0]["gap"]


def test_no_fixed_round_or_finding_quota_and_no_unbounded_retry_on_stagnation():
    study = active()
    for i in range(32):
        assert not step(study, [1], findings=[{**ROW, "url": SECOND + str(i)}])
        assert not step(study, reviews=[], gap="仍缺乏佐证")
    assert study["round"] == 33 and len(study["candidates"]) == 32
    assert not step(study, findings=[], gap="换种说法")
    assert step(study, findings=[], gap="仍在换说法")
    assert not study["findings"]


def test_deep_case_selection_preserves_all_authorized_examples_and_references():
    config = SkillsModuleConfig(1, {**CLOUD, "research_depth": "deep"})
    sessions = [{"turns": [{"prompt_text": f"参考 {REFERENCE}/{i}"}]} for i in range(14)]
    data, urls = brief(config, {"target_skill": "", "study_version": 1}, sessions, TOKEN)
    assert len(data["goal"]["examples"]) == len(urls) == 14
    assert "不搜索" in data["policy"]
    headings = skill_outline({"SKILL.md": b"# A\n## Test\n```\n# CODE\n```\n# API_KEY=secret", "file": b"secret"})
    assert headings == {"headings": ["# A", "## Test"], "files": 2}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool,expected", [("web_fetch", [1]), ("web_search", [])])
async def test_deep_page_checkpoint_preserves_only_matches_and_rejects_search_snippets(monkeypatch, tool, expected):
    study = active()
    user = {"type": "user.message", "content": TOKEN}
    answer = {"type": "agent.message", "content": json.dumps({"findings": [ROW]})}
    result = {"type": "agent.tool_result", "tool_use_id": "call", "content": "NEVER_STORE " + QUOTE}
    call = {"type": "agent.tool_use", "id": "call", "name": tool, "input": {"url": REFERENCE}}
    pages = [[{"type": "session.status_idle"}, answer, result], *([[]] * 16), [call, user]]
    cursor = []

    def request(req):
        if req.url.params.get("types"):
            return httpx.Response(200, json={"data": [user]})
        i = int(req.url.params.get("page", 0))
        cursor.append(i)
        return httpx.Response(200, json={"data": pages[i], "next_page": str(i+1)})

    async def checkpoint():
        assert "NEVER_STORE" not in json.dumps(study)

    times = iter(range(0, 1000, 6))
    monkeypatch.setattr(research_scan, "time", SimpleNamespace(monotonic=lambda: next(times)))
    async with ResearchClient("https://example.org", "fixture", transport=httpx.MockTransport(request)) as client:
        for _ in pages:
            state = await research_scan.read_stage(client, "session", TOKEN, study, checkpoint)
            study = json.loads(json.dumps(study))
            if state != "paging":
                break
    assert state == "idle" and cursor == list(range(len(pages)))
    assert study["scan"]["verified"] == expected
    assert not study["scan"]["pending"] and "NEVER_STORE" not in json.dumps(study)


def test_failed_trial_blocks_the_proposal_even_if_reviewer_accepts_it():
    study = active()
    study.update(channels=["references"], urls=[REFERENCE])
    row = {**ROW, "kind": "reference",
           "trial": {"task": "演示", "baseline": "结果和功能", "variant": "功能和结果",
                     "checks": [{"op": "before", "a": "结果", "b": "功能"}]}}
    assert not step(study, [1], findings=[row])
    assert step(study, [1], reviews=[ONE], exhausted=True)
    assert not study["findings"]


def test_deep_stage_does_not_inherit_the_standard_report_length_limit():
    rows = [{**ROW, "url": f"{SECOND}/{i}"} for i in range(300)]
    body = json.dumps({"findings": rows})
    assert len(body) > 65536
    assert len(decode_output(active(), body)["rows"]) == 300


def test_native_ark_multi_fetch_needs_the_matching_request_and_same_result_body():
    body = (f"Fetch results:\n\nResult 1: Title\nURL: {REFERENCE}\nContent:\nSomething else\n"
            f"Result 2: Title\nURL: {SECOND}\nFile type: webpage\nContent:\n{QUOTE}")
    for requested, expected in (([REFERENCE, SECOND], [2]), ([REFERENCE], [])):
        study = active()
        scan = {"pending": {}, "verified": []}
        events = [
            {"type": "agent.message", "content": json.dumps({"findings": [ROW, {**ROW, "url": SECOND}]})},
            {"type": "agent.tool_result", "tool_use_id": "fetch", "content": body},
            {"type": "agent.tool_use", "id": "fetch", "name": "web_fetch",
             "input": {"fetch_request_list": [{"url": u} for u in requested]}},
            {"type": "user.message", "content": TOKEN},
        ]
        assert research_scan._events(study, scan, events, TOKEN) == "idle"
        assert scan["verified"] == expected


def test_omitted_method_inherits_single_question_but_a_conflicting_id_is_never_changed():
    study = active()
    missing = {k: v for k, v in ROW.items() if k != "methodology_id"}
    bad = {**ROW, "url": SECOND, "methodology_id": "elsewhere"}
    out = decode_output(study, json.dumps({"findings": [missing, bad]}))
    row, = out["rows"]
    assert row["methodology_id"] == "lead" and row["url"] == REFERENCE


@pytest.mark.parametrize("target,ok", [
    (REFERENCE + "/?v=1", True),
    (REFERENCE + "/?v=2", False),
    (REFERENCE + "/sibling?v=1", False),
    (REFERENCE.replace("https:", "http:") + "/?v=1", False),
    (SECOND + "/?v=1", False),
])
def test_ark_rendered_url_can_omit_a_trailing_slash_only_on_the_request(target, ok):
    url = REFERENCE + "?v=1"
    row = {**ROW, "url": url, "topic": "研究建议" * 18}
    scan = {"pending": {}, "verified": []}
    events = [
        {"type": "agent.message", "content": json.dumps({"findings": [row]})},
        {"type": "agent.tool_result", "tool_use_id": "fetch",
         "content": f"Fetch results:\nResult 1: Demo\nURL: {url}\nContent:\n{QUOTE}"},
        {"type": "agent.tool_use", "id": "fetch", "name": "web_fetch",
         "input": {"fetch_request_list": [{"url": target}]}},
        {"type": "user.message", "content": TOKEN},
    ]
    assert research_scan._events(active(), scan, events, TOKEN) == "idle"
    assert bool(scan["verified"]) is ok


@pytest.mark.parametrize("verdict", [
    {"decision": "enough", "reason": "现有证据可以设计对照试验，剩余问题需要客户验收"},
    {"decision": "investigate", "reason": "希望更多材料", "id": 99, "query": "扩大范围"},
    {"decision": "investigate", "reason": "想进一步研究", "id": 1, "query": "细化",
     "if_true": "同样", "if_false": "同样"},
])
def test_reviewed_methods_do_not_expand_into_unrelated_searches(verdict):
    study = active()
    study.update(channels=["references"], urls=[REFERENCE])
    assert not step(study, [1], findings=[{**ROW, "kind": "reference"}])
    assert not step(study, [1], reviews=[ONE], gap="缺少本地回放")
    assert study["stage"] == "assess" and "任务阶段 ASSESS" in stage_prompt(study, TOKEN)
    assert not step(study, **verdict)
    assert study["stage"] == "synthesize" and study["answers"][0]["gap"] == "缺少本地回放"


def test_new_decision_changing_question_reopens_research_and_duplicate_query_closes_it():
    study = active()
    study.update(channels=["references"], urls=[REFERENCE])
    for i in range(2):
        assert not step(study, [1], findings=[{**ROW, "kind": "reference", "quote": QUOTE + str(i)}])
        assert not step(study, [1], reviews=[ONE], gap="顺序尚不确定")
        assert not step(study, decision="investigate", reason="顺序会影响理解", id=1, query="哪种顺序更易理解",
                        if_true="先讲结果", if_false="先给条件")
        if not i:
            assert study["stage"] == "collect" and "先给条件" in study["gap"]
    assert study["stage"] == "synthesize"


def test_synthesis_cannot_silently_select_only_the_last_topic():
    study = active()
    study.update(channels=["references"], urls=[REFERENCE], questions=[QUESTION, {**QUESTION, "question": "次要问题"}])
    for i in range(2):
        assert not step(study, [1], findings=[{**ROW, "kind": "reference", "quote": QUOTE + str(i)}])
        assert not step(study, [1], reviews=[ONE])
    assert [q["reviewed_ids"] for q in study["answers"]] == [[1], [2]]
    prompt = stage_prompt(study, TOKEN)
    assert QUOTE not in prompt and "reviewed_ids" in prompt
    partial = {"decision": "只解决第二题", "selection": [{"id": 2, "rationale": "先做第二题"}]}
    with pytest.raises(ValueError, match="omitted"):
        step(study, **partial)
    assert step(study, **partial, deferred=[{"question_id": 1, "reason": "第一题还缺用户授权的对照案例"}])
    assert study["answers"][0]["deferred"] and [q["selected"] for q in study["answers"]] == [0, 1]
