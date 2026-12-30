"""Reusable lessons require task evidence independent of the test harness."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from session_ingestion.evolution_consent import allows_learning
from session_ingestion.queries import SessionQueries
from team_skills.evolution.agent.cards import build_session_index
from team_skills.evolution.agent.runner import _unsupported_claims, run_skill_agent
from team_skills.evolution.agent.tools import ToolContext, _tool_read_skill
from team_skills.evolution.experience.distillation import distill
from team_skills.evolution.experience.recurrence import cites_recurrence, recurring_experiences
from team_skills.evolution.methodology import discover
from team_skills.evolution.repository import EvolutionRepository, evidence_projection
from team_skills.evolution.session_processing import evidence_counts, task_groups
from team_skills.evolution.source_context import contract_card
from team_skills.prompt_studio.catalog import pin_prompts
from teamevolver.prompts.shared.evidence import TASK_EVIDENCE
from tests.support.postgres import _run


def case(sid, text, *, parent=None, system="Resolve inventory discrepancies."):
    return {
        "session_id": sid, "user_alias": "unknown." + sid, "content_hash": sid,
        "turns": [{"prompt_text": text}],
        "runtime": {"type": "managed-agents", "connection_id": "warehouse", "agent_graph": {
            "entry_agent_id": "stock", "agents": {"stock": {"id": "stock", "system": system, "version": 7}},
        }},
        "runtime_context": {"source_session_id": parent or sid},
    }


@pytest.mark.asyncio
async def test_identical_inputs_with_different_systems_do_not_create_a_method_or_promote_a_note():
    first = case("one", "Check inventory", system="Temporary limit for comparison.")
    retry = case("two", "  Check   inventory  ")
    retry["turns"].extend([{"prompt_role": "system", "prompt_text": "Report within a limit."},
                           {"prompt_text": "Continue"}])
    retry["turns"][0]["response_text"] = "A different answer"
    history = evidence_projection(first, retain_user_turns=True)
    sessions = [history, retry]
    assert evidence_counts(sessions, {})["sessions"] == 1
    assert build_session_index(sessions).count("conversation-1") == 2
    model = SimpleNamespace(chat=AsyncMock())
    assert await discover(model, name="stock", sessions=sessions, min_sessions=2, min_users=1) == []
    model.chat.assert_not_called()
    path = "references/experience/stock.md"
    source = {"path": path, "sources": [{"session_id": s["session_id"], "turn": 1} for s in sessions]}
    assert not recurring_experiences({"sources": [source]}, {path: b"stock"}, sessions)
    claim = {"supporting_session_ids": ["one", "two"], "experience_path": path}
    decision = {"evidence_classification": {"team_skill": [claim]}}
    assert not cites_recurrence(decision, [source], sessions)
    assert _unsupported_claims(decision, [], ToolContext(stage="evolve_skill", sessions=sessions))
    compact = contract_card(sessions, index_only=True)
    assert "same_version_system_varies" in compact and "Temporary limit" not in compact


def test_splits_retries_and_distinct_materials_keep_their_actual_scope():
    a = case("a", "Inspect the table")
    split = case("split", "Check total", parent="a")
    copy = case("copy", "Check total")
    other = case("other", "Inspect the table")
    a["source_materials"] = [{"sha256": "a" * 64}]
    other["source_materials"] = [{"sha256": "b" * 64}]
    sources = [copy, split, other, evidence_projection(a, retain_user_turns=True)]
    groups = task_groups(sources)
    assert groups["copy"] == groups["split"] == groups["a"] != groups["other"]
    assert len(set(task_groups([case("long1", "x" * 5000 + "1"),
                                case("long2", "x" * 5000 + "2")]).values())) == 2
    # Equal wording from independent known users can still corroborate a need.
    assert len(set(task_groups([dict(split, user_alias="alice"), dict(copy, user_alias="bob")]).values())) == 2


@pytest.mark.asyncio
async def test_repeated_trials_cannot_borrow_an_unrelated_task_to_meet_the_threshold():
    records = [case(str(i), "Compare counts" if i < 3 else "Verify differences") for i in range(4)]

    async def chat(messages, **kwargs):
        payload = json.loads(messages[1]["content"])
        if "user_turns" in payload:
            return json.dumps({"signals": [{**row, "kind": "requirement", "quote": row["text"],
                                            "signal": "Compare quantities"} for row in payload["user_turns"]]})
        signals = payload["signals"]
        assert len(signals) == 2
        method = {"when": "count discrepancy", "procedure": "compare quantities", "acceptance": "list differences"}
        return json.dumps({"methods": [
            {**method, "signal_ids": [signals[0]["signal_id"]] * 3},
            {**method, "signal_ids": [s["signal_id"] for s in signals]},
        ]})

    [method] = await discover(SimpleNamespace(chat=chat), name="stock", sessions=records, min_sessions=2, min_users=1)
    assert len(method["evidence"]) == 2
    assert method["identity_scope"] == "cross_session_identity_unknown"


@pytest.mark.asyncio
async def test_single_request_requires_an_exact_result_from_the_same_signal_and_keeps_it_private():
    first = case("a", "Check units", system="A temporary reply format")
    second = case("b", "Check units")
    first["turns"][0]["tool_results"] = [
        {"tool_name": "inspect", "content": "conversion failed", "has_error": True},
        {"tool_name": "compare", "content": "After conversion: 12 matching units."},
    ]
    second["turns"][0]["response_text"] = "The table contains a separate returns row."
    empty = case("c", "Print this request back exactly")
    echo = case("d", "Repeat the probe")
    echo["turns"][0]["response_text"] = "Repeat the probe"
    automated = case("e", "Inspect the output")
    automated["turns"][0].update(prompt_origin="system", tool_results=[
        {"tool_name": "inspect", "content": "rendered: 120, MapLibre"},
    ])

    async def chat(messages, **kwargs):
        assert "result_quotes" in messages[0]["content"]
        signals = json.loads(messages[1]["content"])["signals"]
        assert len(signals) == 2 and len({s["task_group"] for s in signals}) == 1
        assert all(s["same_version_system_varies"] and s["requires_result"] for s in signals)
        a, b = sorted(signals, key=lambda s: s["case"])
        note = {"title": "Normalize units", "when": "Two measurement systems",
                "procedure": "Convert before comparing", "check": "Reconcile quantities", "signal_ids": [a["id"]]}
        trials = [{**note, "title": title, "result_quotes": {a["id"]: quote}} for title, quote in [
            ("Invented", "24 items"), ("Error", "conversion failed"), ("Prompt", "Check units"),
            ("Wrong source", "separate returns row"), ("Normalize units", "12 matching units"),
        ]]
        return json.dumps({"notes": [note, *trials, {**note, "title": "Separate returns",
                           "signal_ids": [b["id"]], "result_quotes": {b["id"]: "separate returns row"}}]})

    model = SimpleNamespace(chat=AsyncMock(side_effect=chat))
    [note, text_note] = await distill(model, name="stock", sessions=[first, second, empty],
                                      published={"SKILL.md": b"# Compare stock"})
    assert note["sources"] == [{"session_id": "a", "turn": 1}]
    assert "12 matching units" not in str(note) and "result_quotes" not in note
    assert text_note["sources"] == [{"session_id": "b", "turn": 1}]
    assert not await distill(model, name="stock", sessions=[empty, echo, automated],
                             published={"SKILL.md": b"# Stock"})
    model.chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_one_supported_method_cannot_carry_an_unrelated_requirement_through_staged_fallback():
    claim = {"methodology_id": "count", "supporting_session_ids": ["a", "b"]}
    extra = {"claim": "Use a temporary reply format", "supporting_session_ids": ["a", "b"]}
    turns = [
        {"type": "plan", "action_candidate": "improve_skill", "evidence_classification": {"team_skill": [claim]}},
        {"type": "tool_calls", "calls": [{"tool": "propose_edits", "args": {"edits": [
            {"operation": "replace", "old_string": "Compare.", "new_string": "Use the trial format."},
        ]}}]},
        {"type": "final", "decision": {"action": "improve_skill", "skill": {},
                                       "evidence_classification": {"team_skill": [claim, extra]}}},
    ]
    method = {"methodology_id": "count", "min_sessions": 2, "min_users": 0,
              "evidence": [{"session_id": key} for key in ("a", "b")]}
    result = await run_skill_agent(
        SimpleNamespace(chat=AsyncMock(side_effect=[json.dumps(t) for t in turns])),
        stage="evolve_skill", system_prompt="Review", max_rounds=3, skill_name="stock",
        current_skill={"name": "stock", "content": "Compare."},
        sessions=[case("a", "Compare lots"), case("b", "Compare shipments")],
        evolution_context={"corroborated_methodologies": [method], "methodology_identity_limited": True},
    )
    assert result["action"] == "skip" and "skill" not in result
    assert "methodology_id" in result["agent_audit"][-1]["errors"][0]


@pytest.mark.asyncio
async def test_editing_an_unpublished_candidate_does_not_mask_the_published_contract():
    context = ToolContext(stage="evolve_skill", current_skill={
        "name": "quality", "content": "Proposed exception", "_published_skill_md": "Requires approval",
    })
    result = await _tool_read_skill(context, {})
    assert result["published_skill_md"] == "Requires approval" and result["content"] == "Proposed exception"


def test_prompts_are_shared_across_builtin_stages_and_automatic_quote_contract_survives_customization():
    stages = ("analyze_session", "method_extract", "method_cluster", "experience_auto",
              "experience_manual", "create_skill", "evolve_skill")
    snapshot = pin_prompts({}, stages)["prompt_snapshot"]
    for stage in stages:
        assert snapshot[stage]["text"].count(TASK_EVIDENCE) == 1
    custom = pin_prompts({"prompt_overrides": {"experience_auto": "custom"}}, ["experience_auto"])
    assert "result_quotes" in custom["prompt_snapshot"]["experience_auto"]["text"]


@pytest.mark.postgres
def test_explicit_evaluation_metadata_excluded_before_limits_but_retained_for_replay(pg_env):
    async def check(conn):
        repo = EvolutionRepository(pg_env.tx)
        query = SessionQueries(pg_env.tx)
        for purpose in ("internal_test", "test", "evaluation", "replay", "business"):
            meta = {"purpose": purpose, "ma_connection_id": "qa", "ma_parent_session_id": purpose}
            assert allows_learning({"meta": meta}) == (purpose == "business")
            await conn.execute(
                f"INSERT INTO {pg_env.schema}.sessions "
                "(tenant_id,session_id,decision,business_time,content_hash,content_ref,meta) "
                "VALUES ('alpha',$1,'valuable',clock_timestamp(),'hash','ref',$2::jsonb)", purpose, json.dumps(meta),
            )
        assert [x["session_id"] for x in await query.evolution_page(conn, limit=1)] == ["business"]
        assert [x["session_id"] for x in await repo.pending_experience_sessions(conn, limit=5)] == ["business"]
        assert "internal_test" in await query.ma_replay_sources(conn, ["internal_test"], "qa")
        assert not allows_learning({"turns": [{"evolution_eligible": False}]})

    _run(pg_env, "alpha", check)
