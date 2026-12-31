"""A small entrypoint routes to independently observable and editable bundle files."""
import hashlib

import pytest

from team_skills.candidates.research_edits import insert_edits, placement
from team_skills.evolution.agent.cards import build_session_index
from team_skills.evolution.experience.distillation import render_notes
from team_skills.evolution.experience.evidence import turn_evidence
from team_skills.evolution.experience.topics import _topic_plans
from team_skills.evolution.kernel.bundle_changes import observed_files, select_editable_files
from team_skills.library.experience_index import HEADING, sync_experience_index
from team_skills.library.publication_policy import experience_only, has_experience_entry
from team_skills.library.repository import SkillLibraryError
from tests.support.skills import _skill_md


def test_experience_trigger_routing_keeps_entry_stable_and_receipts_independent():
    base = {"SKILL.md": _skill_md("demo")}
    signals = {"s1": {"session_id": "source", "turn": 2}}
    rows = [dict(title=label, trigger=trigger, when=when, procedure="检查样例", check="观察结果", signal_ids=["s1"])
            for trigger, label, when in [("task", "旁白", "制作带旁白的视频"), ("stage", "预览", "预览时"),
                                         ("state", "布局", "检测到字幕溢出时"), ("../x", "无效", "永不")]]
    notes = render_notes(base, {}, signals, rows, [])
    assert [row["path"] for row in notes] == ["experience/task/旁白.md", "experience/stage/预览.md",
                                              "experience/state/布局.md"]
    assert all(row["sources"] == [{"session_id": "source", "turn": 2}] for row in notes)
    original = sync_experience_index({**base, notes[0]["path"]: notes[0]["markdown"].encode()}, base)
    final = sync_experience_index({**base, **{r["path"]: r["markdown"].encode() for r in notes}}, original)
    assert has_experience_entry(final)
    assert not experience_only(base, original)
    assert experience_only(original, final)
    assert final["SKILL.md"].decode().count(HEADING) == 1
    assert sync_experience_index(final, final) == final
    assert _topic_plans([], {"x": notes[0]["path"], "y": notes[1]["path"]}, {}, [("相同", {"x", "y"})]) == []


def test_large_flat_catalog_bounds_prompt_and_retains_curated_scenes():
    notes = {f"experience/{i}.md": f"# 经验 {i}\n适用情形：第 {i} 种情况".encode() for i in range(100)}
    bundle = {"SKILL.md": _skill_md("demo", "# 工作流"), **notes}
    updated = sync_experience_index(bundle, bundle)
    assert len(updated["SKILL.md"].decode()) < 500
    assert {k: updated[k] for k in notes} == notes
    updated["SKILL.md"] += "- [`experience/2.md`](experience/2.md)　适用场景：保留人工指定的判断方式\n".encode()
    curated = sync_experience_index(updated, updated)
    assert "保留人工指定的判断方式" in curated["SKILL.md"].decode()
    assert sync_experience_index(curated, curated) == curated


def test_local_research_edits_ignore_fences_and_refuse_ambiguous_append():
    source = """# 制作
## 1. 预览
检查时间线。
```
## 预览
```
## 交付
交付视频。
"""
    bundle = {"SKILL.md": _skill_md("demo", source)}
    finding = {"topic": "预览", "procedure": "确认节奏后再渲染。"}
    files, links = insert_edits(bundle, [finding], report_id="r", session_ids=["s"])
    text = files["SKILL.md"].decode()
    assert text.index("确认节奏") < text.index("## 交付") and links[0]["ids"] == [1]
    with pytest.raises(SkillLibraryError, match="相同"):
        insert_edits(files, [{**finding, "skill_title": "复核", "procedure": "确认节奏后再渲染"}],
                     report_id="q", session_ids=[])
    unclear = [{"topic": "字幕", "procedure": "检查边界。"}]
    edits, choices, pending = placement(bundle, unclear)
    assert pending and choices == ["# 制作", "## 1. 预览", "## 交付"]
    with pytest.raises(SkillLibraryError, match="插入位置"):
        insert_edits(bundle, unclear, report_id="r", session_ids=[])
    edits[0]["section"] = "## 1. 预览"
    manual, _ = insert_edits(bundle, unclear, report_id="r", session_ids=[], edits=edits)
    assert "检查边界。" in manual["SKILL.md"].decode().split("## 交付")[0]


def test_prioritize_only_matching_read_receipts_in_small_edit_budget():
    bundle = {"references/other.md": b"x", "references/active.md": b"target"}
    read = {"name": "demo", "skill_id": "demo", "version": 1, "action": "read", "basis": "content",
            "scope": "full", "event_id": "event1", "path": "references/active.md", "kind": "reference",
            "file_sha256": hashlib.sha256(b"target").hexdigest()}
    turn = {"turn_num": 2, "skill_file_events": [read]}
    session = {"session_id": "original", "turns": [turn]}
    assert "references/active.md" in build_session_index([session])
    assert turn_evidence(turn)["skill_file_events"][0]["action"] == "read"
    chosen = select_editable_files(bundle, extensions=["md"], max_file_bytes=6, max_prompt_bytes=6,
                                   priority_paths=observed_files([session], "demo", bundle))
    assert chosen == {"references/active.md": "target"}
    assert not list(observed_files([session], "demo", {read["path"]: b"stale"}))
    read.update(action="search", basis="install", scope="match")
    assert not list(observed_files([session], "demo", bundle))


def test_independent_task_activity_survives_historical_projection_and_excludes_stale_bytes():
    from team_skills.evolution.knowledge_units import file_activity
    from team_skills.evolution.repository import evidence_projection
    path = "references/preview.md"
    row = {"name": "video", "skill_id": "id", "version": 1, "action": "read", "scope": "full", "kind": "reference",
           "basis": "content", "event_id": "r1", "file_sha256": hashlib.sha256(b"body").hexdigest(), "path": path}
    search = {**row, "action": "search", "scope": "match", "basis": "install", "event_id": "q"}
    a = {"session_id": "a", "content_hash": "a1", "turns": [{"prompt_text": "Create a film",
         "skill_file_events": [row, search, {**row, "event_id": "r2"}]}]}
    b = {"session_id": "b", "content_hash": "b1", "turns": [{"prompt_text": "Test a second scene",
         "skill_file_events": [search]}]}
    historical = evidence_projection(a, retain_user_turns=True)
    sessions = [historical, a, {**a, "session_id": "copy"}, b]
    assert file_activity(sessions, "video", {path: "body"}) == [
        {"path": path, "read": 1, "search_only": 1, "execute": 0}]
    assert file_activity(sessions, "video", {path: "stale"}) == []


def test_knowledge_claim_requires_a_real_edit_and_target_read():
    from team_skills.evolution.agent.tools import ToolContext
    from team_skills.evolution.knowledge_units import delta_errors
    path = "references/preview.md"
    ctx = ToolContext(stage="evolve_skill", current_skill={"_editable_bundle_files": {path: "old"}})
    delta = {"operation": "refine", "paths": [path], "before": "检查预览", "after": "检查成片",
             "check": "读取导出尺寸", "boundary": "只用于交付成片"}
    decision = {"skill": {"file_changes": [{"path": path, "operation": "upsert", "content": "new"}]},
                "evidence_classification": {"team_skill": [
                    {"knowledge_delta": delta, "supporting_session_ids": ["a"]}]}}
    assert "read_bundle_file" in delta_errors(decision, ctx)[0]
    ctx.read_bundle_paths.add(path)
    assert not delta_errors(decision, ctx)
    delta["before"] = delta["after"]
    assert delta_errors(decision, ctx)
    delta["paths"] = ["references/not-edited.md"]
    assert "paths" in delta_errors(decision, ctx)[0]
    delta["paths"] = [None]
    assert delta_errors(decision, ctx)


@pytest.mark.asyncio
async def test_search_scoped_bundle_is_paged_and_not_a_read():
    from team_skills.evolution.agent.cards import build_round1_user_msg
    from team_skills.evolution.agent.tools import ToolContext, ToolRegistry, build_protocol_appendix
    from team_skills.evolution.experience.distillation import published_context
    files = {f"experience/stage/{n:03d}.md": f"Title {n}\nCaption {n} " + "x" * 1500 for n in range(100)}
    skill = {"name": "demo", "content": "# Instructions", "_editable_bundle_files": files}
    ctx = ToolContext(stage="evolve_skill", skill_name="demo", current_skill=skill)
    tools = ToolRegistry(ctx)
    assert "search_bundle_files" in build_protocol_appendix(ctx.stage)
    assert "search_bundle_files" not in build_protocol_appendix("merge")
    card = build_round1_user_msg(stage=ctx.stage, skill_name="demo", current_skill=skill,
                                 existing_skill_names=[], evolution_context={}, sessions=[])
    assert "search_bundle_files" in card and "099.md" not in card and "Caption 0" not in card
    first, last, none = await tools.execute([
        {"tool": "search_bundle_files", "args": {"prefix": "experience/stage/"}},
        {"tool": "search_bundle_files", "args": {"query": "caption", "offset": 96}},
        {"tool": "search_bundle_files", "args": {"query": ".*"}},
    ])
    assert first["total"] == 100 and first["next_offset"] == 12
    assert len(last["hits"]) == 4 and last["hits"][-1]["line"] == 2 and "next_offset" not in last
    assert none["hits"] == [] and ctx.read_bundle_paths == set()
    path = last["hits"][-1]["path"]
    result, = await tools.execute([{"tool": "read_bundle_file", "args": {"path": path}}])
    assert result["content"] == files[path] and ctx.read_bundle_paths == {path}
    data = published_context("demo", {"SKILL.md": b"main", **{p: f.encode() for p, f in files.items()}},
                             priority={path})
    assert data["omitted_note_count"] > 0 and path in data["existing_notes"]


def test_similar_research_wording_does_not_become_a_second_automatic_instruction():
    from team_skills.candidates.research_edits import defaults, similar_instructions
    bundle = {"SKILL.md": _skill_md("demo", "## 预览\n预览时可降低分辨率，交付时恢复指定尺寸。\n\n## 交付\n打包。")}
    findings = [{"topic": "预览", "procedure": "预览可以降分辨率，导出时恢复目标尺寸。"}]
    hints = similar_instructions(bundle, defaults(findings))
    assert len(hints) == 1 and hints[0]["line"] > 0
    with pytest.raises(SkillLibraryError, match="相近操作"):
        insert_edits(bundle, findings, report_id="r", session_ids=[])


@pytest.mark.asyncio
async def test_planner_search_to_targeted_revision_preserves_unrelated_files():
    """A scripted model drives the real tools and materializer. No production inference or publication."""
    import json
    from types import SimpleNamespace

    from team_skills.config import SkillsModuleConfig
    from team_skills.evolution.agent.runner import run_skill_agent
    from team_skills.evolution.history import skill_payload
    from team_skills.evolution.kernel.bundle_changes import materialize_bundle_changes
    from team_skills.library.bundle import candidate_skill_bundle
    from team_skills.library.publication_policy import changed_paths

    path = "references/preview.md"
    old = "只核对预览画面。"
    new = "导出前检查比例，输出后读回文件尺寸。"
    bundle = {"SKILL.md": _skill_md("demo", "Read references/preview.md before delivery."),
              path: old.encode(), "scripts/run.py": b"print(1)"}
    current = skill_payload("demo", bundle)
    current["_editable_bundle_files"] = {path: old, "scripts/run.py": "print(1)"}
    claim = {"claim": "交付物核验", "supporting_session_ids": ["a", "b"], "causal_link": "预览通过但成片尺寸有误",
             "knowledge_delta": {"operation": "refine", "paths": [path], "before": old, "after": new,
                                 "check": "回读成片尺寸", "boundary": "仅检查正式导出"}}
    decision = {"action": "improve_skill", "evidence_classification": {"team_skill": [claim]},
                "skill": {"name": "demo", "file_changes": [
                    {"path": path, "operation": "upsert", "content": new, "reason": "检查导出结果"}]}}
    steps = [
        {"type": "plan", "action_candidate": "improve_skill",
         "evidence_classification": decision["evidence_classification"]},
        {"type": "tool_calls", "calls": [{"tool": "search_bundle_files", "args": {"query": "预览"}}]},
        {"type": "final", "decision": decision},
        {"type": "tool_calls", "calls": [{"tool": "read_bundle_file", "args": {"path": path}},
                                         {"tool": "read_session", "args": {"session_id": "a", "part": "trajectory"}},
                                         {"tool": "read_session", "args": {"session_id": "b", "part": "trajectory"}}]},
        {"type": "final", "decision": decision},
    ]

    async def chat(messages, **kwargs):
        return json.dumps(steps.pop(0))

    result = await run_skill_agent(SimpleNamespace(chat=chat), stage="evolve_skill", skill_name="demo",
                                   system_prompt="fixture", current_skill=current, max_rounds=8, sessions=[
                                       {"session_id": sid, "_trajectory": text}
                                       for sid, text in (("a", "wrong dimensions"), ("b", "check final render"))])
    assert len(steps) == 0
    assert any(step["type"] == "final_rejected" for step in result["agent_audit"])
    material, _ = materialize_bundle_changes(
        result["skill"], current_bundle=bundle, editable_paths=current["_editable_bundle_files"],
        file_changes=result["skill"]["file_changes"], **SkillsModuleConfig(0, {}).bundle_edit_options,
    )
    candidate = candidate_skill_bundle(material)
    assert changed_paths(bundle, candidate) == {path}
    assert candidate[path].decode() == new
