"""Keep the reusable action in the Skill and its supporting analysis in review."""
import pytest

from team_skills.candidates.research_edits import defaults, insert_edits
from team_skills.evolution.research_study import SYNTHESIZE
from team_skills.prompt_studio.catalog import effective_prompt
from teamevolver.prompts.shared.skill_writing import SKILL_WRITING
from tests.support.skills import _skill_md

ACTION = "看预览时可以降低分辨率，导出时切回原尺寸。"
FINDING = {
    "topic": "预览和导出", "procedure": ACTION, "test": "另取一段视频核对导出的分辨率。",
    "limit": "用户已指定导出规格时使用指定值。", "counterexample": "仅交预览片时沿用预览规格。",
}


@pytest.mark.parametrize("stage", ["evolve_skill", "create_skill", "merge", "experience_auto", "experience_manual"])
def test_default_writing_stages_request_action_first_guidance(stage):
    prompt = effective_prompt(stage, config={})
    assert prompt.count(SKILL_WRITING) == 1
    assert '包括"NOT for: ..."排除条件' not in prompt
    assert "优先收紧或澄清" not in prompt


def test_research_review_material_is_separate_from_action_text():
    assert SKILL_WRITING in SYNTHESIZE
    original = _skill_md("demo", "删除共享素材前必须取得授权。")
    rows = [FINDING, {**FINDING, "topic": "另一个来源", "procedure": " " + ACTION, "test": "替换素材再看。"}]
    files, links = insert_edits({"SKILL.md": original}, rows, report_id="research:1", session_ids=["s1"])
    text = files["SKILL.md"].decode()
    assert text.startswith(original.decode()) and text.count(ACTION) == 1
    assert all(value not in text for value in ("验收时，", "适用边界为", FINDING["test"], FINDING["limit"],
                                                FINDING["counterexample"], rows[1]["test"]))
    link, = links
    assert link["sources"] == rows and link["ids"] == [1, 2]


def test_explicit_safety_conditions_and_operator_edits_are_preserved_verbatim():
    rule = "未经授权不得覆盖原文件，另存一份供对方查看。"
    finding = {**FINDING, "skill_title": "保留原文件", "skill_rule": rule}
    assert defaults([finding])[0]["text"] == rule
    edit = {"ids": [1], "title": "交接", "text": "会覆盖旧文件时，先让负责人确认。"}
    files, _ = insert_edits({"SKILL.md": _skill_md("demo")}, [finding], report_id="j", session_ids=[], edits=[edit])
    assert edit["text"] in files["SKILL.md"].decode()
    assert rule not in files["SKILL.md"].decode()
