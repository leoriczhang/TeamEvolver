"""Generated instructions must stand on their own outside the original review."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from team_skills.candidates.repository import CandidateStateError
from team_skills.evolution.consolidation import project_build
from team_skills.evolution.merge_bundle import compose_project
from tests.support.skills import _skill_md

SOURCE = "conversation_" + "e554" + "ab" * 30
NAMES = ["estimate", "report"]
PACKAGES = {name: ({}, {"SKILL.md": _skill_md(name)}) for name in NAMES}
METHOD = {"description": "估算产能", "content": "先核对吞吐单位。集群实测值按集群使用，不再乘卡数。"}


@pytest.mark.parametrize("field,value", [
    ("description", f"按 {SOURCE} 的要求操作。"),
    ("content", "历史状态不得升级：e554 只有文档写入和回读成功，未见用户验收。"),
    ("content", "report 继续保留独立入口及其现有演示。"),
])
def test_review_records_are_returned_for_correction(field, value):
    with pytest.raises(CandidateStateError, match=f"SKILL.md {field}"):
        compose_project("estimate", NAMES, PACKAGES, {**METHOD, field: value}, source_ids=[SOURCE])


def test_a_generated_reference_cannot_reintroduce_session_history():
    row = {"path": "references/example.md", "inputs": [], "action": "write",
           "content": "历史 e554 的完成状态详见审阅。", "reason": "补充案例"}
    with pytest.raises(CandidateStateError, match="references/example.md"):
        compose_project("estimate", NAMES, PACKAGES, {**METHOD, "file_plan": [row]}, source_ids=[SOURCE])


def test_examples_scripts_and_audit_fields_remain_usable():
    plan = [
        {"path": "references/example.md", "inputs": [], "action": "write", "reason": "归并用户验收案例",
         "content": "示例：若 E554 配置使用 5000 张卡，按对应的业务比例分配。记录用户验收结果。"},
        {"path": "scripts/check.py", "inputs": [], "action": "write", "reason": "历史状态 e554",
         "content": "print('report 保留独立入口')"},
    ]
    written = {**METHOD, "excluded": ["e554 缺少工具记录"], "file_plan": plan}
    result, _ = compose_project("estimate", NAMES, PACKAGES, written,
                                source_ids=[SOURCE, "conversation_" + "5000" * 16])
    assert result["references/example.md"] == plan[0]["content"].encode()
    assert result["scripts/check.py"] == plan[1]["content"].encode()


@pytest.mark.asyncio
async def test_compose_retries_with_actionable_feedback_and_keeps_only_the_method():
    draft = {**METHOD, "content": "e554 缺少工具记录，未验收。"}
    llm = SimpleNamespace(chat=AsyncMock(side_effect=[json.dumps(x) for x in (draft, METHOD)]))
    contexts = {name: {"entry": _skill_md(name).decode(), "session_ids": [SOURCE]} for name in NAMES}
    result, _, _ = await project_build(llm, NAMES, PACKAGES, contexts, {"reason": "核对产能口径"}, {})
    assert len(llm.chat.await_args_list) == 2
    retry = json.loads(llm.chat.await_args_list[1].args[0][1]["content"])
    assert "来源会话记录" in retry["correction"]
    assert METHOD["content"] in result["SKILL.md"].decode()
