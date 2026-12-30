"""No local fetches, tool logs or attached files can escape via MA research briefs."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from team_ma.collection import collect_one
from team_ma.environment_observation import _excluded
from team_skills.config import SkillsModuleConfig
from team_skills.evolution.research_inputs import brief, signals
from tests.support.ma_research import CLOUD, REFERENCE


def test_reference_requires_user_feedback_and_ignores_agent_links():
    link = "https://example.com/demo"
    assert signals([{"turns": [{"prompt_text": "hello", "response_text": "参考 " + link}]}])["urls"] == []
    assert not signals([{"turns": [{"prompt_text": link}]}])["urls"]
    assert not signals([{"turns": [{"prompt_text": "不要打开这个参考 " + link}]}])["triggers"]
    assert not signals([{"turns": [{"prompt_text": "参考 " + link, "evolution_eligible": False}]}])["triggers"]
    assert signals([{"turns": [{"prompt_text": "效果不好"}, {"prompt_text": link}]}])["urls"] == [link]
    assert not signals([{"turns": [{"prompt_text": "请参考 " + link, "prompt_role": "system"}]}])["urls"]


@pytest.mark.parametrize("references", [True, False])
def test_cloud_request_only_carries_selected_minimum_evidence(references):
    config = SkillsModuleConfig(1, {
        **CLOUD, "research_goal": "用 Three.js 展示调整前后的差异",
        "research_sources": ["references"] if references else ["web"],
    })
    session = {"session_id": "private-sid", "source_materials": [{"content_b64": "RAW-PRIVATE-FILE"}],
               "user_id": "private-user", "turns": [
                   {"prompt_text": "制作一页", "response_text": "联系 someone@example.org",
                    "tool_results": [{"content": "RAW-TOOL-SECRET"}]},
                   {"prompt_text": "页面不好，参考 " + REFERENCE + " 和 https://x.org/?token=secret",
                    "response_text": "已更新 /Users/alice/project.html"},
               ]}
    prompt, urls = brief(config, {"target_skill": "site"}, [session], "TE_RESEARCH_TURN_test")
    assert urls == ([REFERENCE] if references else [])
    assert (REFERENCE in prompt) == references
    assert "Three.js" in prompt
    for secret in ("RAW-TOOL-SECRET", "RAW-PRIVATE-FILE", "private-sid", "private-user", "/Users/alice",
                   "someone@example.org", "token=secret", CLOUD["research_api_key"]):
        assert secret not in prompt


@pytest.mark.asyncio
async def test_cloud_research_sessions_cannot_enter_business_collection_or_environment_learning():
    row = {"id": "sesn-1", "tags": [{"key": "te-research", "value": "owner"}]}
    assert _excluded(row, set())
    client = SimpleNamespace(request=AsyncMock(return_value=row))
    services = SimpleNamespace(tx=SimpleNamespace(pool=SimpleNamespace(schema="test")))
    assert await collect_one(None, services, client, {"config": {}}, "sesn-1", set()) == "research_excluded"
    client.request.assert_awaited_once_with("GET", "sessions/sesn-1")


def test_goal_references_are_direct_and_archived_links_respect_opt_out():
    goal = "首屏参考 http://example.org/demo?theme=dark 和 https://example.org/page"
    config = SkillsModuleConfig(1, {**CLOUD, "research_sources": ["web"], "research_goal": goal})
    data = [{"turns": [{"prompt_text": "请参考 " + REFERENCE}]}]
    prompt, urls = brief(config, {"target_skill": "site"}, data, "TE_RESEARCH_TURN_test")
    assert urls == ["http://example.org/demo?theme=dark", "https://example.org/page"]
    assert all(url in prompt for url in urls) and REFERENCE not in prompt
    assert signals([{"turns": [{"prompt_text": "http://demo.example.org/x"}]}], manual=True)["urls"]


def test_deep_brief_recovers_attributed_ma_delivery_without_repeating_the_request():
    output = "已完成约两分钟演示，突出解谜反馈。 sesn-123456-abc <display>PRIVATE</display>"
    thread = {"session_thread_id": "child", "parent_turn_num": 1, "response_text": "旧阶段消息 " + output}
    message = {"session_thread_id": "child", "role": "assistant", "content": output}
    turn = {"turn_num": 1, "prompt_text": "制作解谜视频", "response_text": "",
            "messages": [{"role": "tool", "content": "SECRET"}, message], "agent_threads": [thread]}

    def example(**patch):
        return signals([{"turns": [{**turn, **patch}]}], deep=True, manual=True)["examples"][0]

    data = example()
    assert data["initial_reply_source"] == "delegated_assistant"
    assert data["initial_reply"].startswith("已完成约两分钟")
    assert all(raw not in str(data) for raw in ("旧阶段", "SECRET", "sesn-123456-abc", "PRIVATE"))
    assert not data["feedback"] and not data["last_user_message"]
    assert example(response_text="主线程答复")["initial_reply"] == "主线程答复"
    assert not example(messages=[{**message, "role": "tool"}])["initial_reply"]
    assert not example(agent_threads=[thread, thread])["initial_reply"]
    for change in ({"parent_turn_num": 2}, {"evolution_eligible": False}, {"prompt_text": "不要上传"},
                   {"response_text": "其他回复"}, {"session_thread_id": "another"}):
        assert not example(agent_threads=[{**thread, **change}])["initial_reply"]
