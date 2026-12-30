"""Automatic routing decisions must preserve the original tasks before any entry is retired."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from team_skills.api.consolidation import jobs
from team_skills.candidates.repository import CandidateRepository, CandidateStateError
from team_skills.config import BundleLimits, load_skills_config
from team_skills.evolution import consolidation as merge
from team_skills.evolution.history import candidate_payload
from team_skills.evolution.merge_review import blocked_reason, review_gain, supporting_tasks
from team_skills.evolution.repository import EvolutionRepository
from team_skills.library.repository import SkillLibraryRepository
from teamevolver.config_runtime import ConfigRepository
from teamevolver.runtime.repository import WorkerTaskRepository
from tests.support.postgres import _run
from tests.support.skills import _skill_md


def plan():
    return {"command_id": "routing:auto:demo", "target": "delivery", "sources": [{"name": "slides"}],
            "remaining": {}, "route_checks": [
                {"id": "s:1", "before": "slides", "after": "delivery"},
                {"id": "t:1", "before": "report", "after": "report"},
                {"id": "t:2", "before": None, "after": None},
                {"id": "t:3", "before": None, "after": "delivery"},
            ]}


def test_retiring_one_branch_does_not_allow_dropping_an_independent_route():
    original = plan()
    assert not blocked_reason(original)
    assert "独立保留" in blocked_reason({**original, "remaining": {"slides": "presentation layout"}})
    for i, dest in [(0, None), (0, "other"), (1, None), (1, "delivery")]:
        changed = plan()
        changed["route_checks"][i]["after"] = dest
        assert "1 条" in blocked_reason(changed)
        assert not blocked_reason({**changed, "command_id": "admin-reviewed", "requested_by": "admin"})


def test_only_cited_source_owned_tasks_are_counted_and_duplicates_do_not_corroborate():
    def ctx(sid, user, parent, key):
        return {"queries": {sid + ":1": "do this", sid + ":2": "clarify"},
                "witnesses": {sid: {"session_id": sid, "_independent_session_id": parent,
                                    "user_alias": user, "_request_key": key}}}
    proposal = {"sources": ["one"], "target": "two", "evidence": {"one": ["a:1", "a:2"], "two": ["b:1"]}}
    contexts = {"one": ctx("a", "u1", "parent", "r1"), "two": ctx("b", "u1", "parent", "r2"),
                "extra": ctx("c", "u3", "other", "r3")}
    assert "独立任务 1/2" in supporting_tasks(proposal, contexts, {})[1]
    contexts["two"] = ctx("b", "u1", "retry", "r1")
    assert "独立任务 1/2" in supporting_tasks(proposal, contexts, {})[1]
    contexts["two"] = ctx("b", "u1", "new", "r2")
    assert "用户 1/2" in supporting_tasks(proposal, contexts, {})[1]
    result, reason = supporting_tasks(proposal, contexts, {"min_group_users": 1})
    assert not reason and result["session_ids"] == ["a", "b"]
    assert not supporting_tasks({**proposal, "evidence": {}}, contexts, {})[0]
    proposal["evidence"]["two"] = ["c:1"]
    assert "不属于" in supporting_tasks(proposal, contexts, {})[1]


def test_method_and_verification_must_be_present_and_the_method_must_add_something():
    verdict = {"approved": True, "gap": "unit", "method": "split by replica", "verification": "compare totals",
               "covered": {"compute": "split by replica"}}
    text = "split by replica and compare totals"
    assert review_gain(verdict, ["compute"], ["count devices"], text)[0]["gain"]["gap"] == "unit"
    for change in [{"approved": False}, {"covered": {}}, {"method": "unwritten"}, {"verification": "absent"}]:
        assert review_gain({**verdict, **change}, ["compute"], ["old"], text)[1]
    assert review_gain(verdict, ["compute"], ["we split   by replica"], text)[1]


@pytest.mark.postgres
def test_old_unsafe_proposal_is_visible_but_cannot_reserve_rename_or_retire(pg_env):
    tx, tenant = pg_env.tx, "alpha"
    lib, repo = SkillLibraryRepository(tx), CandidateRepository(tx)

    async def seed(conn):
        await lib.commit_bundle(conn, tenant_id=tenant, name="slides", bundle={"SKILL.md": _skill_md("slides")},
                                limits=BundleLimits(), mutation_id="seed")
        legacy = plan()
        legacy["sources"] = await merge.catalog(conn, tx)
        legacy["remaining"] = {"slides": "retain independent slide editing"}
        legacy["route_checks"][0]["after"] = None
        return await repo.create(conn, tenant_id=tenant, skill_name="delivery", limits=BundleLimits(),
                                 bundle={"SKILL.md": _skill_md("delivery")}, proposed_action="create",
                                 detail={"routing_merge": legacy})

    item = _run(pg_env, tenant, seed)
    cid = item["candidate_id"]
    for compact in [True, False]:
        result = _run(pg_env, tenant, lambda c: candidate_payload(c, tx, item, compact=compact))
        reason = result["routing_merge"]["blocked_reason"]
        assert "slides" in reason and "1 条" in reason and "独立保留" in reason
    assert all(not r.get("reserved_by") for r in _run(pg_env, tenant, lambda c: merge.catalog(c, tx)))
    with pytest.raises(CandidateStateError, match="自动归并已暂停"):
        _run(pg_env, tenant, lambda c: merge.retire_sources(c, tx, tenant, item, "admin", "blocked"))
    with pytest.raises(CandidateStateError, match="自动归并已暂停"):
        _run(pg_env, tenant, lambda c: merge.rename_candidate(c, tx, tenant, "", cid, 1,
                                                             "unified", "admin", BundleLimits()))
    assert _run(pg_env, tenant, lambda c: lib.get_skill(c, "slides"))["version"] == 1
    assert _run(pg_env, tenant, lambda c: repo.transition(c, tenant_id=tenant, candidate_id=cid,
                                                        to_status="rejected", actor="admin"))["status"] == "rejected"


@pytest.mark.postgres
@pytest.mark.parametrize("stop", ["partial", "lost", "wrong_target", "no_gain"])
def test_auto_review_stops_before_creating_candidate_or_enqueuing_peers(pg_env, monkeypatch, stop):
    tx, tenant = pg_env.tx, "alpha"
    repo = CandidateRepository(tx)
    services = SimpleNamespace(tx=tx, extras={"config_repo": ConfigRepository(tx)}, tasks=SimpleNamespace(
        enqueue=WorkerTaskRepository(tx).enqueue, require_current=AsyncMock()))

    async def seed(conn):
        cfg = await load_skills_config(services.extras["config_repo"], conn)
        for name in ("slides", "compute"):
            await repo.create(conn, tenant_id=tenant, skill_name=name, limits=BundleLimits(),
                              bundle={"SKILL.md": _skill_md(name)}, detail={"session_ids": [name, "unrelated"]})
            await conn.execute("INSERT INTO skill_evidence (tenant_id,skill_name,session_id,content_hash,projection) "
                               "VALUES ($1,$2,$2,'hash',$3::jsonb)", tenant, name,
                               json.dumps({"user_alias": name, "_sop_turns": [{"turn": 1, "text": name}]}))
        if stop == "lost":
            await SkillLibraryRepository(tx).commit_bundle(conn, tenant_id=tenant, name="deck",
                bundle={"SKILL.md": _skill_md("deck")}, limits=BundleLimits(), mutation_id="old")
        return (await merge.schedule_review(conn, services, tenant, cfg))["job_id"]

    key = _run(pg_env, tenant, seed)
    history = EvolutionRepository(tx)
    command = _run(pg_env, tenant, lambda c: history.command(c, key))
    selection = {"target": "report", "sources": ["slides", "compute"], "reason": "same analysis"}
    keep = {"slides": "independent design"} if stop == "partial" else {"deck": "independent"} if stop == "lost" else {}
    answers = [selection, {**selection, "remaining": keep,
                           "evidence": {"slides": ["slides:1"], "compute": ["compute:1"]}}]
    if stop != "partial":
        answers.extend([{"description": "analysis", "content": "recalculate and check"},
                        {"routes": [{"id": "slides:1", "before": "deck" if stop == "lost" else None,
                                     "after": None if stop in {"lost", "wrong_target"} else "report"},
                                    {"id": "compute:1", "before": None, "after": "report"}]}])
    if stop == "no_gain":
        answers.append({"approved": False, "reason": "Already covered by an optional branch"})
    llm = SimpleNamespace(chat=AsyncMock(side_effect=[json.dumps(x) for x in answers]))
    monkeypatch.setattr("team_skills.evolution.model.model_for", AsyncMock(return_value=llm))
    tx.pool.run(merge.run(SimpleNamespace(task_id=key, tenant_id=tenant), services, command["payload"]))
    outcome = _run(pg_env, tenant, lambda c: history.command(c, key))["result"]
    assert outcome["status"] == "no_merge" and outcome["reason"]
    assert _run(pg_env, tenant, lambda c: jobs(c, tx))[0]["reason"] == outcome["reason"]
    assert not _run(pg_env, tenant, lambda c: repo.live_for_skill(c, "report"))
    assert all(not r.get("reserved_by") for r in _run(pg_env, tenant, lambda c: merge.catalog(c, tx)))
