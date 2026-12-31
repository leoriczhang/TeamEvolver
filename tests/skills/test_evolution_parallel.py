"""Skill planning and held-out Cases share evidence and join before persistence."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from team_skills.config import SkillsModuleConfig
from team_skills.evolution import candidate_pipeline, cycle, rebase
from team_skills.evolution.experience import staging, workflow
from team_skills.evolution.kernel.enums import NO_SKILL_KEY
from team_skills.evolution.planner import LLMSkillPlanner
from team_skills.evolution.stages import execute
from team_skills.prompt_studio.catalog import pipeline_graph


@pytest.fixture
def branch(monkeypatch):
    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def tenant_tx(tenant_id):
        yield SimpleNamespace(transaction=transaction)

    sessions = [
        {"session_id": "s1", "content_hash": "h1", "user_alias": "alice"},
        {"session_id": "s2", "content_hash": "h2", "user_alias": "bob"},
    ]
    repo = SimpleNamespace(
        branch=AsyncMock(return_value=None),
        evidence=AsyncMock(return_value=[]),
        record_evidence=AsyncMock(),
        save_branch=AsyncMock(),
        consume=AsyncMock(),
        finish=AsyncMock(),
    )
    library = SimpleNamespace(
        list_skills=AsyncMock(return_value=[]),
        routing_history=AsyncMock(return_value=[]),
        get_skill=AsyncMock(return_value=None),
    )
    async def lock_evolution_head(conn, name):
        item = await library.get_skill(conn, name)
        return {**item, "name": name} if item else None
    library.lock_evolution_head = AsyncMock(side_effect=lock_evolution_head)
    async def read_current_bundle(conn, name):
        return await library.lock_evolution_head(conn, name), await library.read_version_bundle(conn, name, 3)
    library.read_current_bundle = read_current_bundle
    candidates = SimpleNamespace(
        list=AsyncMock(return_value=([], 0)),
        live_for_skill=AsyncMock(return_value=None),
        recent_rejections=AsyncMock(return_value=[]),
        published_for_head=AsyncMock(return_value=None),
        record_experience_batch=AsyncMock(),
        record_topic_changes=AsyncMock(),
        create=AsyncMock(return_value={"candidate_id": "candidate", "revision": 1, "status": "open", "detail": {}}),
    )
    monkeypatch.setattr(cycle, "EvolutionRepository", lambda tx: repo)
    monkeypatch.setattr(cycle, "SkillLibraryRepository", lambda tx: library)
    monkeypatch.setattr(cycle, "CandidateRepository", lambda tx: candidates)
    monkeypatch.setattr(candidate_pipeline, "CandidateRepository", lambda tx: candidates)
    monkeypatch.setattr(staging, "CandidateRepository", lambda tx: candidates)
    monkeypatch.setattr(rebase, "CandidateRepository", lambda tx: candidates)
    monkeypatch.setattr(workflow, "CandidateRepository", lambda tx: candidates)
    monkeypatch.setattr(workflow, "EvolutionRepository", lambda tx: repo)
    monkeypatch.setattr(workflow, "SkillLibraryRepository", lambda tx: library)
    monkeypatch.setattr(workflow, "groups", lambda sessions: cycle.groups(sessions))
    monkeypatch.setattr(workflow, "load_sessions", AsyncMock(return_value=sessions))
    monkeypatch.setattr(cycle, "_inputs", AsyncMock(return_value=sessions))
    monkeypatch.setattr(cycle, "load_sessions", AsyncMock(return_value=sessions))
    monkeypatch.setattr(cycle, "groups", lambda value: {NO_SKILL_KEY: value})
    services = SimpleNamespace(
        tx=SimpleNamespace(tenant_tx=tenant_tx),
        tasks=SimpleNamespace(require_current=AsyncMock()),
    )
    guard = SimpleNamespace(heartbeat=AsyncMock(return_value=True))
    task = SimpleNamespace(tenant_id="default", task_id="evolve")
    repo.consume_experience_sessions = AsyncMock()

    async def run_experience(*, versions=None, legacy=False):
        services.extras.setdefault("session_payloads", None)
        if isinstance(library.get_skill.return_value, dict):
            library.get_skill.return_value.setdefault("skill_id", "team:existing")
        monkeypatch.setattr(workflow, "load_command", AsyncMock(return_value={
            "result": None,
            "payload": {"operation": "automatic", "sources": sessions, "config_revision": 1, "config": {},
                        **({} if legacy else {"source_policy": workflow.CURRENT_SKILL_POLICY})},
        }))
        for item in sessions:
            item["used_skill_versions"] = (
                versions.get(item["session_id"], []) if versions is not None else
                [{"name": "existing", "skill_id": "team:existing", "version": 3}]
            )
        return await workflow.run_experience(
            SimpleNamespace(tenant_id="default", task_id="experience:auto:test"), services,
        )

    async def run(planner, synthesizer, *, parallel_groups=None, config_overrides=None, payload=None,
                  capacity=cycle.TenantCapacity()):
        if parallel_groups is not None:
            capacity = replace(capacity, evolution_parallel_groups=parallel_groups)
        return await cycle._cycle(
            task, services, payload or {}, SkillsModuleConfig(1, {"auto_evaluate": False,
                                                              **(config_overrides or {})}),
            planner, synthesizer, None, guard, None, capacity=capacity,
        )

    return SimpleNamespace(run=run, candidates=candidates, repo=repo, guard=guard, sessions=sessions,
                           library=library, services=services, run_experience=run_experience)


@pytest.mark.asyncio
async def test_automatic_experience_only_sends_current_native_version_to_the_model(branch, monkeypatch):
    name = "film"
    branch.library.get_skill.return_value = {
        "version": 8, "skill_id": "native-film", "connection_id": "ma-a", "backend": "managed-agents",
    }
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": b"# Film"})
    branch.sessions.extend({"session_id": sid} for sid in ("wrong-resource", "wrong-connection", "unknown"))
    for item in branch.sessions:
        item["runtime"] = {"connection_id": "ma-b" if item["session_id"] == "wrong-connection" else "ma-a"}
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    distill = AsyncMock(return_value=[])
    branch.services.extras = {"skill_experience_distiller": distill}
    await branch.run_experience(versions={
        sid: [{"name": name, "skill_id": skill_id, "version": version}]
        for sid, skill_id, version in (
            ("s1", "native-film", "8"), ("s2", "native-film", "7"), ("wrong-resource", "other-film", 8),
            ("wrong-connection", "native-film", 8), ("unknown", "native-film", None),
        )
    })
    assert [item["session_id"] for item in distill.await_args.kwargs["sessions"]] == ["s1"]


@pytest.mark.asyncio
async def test_pending_experience_on_previous_cloud_version_requires_review_before_reuse(branch, monkeypatch):
    identity = {"backend": "managed-agents", "skill_id": "native", "connection_id": "store"}
    head = {**identity, "name": "stock", "version": 2}
    published = {"SKILL.md": b"---\nname: stock\ndescription: Compare stock\n---\nCheck the final status."}
    pending = {"candidate_id": "old", "status": "open", "decision": {}, "validate_task_id": "",
               "base_version": 1, "detail": {
                   "baseline_identity": identity, "bundle_diff": {"files": [
                       {"path": "experience/status.md", "status": "added"},
                   ]},
               }}
    branch.candidates.live_for_skill.return_value = pending
    branch.library.get_skill.return_value = head
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    branch.candidates.read_bundle = AsyncMock(side_effect=AssertionError("stale note read"))
    monkeypatch.setattr(cycle, "groups", lambda items: {"stock": items})
    for record in branch.sessions:
        record["runtime"] = {"connection_id": "store"}
    note = {"path": "experience/counts.md", "markdown": "# Counts\nCompare by unit.",
            "sources": [{"session_id": "s1", "turn": 1}]}
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=[note])}
    await branch.run_experience(versions={sid: [{"name": "stock", "skill_id": "native", "version": "2"}]
                                          for sid in ("s1", "s2")})
    assert branch.repo.finish.await_args.args[-1]["skills"]["stock"]["status"] == "draft_retained"
    assert any(c.kwargs["result"].get("notes") == [note] for c in branch.repo.save_branch.await_args_list)
    with pytest.raises(cycle.CandidateStateError, match="review pending reference experience"):
        await rebase.rebase_candidate(None, branch.services.tx, tenant_id="default", item=pending, head=head,
                                      limits=None, latest=published, automatic=True)
    assert not rebase.needs_experience_review(pending, {**head, "version": 1})
    branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_queued_legacy_experience_does_not_apply_its_unrestricted_sources(branch):
    distill = AsyncMock()
    branch.services.extras = {"skill_experience_distiller": distill}
    await branch.run_experience(legacy=True)
    distill.assert_not_awaited()
    branch.repo.consume_experience_sessions.assert_not_awaited()
    assert branch.repo.finish.await_args.args[-1] == {"status": "superseded_source_policy"}


def proposal():
    return {
        "action": "create_skill",
        "skill": {"name": "new-skill", "description": "Use for shared tasks", "content": "Reusable steps"},
        "evidence_classification": {"team_skill": [{"claim": "candidate-only claim"}]},
    }


@pytest.mark.asyncio
async def test_candidate_updated_during_planning_retries_only_its_group(branch, monkeypatch):
    enqueue = AsyncMock()
    monkeypatch.setattr(cycle, "enqueue_command", enqueue)
    branch.candidates.live_for_skill.side_effect = [
        None, {"candidate_id": "concurrent", "revision": 1, "status": "open", "detail": {}},
    ]
    await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[]),
                     payload={"config_revision": 1})
    result = branch.repo.finish.await_args.args[-1]
    assert result["status"] == "partial"
    assert result["evolutions"][0]["action"] == "planning_deferred"
    assert enqueue.await_args.kwargs["payload"]["retry_groups"] == {NO_SKILL_KEY: ["s1", "s2"]}
    branch.candidates.create.assert_not_awaited()
    assert branch.repo.consume.await_args.kwargs["sessions"] == []


@pytest.mark.asyncio
async def test_only_explicit_stage_budget_defers_slow_planner(branch, monkeypatch):
    monkeypatch.setattr(cycle, "enqueue_command", AsyncMock())

    async def slow(**kwargs):
        await asyncio.sleep(0.04)
        return {"action": "skip", "rationale": "Finished"}

    await branch.run(slow, AsyncMock(return_value=[]))
    [record] = branch.repo.finish.await_args.args[-1]["evolutions"]
    assert record["action"] == "skip" and record["rationale"] == "Finished"

    # Shorten the test budget without changing the API's whole-second inputs.
    await branch.run(slow, AsyncMock(return_value=[]),
                     capacity=cycle.TenantCapacity(evolution_stage_timeout_seconds=0.01))
    [record] = branch.repo.finish.await_args.args[-1]["evolutions"]
    assert record["action"] == "planning_deferred"


@pytest.mark.asyncio
@pytest.mark.parametrize("minimum", [1, 3])
async def test_worker_records_the_threshold_that_admitted_or_skipped_a_single_session(branch, minimum):
    del branch.sessions[1:]
    planner = AsyncMock(return_value={"action": "skip", "rationale": "Model assessed this Session."})
    await branch.run(planner, AsyncMock(return_value=[]), config_overrides={
        "min_group_sessions": minimum, "min_group_users": minimum,
    })
    [record] = branch.repo.finish.await_args.args[-1]["evolutions"]
    assert record["evidence_counts"] == {"sessions": 1, "users": 1, "min_sessions": minimum, "min_users": minimum}
    if minimum == 1:
        planner.assert_awaited_once()
        assert record["rationale"] == "Model assessed this Session."
    else:
        planner.assert_not_awaited()
        assert record["rationale"] == "insufficient distinct Sessions for team evidence"


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_delete", [True, False])
async def test_agent_and_worker_use_same_bundle_edit_policy(branch, monkeypatch, allow_delete):
    name = "existing"
    keep = "references/guide.md"
    retired = "references/retired.md"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 1}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nPublished procedure\n",
        keep: b"# Previous guide\n",
        retired: b"# Retired note\n",
    })
    decision = {
        "action": "improve_skill",
        "rationale": "Document the verified procedure",
        "skill": {"file_changes": [
            {"path": keep, "operation": "upsert", "reason": "Add verification", "content": "# Verified procedure\n"},
            {"path": retired, "operation": "delete", "reason": "Obsolete instruction"},
        ]},
        "evidence_classification": {"team_skill": [{"claim": "Record the verification step"}]},
    }
    chat = AsyncMock(side_effect=[
        json.dumps({"type": "tool_calls", "calls": [
            {"tool": "read_bundle_file", "args": {"path": path}} for path in (keep, retired)
        ]}),
        json.dumps({"type": "final", "decision": decision}),
        '{"type":"final","decision":{"action":"skip","rationale":"Deletion is unavailable"}}',
    ])
    await branch.run(LLMSkillPlanner(SimpleNamespace(chat=chat)), AsyncMock(return_value=[]),
                     config_overrides={"bundle_allow_delete": allow_delete})

    if allow_delete:
        assert chat.await_count == 2
        written = branch.candidates.create.call_args.kwargs["bundle"]
        assert written[keep] == b"# Verified procedure\n"
        assert retired not in written
    else:
        assert chat.await_count == 3
        assert "Bundle file deletion is disabled" in chat.call_args.args[0][-1]["content"]
        branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_confirmed_native_range_can_propose_before_first_discovery(branch, monkeypatch):
    from datetime import datetime, timezone

    rule = {"skill_name": "film", "skill_id": "native-film", "connection_id": "ma", "min_version": 55}
    branch.services.extras = {}
    branch.library.get_skill.return_value = {
        "backend": "managed-agents", "skill_id": "native-film", "connection_id": "ma", "version": 59,
        "evolution_reset_at": datetime(2026, 12, 4, tzinfo=timezone.utc),
    }
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: film\ndescription: Shared tasks\n---\nOriginal procedure.",
    })
    for s in branch.sessions:
        s.update(_confirmed_ranges=[rule], business_time="2026-12-01T00:00:00+00:00")
    monkeypatch.setattr(cycle, "groups", lambda sessions: {"film": sessions})
    planner = AsyncMock(return_value={"action": "improve_skill", "skill": {"content": "Updated procedure."}})
    await branch.run(planner, AsyncMock(return_value=[{"case_id": "held-out"}]),
                     config_overrides={"ma_evidence_ranges": [rule]})
    assert branch.candidates.create.await_args.kwargs["detail"]["baseline_identity"]["skill_id"] == "native-film"
    assert branch.repo.finish.await_args.args[-1]["candidates_queued"] == 1


@pytest.mark.asyncio
async def test_explicit_ma_scope_also_filters_historical_planner_evidence(branch):
    branch.services.extras = {}
    branch.repo.evidence.return_value = [
        {"session_id": sid, "content_hash": sid, "_evidence_window": "historical",
         "execution_provenance": {"connection_id": connection}}
        for sid, connection in (("same-ma", "ma-a"), ("other-ma", "ma-b"), ("no-provenance", ""))
    ]
    planner = AsyncMock(return_value={"action": "skip"})
    await branch.run(planner, AsyncMock(return_value=[]), payload={"connection_id": "ma-a"})
    assert {s["session_id"] for s in planner.await_args.kwargs["sessions"]} == {"s1", "s2", "same-ma"}


@pytest.mark.asyncio
async def test_recent_rejections_reach_planner_context_only(branch, monkeypatch):
    skill = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {skill: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nPublished procedure\n",
    })
    rejections = [{
        "candidate_id": "rejected-1", "candidate_revision": 2, "verdict": "reject",
        "decided_at": "2026-12-01T00:00:00+00:00", "rationale": "Add the customer-only step",
        "rejection": {"category": "team_policy", "reason": "single customer evidence"},
        "changed_files": [{"path": "SKILL.md", "status": "modified"}], "diff": "+Add the customer-only step",
    }]
    branch.candidates.recent_rejections = AsyncMock(return_value=rejections)
    seen = {}

    async def planner(**kwargs):
        seen.update(kwargs["context"])
        return {"action": "improve_skill", "skill": {"content": "Published procedure\nUpdated."}}

    async def synthesizer(**kwargs):
        assert "recent_rejections" not in kwargs["evidence_context"]
        return []

    await branch.run(planner, synthesizer)
    assert seen["recent_rejections"] == rejections
    assert branch.candidates.create.await_count == 1


@pytest.mark.asyncio
async def test_planner_timeout_keeps_distilled_notes_and_finishes_cycle(branch, monkeypatch):
    name = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n",
    })
    notes = [{
        "path": "experience/example.md", "markdown": "# Example\nReview the result.",
        "sources": [{"session_id": "s1", "turn": 2}],
    }]
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=notes)}
    await branch.run_experience()
    checkpoints = {call.kwargs["key"]: call.kwargs["result"] for call in branch.repo.save_branch.call_args_list}
    assert checkpoints[f"__experience__:{name}"]["notes"] == notes
    assert branch.candidates.create.await_count == 1
    await branch.run(AsyncMock(side_effect=TimeoutError), AsyncMock(), payload={"retry_round": 2})
    assert branch.services.extras["skill_experience_distiller"].await_count == 1
    result = branch.repo.finish.call_args.args[-1]
    assert result["status"] == "partial"
    assert result["evolutions"][0]["action"] == "planning_deferred"
    assert branch.repo.consume.call_args.kwargs["sessions"] == []


@pytest.mark.asyncio
async def test_experience_is_staged_before_planning_and_waits_for_manual_publication(branch, monkeypatch):
    name = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n",
    })
    notes = [{
        "path": "experience/example.md", "markdown": "# Example\nTry this technique on long jobs.",
        "sources": [{"session_id": "s1", "turn": 2}],
    }]
    distill = AsyncMock(return_value=notes)
    branch.services.extras = {"skill_experience_distiller": distill, "session_payloads": None}
    await branch.run_experience()
    staged = branch.candidates.create.await_args.kwargs
    branch.candidates.live_for_skill.return_value = {
        "candidate_id": "candidate", "revision": 1, "base_version": 3, "status": "open",
        "detail": staged["detail"], "evaluation": {}, "decision": {},
    }
    branch.candidates.read_bundle = AsyncMock(return_value=staged["bundle"])

    async def planner(**kwargs):
        assert kwargs["context"]["experience_inputs"] == notes
        # A stale planner prompt attempting to supply an experience edit
        # cannot replace the independently produced Markdown.
        return {"action": "improve_skill", "skill": {"file_changes": [{
            "path": notes[0]["path"], "operation": "upsert", "content": "# Invented", "reason": "test",
        }]}}

    synthesizer, validation = AsyncMock(return_value=[]), AsyncMock()
    monkeypatch.setattr(cycle, "submit_validation", validation)

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def tenant_tx(tenant_id):
        yield SimpleNamespace(transaction=transaction)

    branch.services.tx.tenant_tx = tenant_tx
    await branch.run(planner, synthesizer, config_overrides={"auto_evaluate": True, "publish_mode": "automatic"})
    synthesizer.assert_not_awaited()
    validation.assert_not_awaited()
    candidate = branch.candidates.create.call_args.kwargs
    assert candidate["bundle"][notes[0]["path"]] == notes[0]["markdown"].encode()
    assert not candidate["detail"].get("replay_cases")
    assert candidate["detail"]["experience"]["sources"] == [
        {"path": notes[0]["path"], "sources": notes[0]["sources"]},
    ]
    distill.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2])
async def test_first_reference_entry_keeps_full_replay_gate(branch, monkeypatch, count):
    name = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions[:count]})
    branch.library.get_skill.return_value = {"version": 3}
    original = b"---\nname: existing\ndescription: Shared tasks\n---\nRequired workflow.\n"
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": original})
    note = {"path": "experience/example.md", "markdown": "# Example\nTry step A.",
            "sources": [{"session_id": "s1", "turn": 2}]}
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=[note])}
    await branch.run_experience()
    record = branch.repo.save_branch.call_args.kwargs["result"]
    assert record["experience"]["status"] == "candidate_created"
    bundle = branch.candidates.create.call_args.kwargs["bundle"]
    assert bundle["SKILL.md"].startswith(original)
    assert bundle[note["path"]] == note["markdown"].encode()
    assert not cycle.experience_only({"SKILL.md": original}, bundle)


@pytest.mark.asyncio
async def test_invalid_note_path_reaches_neither_candidate_nor_planner(branch, monkeypatch):
    monkeypatch.setattr(cycle, "groups", lambda sessions: {"existing": sessions})
    monkeypatch.setattr(cycle, "enqueue_command", AsyncMock())
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": b"# Existing workflow\n"})
    note = {"path": "references/outside.md", "markdown": "# Example\nAnother stage's work.",
            "sources": [{"session_id": "s1", "turn": 2}]}
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=[note])}

    await branch.run_experience()
    branch.candidates.create.assert_not_awaited()
    assert branch.repo.save_branch.call_args.kwargs["result"]["experience"]["status"] == "invalid_experience"


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [cycle.MethodologyOutputError("invalid signals array"),
                                   TimeoutError("model request budget exhausted")])
async def test_bad_evidence_preserves_other_candidates_and_leaves_inputs_unconsumed(branch, monkeypatch, error):
    entry = b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n"
    branch.library.get_skill.side_effect = lambda conn, name: {"version": 3} if name == "existing" else None
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": entry})
    async def mine(*, name, **kwargs):
        if name == "existing":
            raise error
        return []

    branch.services.extras = {"skill_methodology_miner": mine}
    monkeypatch.setattr(cycle, "groups", lambda sessions: {
        "existing": sessions, NO_SKILL_KEY: sessions,
    })
    enqueue = AsyncMock(return_value=({}, True))
    monkeypatch.setattr(cycle, "enqueue_command", enqueue)
    await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[{"case_id": "held-out"}]))

    final = branch.repo.finish.call_args.args[2]
    assert final["status"] == "partial"
    assert final["candidates_queued"] == 1
    failed = next(record for record in final["evolutions"] if record["skill_name"] == "existing")
    assert failed["action"] == "evidence_extraction_failed"
    assert failed["session_ids"] == ["s1", "s2"]
    assert branch.repo.consume.call_args.kwargs["sessions"] == []
    retry = enqueue.await_args.kwargs
    assert retry["request"]["session_ids"] == ["s1", "s2"]
    assert retry["request"]["reprocess"] is False
    assert retry["payload"]["retry_round"] == 1
    assert final["retry_job_id"] == retry["command_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_retries_preserve_explicit_selection_when_connection_is_disabled(branch, monkeypatch, manual):
    for session in branch.sessions:
        session.update(runtime={"type": "managed-agents", "connection_id": "studio"},
                       runtime_context={"source_session_id": session["session_id"]},
                       execution_fingerprint={"connection_id": "studio"})
    branch.repo.archive_evidence = AsyncMock()
    connections = AsyncMock(return_value=({"studio"}, {"studio"}))
    branch.services.extras = {"ma_connection_ids": connections}
    enqueue = AsyncMock()
    monkeypatch.setattr(cycle, "enqueue_command", enqueue)
    payload = {"actor": "scheduler", "config_revision": 1}
    if manual:
        payload.update(actor="operator", session_ids=["s1", "s2"], reprocess=True)
    await branch.run(AsyncMock(side_effect=TimeoutError), AsyncMock(), payload=payload)
    retry = enqueue.await_args.kwargs["payload"]
    assert retry["reprocess"] is manual
    connections.return_value = ({"studio"}, set())
    await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[]), payload=retry)
    if manual:
        assert branch.candidates.create.await_args.kwargs["detail"]["manual_reprocess"]["actor"] == "operator"
    else:
        branch.candidates.create.assert_not_awaited()
        assert branch.repo.archive_evidence.await_count == 2
        legacy = {**retry, "reprocess": True}
        legacy.pop("manual_retry")
        await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[]), payload=legacy)
        branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("runtime", [{}, {"type": "codex"}, {"type": "codex", "connection_id": "studio"}])
async def test_mixed_sources_do_not_skip_cross_session_synthesis(branch, runtime):
    from team_skills.evolution.source_datasets import source_connection
    branch.sessions[0].update(runtime={"type": "managed-agents", "connection_id": "studio"},
                              runtime_context={"source_session_id": "native"})
    branch.sessions[1]["runtime"] = runtime
    synth = AsyncMock(return_value=[{"case_id": "mixed"}])
    await branch.run(AsyncMock(return_value=proposal()), synth)
    synth.assert_awaited_once()
    detail = branch.candidates.create.await_args.kwargs["detail"]
    assert not source_connection({"detail": detail})
    assert detail["replay_cases"][0]["case_id"] == "mixed"


@pytest.mark.asyncio
async def test_failed_evidence_does_not_retry_past_the_round_limit(branch, monkeypatch):
    branch.library.get_skill.side_effect = lambda conn, name: {"version": 3} if name == "existing" else None
    entry = b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n"
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": entry})
    branch.services.extras = {
        "skill_methodology_miner": AsyncMock(side_effect=TimeoutError("model request budget exhausted")),
    }
    monkeypatch.setattr(cycle, "groups", lambda sessions: {"existing": sessions})
    enqueue = AsyncMock(return_value=({}, True))
    monkeypatch.setattr(cycle, "enqueue_command", enqueue)
    await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[]), payload={"retry_round": 2})
    enqueue.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("overlap", [False, True])
async def test_formal_candidate_includes_staged_note_bytes(branch, monkeypatch, overlap):
    name = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    entry = b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n"
    path = "experience/preview.md"
    published_note = b"# Preview\nInspect timing in a low cost draft."
    published = {"SKILL.md": entry, **({path: published_note} if overlap else {})}
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    notes = [{"path": "experience/example.md", "markdown": "# Example\nTry step A.",
              "sources": [{"session_id": "s1", "turn": 2}]}]
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=notes)}
    await branch.run_experience()
    staged = branch.candidates.create.await_args.kwargs
    branch.candidates.live_for_skill.return_value = {
        "candidate_id": "candidate", "revision": 1, "base_version": 3, "status": "open",
        "detail": staged["detail"], "evaluation": {}, "decision": {},
    }
    branch.candidates.read_bundle = AsyncMock(return_value=staged["bundle"])

    async def planner(**kwargs):
        assert kwargs["context"]["experience_inputs"] == notes
        return {"action": "improve_skill", "skill": {"content": "Formal rule B."}}

    synthesizer = AsyncMock(return_value=[{"case_id": "held-out"}])
    await branch.run(planner, synthesizer)
    candidate = branch.candidates.create.call_args.kwargs
    if overlap:
        assert candidate["bundle"][path] == published_note
    assert candidate["bundle"][notes[0]["path"]] == notes[0]["markdown"].encode()
    assert b"Formal rule B." in candidate["bundle"]["SKILL.md"]
    assert candidate["detail"]["replay_cases"] == [{"case_id": "held-out", "skill_ids": [name]}]
    assert candidate["detail"]["experience_batch"]["sources"] == staged["detail"]["experience_batch"]["sources"]


@pytest.mark.asyncio
async def test_missing_cross_session_cases_preserves_formal_draft_without_enqueuing_validation(branch, monkeypatch):
    planner = AsyncMock(return_value=proposal())
    synthesizer = AsyncMock(side_effect=cycle.CrossSessionCaseSynthesisError(
        "Skill Candidate requires 2 cross-Session Replay Cases; received 1"))
    submit = AsyncMock()
    monkeypatch.setattr(cycle, "submit_validation", submit)

    await branch.run(planner, synthesizer, config_overrides={"auto_evaluate": True, "publish_mode": "automatic"})

    detail = branch.candidates.create.call_args.kwargs["detail"]
    assert detail["replay_preparation"]["status"] == "unavailable"
    assert detail["replay_cases"] == []
    submit.assert_not_awaited()


@pytest.mark.asyncio
async def test_promotion_removes_existing_note_in_the_formal_replay_candidate(branch, monkeypatch):
    name, path = "existing", "experience/example.md"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    entry = "Optional: `experience/`."
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": f"---\nname: existing\ndescription: Shared tasks\n---\n{entry}\n".encode(),
        path: b"# Optional\nTry checking the handoff.",
    })
    branch.services.extras = {"skill_experience_distiller": AsyncMock(return_value=[])}
    planner = AsyncMock(return_value={"action": "improve_skill", "skill": {
        "content": f"{entry}\n\nBefore delivery, check the handoff.",
        "file_changes": [{"path": path, "operation": "delete", "reason": "Absorbed by the formal handoff rule"}],
    }})
    synthesis = AsyncMock(return_value=[{"case_id": "held-out"}])
    await branch.run(planner, synthesis, config_overrides={"bundle_allow_delete": True})
    candidate = branch.candidates.create.call_args.kwargs
    assert path not in candidate["bundle"]
    assert b"Before delivery, check the handoff." in candidate["bundle"]["SKILL.md"]
    assert candidate["detail"]["replay_cases"][0]["case_id"] == "held-out"
    assert "experience" not in candidate["detail"]


@pytest.mark.asyncio
async def test_automatic_experience_timeout_reuses_completed_windows(branch, monkeypatch):
    monkeypatch.setattr(cycle, "groups", lambda sessions: {"existing": sessions})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nOptional: `experience/`.\n",
    })
    stored = {}
    branch.repo.branch.side_effect = lambda conn, task_id, key: stored.get(key)
    branch.repo.save_branch.side_effect = lambda conn, **kw: stored.update({kw["key"]: kw["result"]})
    extract_first = AsyncMock(return_value=[])
    extract_second = AsyncMock(side_effect=[TimeoutError(), []])

    async def distill(*, checkpoint, **kwargs):
        return (await checkpoint("first", extract_first)) + (await checkpoint("second", extract_second))

    branch.services.extras = {"skill_experience_distiller": distill}
    assert (await branch.run_experience()).error_code == "experience_incomplete"
    assert branch.repo.consume_experience_sessions.await_args.kwargs["sessions"] == []
    await branch.run_experience()
    extract_first.assert_awaited_once()
    assert extract_second.await_count == 2
    assert branch.repo.consume_experience_sessions.await_args.kwargs["sessions"] == branch.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("model_valid", [True, False, "timeout"])
async def test_topic_merge_keeps_sources_and_defers_invalid_results(branch, monkeypatch, model_valid):
    name, old_path = "existing", "experience/subtitle-timing.md"
    new_path, topic = "experience/shot-cuts.md", "experience/Narration and subtitles.md"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    branch.library.get_skill.return_value = {"version": 3}
    published = {
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\n"
                    b"Optional: [Read timing](experience/subtitle-timing.md).\n",
        old_path: b"# Subtitle timing\nCheck sentence boundaries against subtitles.\n",
    }
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    retry = AsyncMock()
    monkeypatch.setattr(staging, "enqueue_command", retry)
    old, new = {"session_id": "s1", "turn": 1}, {"session_id": "s2", "turn": 2}
    branch.candidates.published_for_head.return_value = {"detail": {"experience_batch": {
        "sources": [{"path": old_path, "sources": [old]}], "incorporated": {"earlier": old_path},
    }}}

    async def compose(*, name, bundle, config, topic_paths, required_paths):
        assert old_path in bundle and new_path in bundle
        assert required_paths == {new_path}
        if model_valid == "timeout":
            raise cycle.MethodologyOutputError("Topic composition did not complete") from TimeoutError()
        return [{
            "paths": [old_path, new_path],
            "title": "Narration and subtitles",
            "markdown": "# Narration and subtitles\n\nApplicable scenarios: When timing narrated clips.\n\n"
                        "## Measure sentence boundaries\n\nAlign subtitles and shot cuts to the measured times.\n"
                        + ("" if model_valid else "\n## Measure sentence boundaries\n\nRepeated heading."),
        }]

    branch.services.extras = {
        "skill_experience_distiller": AsyncMock(return_value=[{
            "path": new_path, "markdown": "# Shot cuts\nCheck cuts against narration.\n", "sources": [new],
        }]),
        "skill_experience_topic_merger": compose,
    }
    result = await branch.run_experience()
    if not model_valid:
        assert result.error_code == "experience_incomplete"
        branch.candidates.create.assert_not_awaited()
        assert branch.repo.save_branch.await_args.kwargs["result"]["notes"]
        assert branch.repo.consume_experience_sessions.await_args.kwargs["sessions"] == []
        return
    candidate = branch.candidates.create.call_args.kwargs
    bundle, batch = candidate["bundle"], candidate["detail"]["experience_batch"]
    if model_valid == "timeout":
        assert {p for p in bundle if p.startswith("experience/")} == {old_path, new_path}
        assert new_path in batch["incorporated"].values()
        assert new_path not in batch.get("topic_paths", [])
        assert batch["sources"] == [
            {"path": old_path, "sources": [old]}, {"path": new_path, "sources": [new]},
        ]
        assert retry.await_args.kwargs["payload"]["candidate_id"] == "candidate"
        assert retry.await_args.kwargs["payload"]["merge_topics"] is True
        return
    assert {p for p in bundle if p.startswith("experience/")} == {topic}
    assert b"Applicable scenarios" in bundle[topic] and b"Narration%20and%20subtitles.md" in bundle["SKILL.md"]
    assert b"[Read timing](experience/Narration%20and%20subtitles.md)" in bundle["SKILL.md"]
    assert set(batch["incorporated"].values()) == {topic}
    assert batch["sources"] == [{"path": topic, "sources": [old, new]}]
    assert cycle.recurring_experiences(batch, bundle, branch.sessions) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("same_parent", [False, True])
async def test_covered_experience_accumulates_sources_and_routes_to_formal_replay(branch, monkeypatch, same_parent):
    name, path = "existing", "experience/handoff.md"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions})
    monkeypatch.setattr(cycle, "submit_validation", queued := AsyncMock())
    for i, session in enumerate(branch.sessions):
        session["_independent_session_id"] = f"parent-{0 if same_parent else i}"
        session["user_alias"] = ""
    historical, current = branch.sessions
    monkeypatch.setattr(cycle, "load_sessions", AsyncMock(return_value=[current]))
    branch.repo.evidence.side_effect = lambda conn, name, **options: (
        [historical] if options.get("session_ids") == ["s1"] else []
    )
    branch.library.get_skill.return_value = {"version": 3}
    markdown = "# Handoff\nVerify the artifact is accessible before delivery.\n"
    entry = "Optional: `experience/`."
    published = {"SKILL.md": f"---\nname: existing\ndescription: Shared tasks\n---\n{entry}\n".encode(),
                 path: markdown.encode()}
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    old = {"session_id": "s1", "turn": 1}
    new = {"session_id": "s2", "turn": 2}
    previous = {"candidate_id": "released", "detail": {"experience_batch": {
        "sources": [{"path": path, "sources": [old]}],
    }}}
    branch.candidates.published_for_head.return_value = previous

    branch.services.extras = {
        "skill_experience_distiller": AsyncMock(return_value=[{"path": path, "markdown": markdown, "sources": [new]}]),
    }
    await branch.run_experience()
    batch = branch.candidates.record_experience_batch.call_args.args[-1]
    previous["detail"]["experience_batch"] = batch

    async def propose(**kwargs):
        assert kwargs["context"]["recurring_experiences"] == [
            {"path": path, "independent_sessions": 2, "sources": [old, new]},
        ]
        return {"action": "improve_skill", "skill": {"content": f"{entry}\n\nVerify accessibility before delivery."},
                "evidence_classification": {"team_skill": [
                    {"experience_path": path, "supporting_session_ids": ["s1", "s2"]},
                ]}}

    planner = AsyncMock(side_effect=propose)
    synthesize = AsyncMock(return_value=[{"case_id": "held-out"}])
    await branch.run(planner, synthesize, config_overrides={"auto_evaluate": True, "publish_mode": "automatic"})
    assert branch.repo.evidence.call_args.kwargs["session_ids"] == ["s1"]
    assert batch["sources"] == [{"path": path, "sources": [old, new]}]
    if same_parent:
        planner.assert_not_awaited()
        branch.candidates.create.assert_not_awaited()
        queued.assert_not_awaited()
    else:
        branch.candidates.create.assert_awaited_once()
        candidate = branch.candidates.create.call_args.kwargs
        assert b"Verify accessibility before delivery." in candidate["bundle"]["SKILL.md"]
        assert candidate["detail"]["experience_batch"] == batch
        assert synthesize.call_args.kwargs["evidence_context"]["recurrence_replay_guidance"]
        assert queued.call_args.kwargs["mode"] == "evaluate"


@pytest.mark.asyncio
async def test_detached_cloud_skill_does_not_distill_historical_sessions(branch, monkeypatch):
    name = "proxy-guided-video"
    connection = "video-studio-local-composer"
    for session in branch.sessions:
        session["runtime"] = {"type": "managed-agents", "connection_id": connection}
    monkeypatch.setattr(cycle, "groups", lambda value: {name: value})
    branch.library.get_skill.return_value = {
        "version": 19, "backend": "managed-agents", "skill_id": "cloud-skill",
        "connection_id": connection, "agents": [],
    }
    branch.library.read_version_bundle = AsyncMock(return_value={"SKILL.md": b"# Historical Skill"})
    distill = AsyncMock(return_value=[])
    branch.services.extras = {"skill_experience_distiller": distill}

    await branch.run_experience()

    distill.assert_not_awaited()
    assert branch.repo.finish.await_args.args[-1]["skills"][name]["status"] == "skill_unmounted"
    branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_topics_only_can_start_from_published_bundle_without_an_open_candidate(branch):
    name = "existing"
    head = {"name": name, "version": 3}
    branch.library.get_skill.return_value = {"version": 3}
    paths = ["experience/overview.md", "experience/details.md"]
    published = {
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\n",
        paths[0]: b"# Overview\nMeasure the frame boundaries.\n",
        paths[1]: b"# Details\nMeasure the subtitle offsets.\n",
    }
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    branch.services.extras = {"skill_experience_topic_merger": AsyncMock(return_value=[{
        "paths": paths, "title": "Subtitle timing",
        "markdown": "# Subtitle timing\n\nApplicable scenarios: Narrated video.\n\n"
                    "## Align timing to frames\n\nCheck offsets and frame boundaries.\n",
    }])}
    config = SkillsModuleConfig(1, {})
    _, status, bundle, _, _ = await staging.stage_distilled_experience(
        SimpleNamespace(tenant_id="default", task_id="maintenance"), branch.services,
        library=branch.library, head=head, published=published, notes=[], config=config,
        limits=config.bundle_limits, actor="tester", topics_only=True,
    )
    assert status == "candidate_created"
    assert "experience/Subtitle timing.md" in bundle
    assert not set(paths) & bundle.keys()
    assert branch.candidates.create.await_args.kwargs["base_version"] == 3


@pytest.mark.asyncio
async def test_topics_only_revises_the_open_candidate_without_new_notes(branch):
    name = "existing"
    head = {"name": name, "version": 3}
    branch.library.get_skill.return_value = {"version": 3}
    published = {"SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\n"
                            b"Optional: `experience/`.\n"}
    paths = ["experience/cuts.md", "experience/timing.md"]
    current = {**published, paths[0]: b"# Cuts\nMeasure frame boundaries.\n",
               paths[1]: b"# Timing\nMeasure the subtitle offsets.\n"}
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    branch.candidates.live_for_skill.return_value = {
        "candidate_id": "candidate", "revision": 5, "base_version": 3, "status": "open",
        "detail": {}, "decision": {}, "validate_task_id": "",
    }
    branch.candidates.read_bundle = AsyncMock(return_value=current)
    branch.candidates.rebase = AsyncMock(return_value={"candidate_id": "candidate", "revision": 6})
    branch.services.extras = {"skill_experience_topic_merger": AsyncMock(return_value=[{
        "paths": paths, "title": "Subtitle timing",
        "markdown": "# Subtitle timing\n\nApplicable scenarios: Narrated video.\n\n"
                    "## Align timing to frames\n\nCheck offsets and frame boundaries.\n",
    }])}
    config = SkillsModuleConfig(1, {})
    _, status, bundle, _, _ = await staging.stage_distilled_experience(
        SimpleNamespace(tenant_id="default", task_id="maintenance"), branch.services,
        library=branch.library, head=head, published=published, notes=[], config=config,
        limits=config.bundle_limits, actor="tester", topics_only=True,
    )
    assert status == "merged_into_candidate"
    assert "experience/Subtitle timing.md" in bundle
    assert not set(paths) & bundle.keys()
    assert branch.candidates.rebase.await_args.kwargs["item"]["revision"] == 5
    branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_topic_retry_does_not_merge_into_a_replacement_candidate(branch):
    head = {"name": "existing", "version": 3}
    published = {"SKILL.md": b"# A skill with no extra notes"}
    config = SkillsModuleConfig(1, {})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value=published)
    branch.candidates.live_for_skill.return_value = {
        "candidate_id": "new", "revision": 1, "base_version": 3, "status": "open",
        "detail": {}, "decision": {}, "validate_task_id": "",
    }
    branch.candidates.read_bundle = AsyncMock(return_value=published)
    branch.candidates.rebase = AsyncMock()
    composer = AsyncMock()
    branch.services.extras = {"skill_experience_topic_merger": composer}

    _, status, _, _, _ = await staging.stage_distilled_experience(
        SimpleNamespace(tenant_id="default", task_id="retry"), branch.services,
        library=branch.library, head=head, published=published, notes=[], config=config,
        limits=config.bundle_limits, actor="tester", topics_only=True, candidate_id="old",
    )
    assert status == "candidate_replaced"
    composer.assert_not_awaited()
    branch.candidates.rebase.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("provisional_failed", [False, True])
async def test_worker_uses_corroborated_method_for_candidate_and_replay_without_auto_publish(
    branch, monkeypatch, provisional_failed,
):
    for index, source in enumerate(branch.sessions, 1):
        # Non-MA proposals still synthesize held-out cases in parallel with planning.
        source.update(user_alias=f"unknown.{index}", runtime={"type": "codex"})
    methods = [{
        "methodology_id": "method-1", "identity_scope": "cross_session_identity_unknown",
        "when": "A repeated request", "procedure": "Check handoff before delivery", "acceptance": "Confirm files",
        "evidence": [{"session_id": sid, "turn": 2, "quote": "Check files"} for sid in ("s1", "s2")],
    }]
    discover = AsyncMock(return_value=methods)
    branch.services.extras = {"skill_methodology_miner": discover}
    queued = AsyncMock()
    monkeypatch.setattr(cycle, "submit_validation", queued)
    monkeypatch.setattr(cycle, "RESOURCE_HEARTBEAT_SECONDS", 0.01)
    provisional_finished = asyncio.Event()
    synthesis_calls = []

    async def planner(**kwargs):
        assert kwargs["context"]["corroborated_methodologies"] == methods
        if provisional_failed:
            await provisional_finished.wait()
            await asyncio.sleep(0.02)
        result = proposal()
        result["evidence_classification"]["team_skill"] = [{
            "methodology_id": "method-1", "supporting_session_ids": ["s1", "s2"],
        }]
        return result

    async def synthesize(**kwargs):
        assert kwargs["candidate_skill"] == {}
        assert kwargs["evidence_context"]["corroborated_methodologies"] == methods
        require_coverage = kwargs["evidence_context"]["require_methodology_coverage"]
        synthesis_calls.append(require_coverage)
        if provisional_failed and not require_coverage:
            provisional_finished.set()
            raise cycle.CrossSessionCaseSynthesisError("provisional cases did not ground the method")
        return [{"case_id": "held-out", "provenance": {"methodology_id": "method-1"}}]

    @asynccontextmanager
    async def conn_transaction():
        yield

    @asynccontextmanager
    async def tenant_tx(tenant_id):
        yield SimpleNamespace(transaction=conn_transaction)

    branch.services.tx.tenant_tx = tenant_tx
    await branch.run(planner, synthesize, config_overrides={"auto_evaluate": True, "publish_mode": "automatic"})
    detail = branch.candidates.create.call_args.kwargs["detail"]
    assert detail["generation"] == {"actor": "evolution", "command_id": "evolve"}
    assert detail["selected_methodology_ids"] == ["method-1"]
    assert detail["replay_cases"][0]["provenance"]["methodology_id"] == "method-1"
    assert detail["identity_limited"] is True
    assert queued.call_args.kwargs["mode"] == "evaluate"
    assert synthesis_calls == ([False, True] if provisional_failed else [False])


@pytest.mark.asyncio
async def test_worker_replaces_operator_seed_from_published_bundle(branch, monkeypatch):
    skill = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {skill: sessions})
    branch.library.get_skill.return_value = {"version": 1}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nPublished procedure\n",
        "runtime/helper.bin": b"\x00preserve",
    })
    operator_seed = {
        "candidate_id": "manual", "skill_name": skill, "revision": 2, "status": "open", "base_version": 1,
        "detail": {"rollforward_method": "operator proposal"}, "evaluation": {},
    }
    branch.candidates.list.return_value = ([operator_seed], 1)
    branch.candidates.live_for_skill.return_value = operator_seed
    branch.candidates.events = AsyncMock(return_value=[{"kind": "created", "actor": "manual-methodology-reprocess"}])
    branch.candidates.read_bundle = AsyncMock(side_effect=AssertionError("operator proposal must not be read"))
    branch.candidates.archive_for_skill = AsyncMock()

    async def planner(**kwargs):
        assert "Published procedure" in kwargs["current"]["content"]
        assert kwargs["candidate_reader"] is None
        assert kwargs["context"]["active_candidate_job_id"] == ""
        return {"action": "improve_skill", "skill": {"content": "Worker procedure"}}

    await branch.run(planner, AsyncMock(return_value=[]))
    branch.candidates.archive_for_skill.assert_awaited_once()
    written = branch.candidates.create.call_args.kwargs
    assert b"Worker procedure" in written["bundle"]["SKILL.md"]
    assert written["bundle"]["runtime/helper.bin"] == b"\x00preserve"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["repair", "unrelated", "methodology"])
async def test_worker_routes_anonymous_delivery_evidence(branch, monkeypatch, mode):
    skill = "existing"
    monkeypatch.setattr(cycle, "groups", lambda sessions: {skill: sessions})
    branch.library.get_skill.return_value = {"version": 1}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Shared tasks\n---\nPublished procedure\n",
        "run.py": b"raise ValueError('blocked')\n",
    })
    for index, source in enumerate(branch.sessions, 1):
        source.update(
            user_alias=f"unknown.{index}", runtime={"type": "managed-agents", "connection_id": "ma"},
            runtime_context={"source_session_id": f"native-{index}"},
            turns=[{
                "prompt_text": "Deliver the final video" + ("" if mode == "repair" else f" for scene {index}"),
                "tool_calls": [{"id": "call", "function": {
                    "arguments": {"command": "python /mnt/skills/existing/run.py"},
                }}],
                "tool_results": [{"tool_call_id": "call", "has_error": False,
                                  "content": 'Traceback (most recent call last):\n'
                                             '  File "/mnt/skills/existing/run.py", line 1\n'
                                             'ValueError: blocked\n'}],
            }],
        )
    queued = AsyncMock()
    monkeypatch.setattr(cycle, "submit_validation", queued)
    methods = [{
        "methodology_id": "method-1", "identity_scope": "cross_session_identity_unknown",
        "when": "Publishing a requested video", "procedure": "Verify handoff", "acceptance": "Open the final file",
        "evidence": [{"session_id": sid, "turn": 1, "quote": "Deliver the final video"} for sid in ("s1", "s2")],
    }]
    discover = AsyncMock(return_value=methods)
    branch.services.extras = {"skill_methodology_miner": discover}

    @asynccontextmanager
    async def tenant_tx(tenant_id):
        @asynccontextmanager
        async def transaction():
            yield
        yield SimpleNamespace(transaction=transaction)

    branch.services.tx.tenant_tx = tenant_tx
    model = SimpleNamespace(chat=AsyncMock(return_value=(
        '{"action":"improve_skill","rationale":"Repeated failure","supporting_session_ids":["s1","s2"],'
        '"edits":[{"path":"run.py","old":"raise ValueError","new":"print"}]}'
    )))

    async def fallback(*args, **kwargs):
        assert kwargs["evolution_context"]["corroborated_methodologies"] == methods
        result = {"action": "improve_skill", "skill": {"content": "Verify handoff before reporting completion."}}
        if mode == "methodology":
            result["evidence_classification"] = {"team_skill": [{
                "methodology_id": "method-1", "supporting_session_ids": ["s1", "s2"],
            }]}
        return result

    if mode != "repair":
        model.chat.return_value = '{"action":"skip"}'
    fallback_mock = AsyncMock(side_effect=fallback)
    monkeypatch.setattr(execute, "evolve_skill_from_sessions", fallback_mock)

    synthesize = AsyncMock(side_effect=AssertionError("MA source Dataset owns Replay synthesis"))
    await branch.run(LLMSkillPlanner(model), synthesize,
                     config_overrides={"auto_evaluate": True, "publish_mode": "automatic"})
    # Identical reruns can establish a reproducible script failure only.
    assert discover.await_count == (0 if mode == "repair" else 1)
    model.chat.assert_awaited_once()
    synthesize.assert_not_awaited()
    assert fallback_mock.await_count == (0 if mode == "repair" else 1)
    if mode == "unrelated":
        branch.candidates.create.assert_not_awaited()
        queued.assert_not_awaited()
        return
    created = branch.candidates.create.call_args.kwargs
    assert created["detail"]["identity_limited"] is True
    if mode == "methodology":
        assert created["detail"]["selected_methodology_ids"] == ["method-1"]
        assert created["bundle"]["run.py"] == b"raise ValueError('blocked')\n"
    else:
        assert created["bundle"]["run.py"] == b"print('blocked')\n"
    assert created["detail"]["replay_cases"] == []
    assert queued.call_args.kwargs["mode"] == "evaluate"


@pytest.mark.asyncio
async def test_ma_with_attachments_queues_source_validation_without_text_gate(branch, monkeypatch):
    for s in branch.sessions:
        s.update(runtime={"type": "managed-agents", "connection_id": "studio"},
                 runtime_context={"source_session_id": s["session_id"]},
                 turns=[{"prompt_text": "Review the file", "attachments": [{"name": "input.txt"}]}])
    monkeypatch.setattr(cycle, "submit_validation", submit := AsyncMock())
    synthesize = AsyncMock(side_effect=cycle.CrossSessionCaseSynthesisError("text only"))
    await branch.run(AsyncMock(return_value=proposal()), synthesize, config_overrides={"auto_evaluate": True})
    synthesize.assert_not_awaited()
    submit.assert_awaited_once()
    assert "replay_preparation" not in branch.candidates.create.call_args.kwargs["detail"]


@pytest.mark.asyncio
async def test_group_limit_starts_independent_planners_and_retains_their_checkpoints(branch, monkeypatch):
    monkeypatch.setattr(cycle, "groups", lambda sessions: {name: sessions for name in ("first", "second", "third")})
    connection_ids = AsyncMock(return_value=(set(), set()))
    branch.services.extras = {"ma_connection_ids": connection_ids}
    started, release = set(), asyncio.Event()
    two_started = asyncio.Event()

    async def planner(**kwargs):
        name = kwargs["name"]
        started.add(name)
        if len(started) == 2:
            two_started.set()
        await release.wait()
        result = proposal()
        result["skill"]["name"] = name
        return result

    async def synthesizer(**kwargs):
        return []

    running = asyncio.create_task(branch.run(planner, synthesizer, parallel_groups=2))
    try:
        await asyncio.wait_for(two_started.wait(), timeout=0.5)
        assert started == {"first", "second"}
        branch.candidates.create.assert_not_awaited()
        release.set()
        await asyncio.wait_for(running, timeout=1)
        assert started == {"first", "second", "third"}
        assert branch.repo.save_branch.await_count == 3
        connection_ids.assert_awaited_once()
        assert connection_ids.await_args.kwargs["conn"] is not None
        branch.repo.consume.assert_awaited_once()
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.asyncio
async def test_create_group_resolves_existing_skill_and_preserves_complete_runtime_bundle(branch):
    files = {
        "SKILL.md": b"---\nname: existing\ndescription: Use for runtime tasks\n---\nOriginal steps\n",
        "runtime/render.mjs": b"export const preserved = true;\n",
        "config/media.json": b'{"fixed":true}\n',
    }
    branch.library.list_skills.return_value = [{"name": "existing"}]
    branch.library.get_skill.side_effect = lambda conn, name: {"version": 7} if name == "existing" else None
    branch.library.read_version_bundle = AsyncMock(return_value=files)

    async def planner(**kwargs):
        return {"action": "create_skill", "skill": {
            "name": "existing", "description": "Use for runtime tasks", "content": "Improved steps",
        }}

    async def synthesizer(**kwargs):
        return []

    await branch.run(planner, synthesizer)
    written = branch.candidates.create.call_args.kwargs
    assert written["base_version"] == 7 and written["proposed_action"] == "update"
    assert written["bundle"]["runtime/render.mjs"] == files["runtime/render.mjs"]
    assert written["bundle"]["config/media.json"] == files["config/media.json"]
    assert b"Improved steps" in written["bundle"]["SKILL.md"]
    assert written["detail"]["bundle_diff"]["before_tree_sha256"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["planner", "dataset"])
async def test_both_start_before_either_finishes_and_join_before_candidate_write(branch, first):
    started = {key: asyncio.Event() for key in ("planner", "dataset")}
    release = {key: asyncio.Event() for key in started}
    finished = {key: asyncio.Event() for key in started}
    seen = {}

    async def planner(**kwargs):
        started["planner"].set()
        await release["planner"].wait()
        finished["planner"].set()
        return proposal()

    async def synthesizer(**kwargs):
        seen.update(kwargs)
        started["dataset"].set()
        await release["dataset"].wait()
        finished["dataset"].set()
        return [{"case_id": "held-out", "skill_ids": [kwargs["skill_name"]]}]

    running = asyncio.create_task(branch.run(planner, synthesizer))
    try:
        await asyncio.wait_for(
            asyncio.gather(*(event.wait() for event in started.values())), timeout=0.5,
        )
        assert seen["sessions"] == branch.sessions
        assert not seen.get("candidate_skill")
        assert "candidate-only claim" not in str(seen)
        release[first].set()
        await asyncio.wait_for(finished[first].wait(), timeout=0.5)
        branch.candidates.create.assert_not_awaited()
        release["dataset" if first == "planner" else "planner"].set()
        await asyncio.wait_for(running, timeout=0.5)
        detail = branch.candidates.create.call_args.kwargs["detail"]
        assert detail["replay_cases"][0]["skill_ids"] == ["new-skill"]
        branch.repo.consume.assert_awaited_once()
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.asyncio
async def test_skip_cancels_unneeded_dataset_generation(branch):
    dataset_started, dataset_cancelled = asyncio.Event(), asyncio.Event()

    async def planner(**kwargs):
        await asyncio.wait_for(dataset_started.wait(), timeout=0.5)
        return {"action": "skip", "rationale": "No shared Skill change"}

    async def synthesizer(**kwargs):
        dataset_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            dataset_cancelled.set()

    await asyncio.wait_for(branch.run(planner, synthesizer), timeout=1)
    assert dataset_cancelled.is_set()
    branch.candidates.create.assert_not_awaited()
    branch.repo.consume.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["planner", "dataset"])
async def test_failure_leaves_no_candidate_or_consumed_evidence(branch, failure):
    dataset_started, dataset_stopped = asyncio.Event(), asyncio.Event()

    async def planner(**kwargs):
        await asyncio.wait_for(dataset_started.wait(), timeout=0.5)
        if failure == "planner":
            raise RuntimeError("planner failed")
        return proposal()

    async def synthesizer(**kwargs):
        dataset_started.set()
        try:
            if failure == "dataset":
                raise RuntimeError("dataset failed")
            await asyncio.Event().wait()
        finally:
            dataset_stopped.set()

    with pytest.raises(RuntimeError, match=f"{failure} failed"):
        await asyncio.wait_for(branch.run(planner, synthesizer), timeout=1)
    assert dataset_stopped.is_set()
    branch.candidates.create.assert_not_awaited()
    branch.repo.consume.assert_not_awaited()
    branch.repo.save_branch.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_worker_stops_both_model_branches(branch):
    started = [asyncio.Event(), asyncio.Event()]
    stopped = [asyncio.Event(), asyncio.Event()]

    async def blocked(index):
        started[index].set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped[index].set()

    running = asyncio.create_task(branch.run(lambda **kw: blocked(0), lambda **kw: blocked(1)))
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in started)), timeout=0.5)
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    assert all(event.is_set() for event in stopped)
    branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_dataset_failure_cancels_a_still_running_planner(branch):
    planner_started, planner_stopped = asyncio.Event(), asyncio.Event()

    async def planner(**kwargs):
        planner_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            planner_stopped.set()

    async def synthesizer(**kwargs):
        await planner_started.wait()
        raise RuntimeError("dataset failed")

    with pytest.raises(RuntimeError, match="dataset failed"):
        await asyncio.wait_for(branch.run(planner, synthesizer), timeout=1)
    assert planner_stopped.is_set()
    branch.repo.consume.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("lease_lost", [False, True])
async def test_long_running_branches_renew_resource_lease_or_stop(branch, monkeypatch, lease_lost):
    monkeypatch.setattr(cycle, "RESOURCE_HEARTBEAT_SECONDS", 0.01)
    renewed = asyncio.Event()

    async def heartbeat(*args, **kwargs):
        renewed.set()
        return not lease_lost

    branch.guard.heartbeat.side_effect = heartbeat

    async def planner(**kwargs):
        await renewed.wait()
        return proposal()

    async def synthesizer(**kwargs):
        return []

    # _cycle also renews before loading a group; only release the planner
    # after the heartbeat issued while the model is running.
    calls = 0

    async def counted_heartbeat(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls > 1:
            return await heartbeat(*args, **kwargs)
        return True

    branch.guard.heartbeat.side_effect = counted_heartbeat
    if lease_lost:
        with pytest.raises(RuntimeError, match="resource lease lost"):
            await asyncio.wait_for(branch.run(planner, synthesizer), timeout=1)
        branch.candidates.create.assert_not_awaited()
    else:
        await asyncio.wait_for(branch.run(planner, synthesizer), timeout=1)
        branch.candidates.create.assert_awaited_once()
    assert calls > 1


def test_pipeline_forks_dataset_from_evidence_and_joins_at_validation():
    graph = pipeline_graph({})
    edges = {(edge["from"], edge["to"]) for edge in graph["edges"]}
    assert ("group", "dataset_synthesis") in edges
    assert {("group", "distill_experience"), ("group", "evolve_skill")} <= edges
    assert ("distill_experience", "evolve_skill") not in edges
    assert not any(
        (stage, "dataset_synthesis") in edges for stage in ("evolve_skill", "create_skill", "merge")
    )
    assert {
        ("evolve_skill", "validate"), ("create_skill", "validate"),
        ("merge", "validate"), ("dataset_synthesis", "validate"),
    } <= edges
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes["merge"]["conditional"]
    assert nodes["validate"]["join"] == "all"
    assert not nodes["dataset_synthesis"].get("conditional")


@pytest.mark.asyncio
async def test_pending_merge_calls_merge_stage_then_reuses_same_unpublished_target(branch):
    items = {
        name: {"candidate_id": name, "skill_name": name, "revision": 1, "status": "open",
               "base_version": 0, "tree_sha256": name, "detail": {}}
        for name in ("first", "second")
    }
    bundles = {
        name: {"SKILL.md": f"---\nname: {name}\ndescription: Same capability\n---\n{name}".encode(),
               f"{name}.py": name.encode()}
        for name in items
    }
    branch.candidates.list.side_effect = lambda *args, **kw: (
        [dict(i) for i in items.values() if i["status"] == "open"],
        sum(i["status"] == "open" for i in items.values()),
    )
    branch.candidates.require = AsyncMock(side_effect=lambda conn, ident: dict(items[ident]))
    branch.candidates.read_bundle = AsyncMock(side_effect=lambda conn, ident: dict(bundles[ident]))
    branch.candidates.live_for_skill.side_effect = lambda conn, name: items.get(name)
    branch.candidates.lock_merge_inputs = AsyncMock()
    seen = []

    async def write(conn, **kwargs):
        seen.append(kwargs)
        item = items[kwargs["skill_name"]]
        item["revision"] += 1
        bundles[item["candidate_id"]] = kwargs["bundle"]
        return dict(item)

    async def finish(conn, **kwargs):
        for source in kwargs["inputs"][1:]:
            items[source["candidate_id"]]["status"] = "archived"

    branch.candidates.create.side_effect = write
    branch.candidates.finish_merge = AsyncMock(side_effect=finish)

    class Planner:
        async def __call__(self, **kwargs):
            cards = kwargs["context"]["pending_candidates"]
            if len(cards) == 2:
                return {"action": "merge_skill", "target_candidate_id": "first",
                        "source_candidate_ids": ["second"]}
            return {"action": "improve_skill", "target_candidate_id": "first",
                    "skill": {"name": "first", "content": "Next refinement"}}

        merge = AsyncMock(return_value={"name": "first", "content": "Consolidated method"})

    async def synthesizer(**kwargs):
        assert "pending_candidates" not in kwargs["evidence_context"]
        assert "Consolidated method" not in str(kwargs)
        return []

    planner = Planner()
    await branch.run(planner, synthesizer)
    assert seen[0]["base_version"] == 0
    assert seen[0]["bundle"]["first.py"] == b"first"
    assert seen[0]["bundle"]["second.py"] == b"second"
    assert items["second"]["status"] == "archived" and items["first"]["revision"] == 2
    await branch.run(planner, synthesizer)
    assert items["first"]["revision"] == 3 and set(items) == {"first", "second"}
    assert b"Next refinement" in bundles["first"]["SKILL.md"]
    planner.merge.assert_awaited_once()


@pytest.mark.asyncio
async def test_candidate_decoded_once_for_checks_and_persistence(branch, monkeypatch):
    from unittest.mock import Mock

    from team_skills.library import bundle

    monkeypatch.setattr(bundle, "decode_bundle_payload", decode := Mock(wraps=bundle.decode_bundle_payload))
    await branch.run(AsyncMock(return_value=proposal()), AsyncMock(return_value=[{"case_id": "held-out"}]))
    decode.assert_called_once()
    branch.candidates.create.assert_awaited_once()
    assert branch.candidates.create.call_args.kwargs["detail"]["static_validation"]["passed"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["changed", "missing", "opted_out"])
async def test_unverified_original_cannot_support_recurrence(branch, monkeypatch, failure):
    from team_skills.evolution.experience import recurrence

    old, current = branch.sessions
    old["_evidence_window"] = "historical"
    path = "experience/test.md"
    batch = {"sources": [{"path": path, "sources": [{"session_id": s["session_id"]} for s in branch.sessions]}]}
    leads = recurrence.recurring_experiences(batch, {path: b"text"}, branch.sessions)
    row = {**old, "content_hash": "changed" if failure == "changed" else old["content_hash"]}
    monkeypatch.setattr(recurrence.SessionQueries, "evolution_page", AsyncMock(return_value=[row]))
    load = AsyncMock(return_value=[], side_effect=FileNotFoundError if failure == "missing" else None)
    monkeypatch.setattr(recurrence, "load_sessions", load)
    planning = await recurrence.read_originals(SimpleNamespace(tenant_id="default"), branch.services,
                                               branch.sessions, leads, None)
    assert planning == [current]
    assert not recurrence.recurring_experiences(batch, {path: b"text"}, planning)
    if failure == "changed":
        load.assert_not_awaited()


@pytest.mark.asyncio
async def test_no_enabled_ma_connection_excludes_older_evidence(branch):
    from team_skills.evolution.experience import recurrence

    old, current = branch.sessions
    old.update(_evidence_window="historical", execution_fingerprint={"connection_id": "paused"},
               execution_provenance={"type": "managed-agents", "connection_id": "paused"})
    branch.repo.evidence.return_value = [old]
    batch = {"sources": [{"sources": [{"session_id": old["session_id"]}]}]}
    args = SimpleNamespace(tenant_id="default"), branch.services, branch.repo, "test", [current], batch
    assert await recurrence.add_historical_sources(*args, set()) == [current]
    assert await recurrence.add_historical_sources(*args, None) == [current, old]


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_research_uses_checkpoint_and_cannot_grade_or_auto_publish_its_proposal(branch, monkeypatch, enabled):
    methods = [{"methodology_id": "method-1", "identity_scope": "cross_user",
                "evidence": [{"session_id": sid} for sid in ("s1", "s2")]}]
    branch.services.extras = {"skill_methodology_miner": AsyncMock(return_value=methods)}
    sources = [{"methodology_id": "method-1", "url": "https://doi.org/10.1234/example"}]
    research = AsyncMock(return_value=sources)
    monkeypatch.setattr(cycle, "research", research)
    queue = AsyncMock()
    monkeypatch.setattr(cycle, "submit_validation", queue)

    async def planner(**kwargs):
        assert kwargs["context"].get("external_research") == (sources if enabled else None)
        assert kwargs["context"].get("research_goal") == ("可复用到新案例" if enabled else None)
        result = proposal()
        result["evidence_classification"]["team_skill"] = [{
            "methodology_id": "method-1", "supporting_session_ids": ["s1", "s2"],
        }]
        return result

    async def synthesize(**kwargs):
        assert "external_research" not in kwargs["evidence_context"]
        assert "research_goal" not in kwargs["evidence_context"]
        return [{"case_id": "held-out", "provenance": {"methodology_id": "method-1"}}]

    await branch.run(planner, synthesize, config_overrides={
        "auto_evaluate": True, "publish_mode": "automatic", "research_enabled": enabled,
        "research_goal": "可复用到新案例",
    })
    assert research.await_count == int(enabled)
    assert queue.await_args.kwargs["mode"] == ("evaluate" if enabled else "auto")
    keys = {call.kwargs["key"] for call in branch.repo.save_branch.await_args_list}
    assert ("__external_research__" in keys) == enabled


@pytest.mark.asyncio
async def test_existing_skill_research_is_separate_by_target_and_requires_local_evidence(branch, monkeypatch):
    monkeypatch.setattr(cycle, "groups", lambda sessions: {"existing": sessions})
    branch.library.get_skill.return_value = {"version": 3}
    branch.library.read_version_bundle = AsyncMock(return_value={
        "SKILL.md": b"---\nname: existing\ndescription: Make a film\n---\nFilm workflow\n",
    })
    methods = [{"methodology_id": "method-1", "identity_scope": "cross_user",
                "evidence": [{"session_id": sid} for sid in ("s1", "s2")]}]
    branch.services.extras = {"skill_methodology_miner": AsyncMock(return_value=methods)}
    research = AsyncMock(return_value=[{"methodology_id": "method-1", "procedure": "Research suggestion"}])
    monkeypatch.setattr(cycle, "research", research)
    planner = AsyncMock(return_value={"action": "improve_skill", "skill": {"content": "Unsupported external rule"}})
    await branch.run(planner, AsyncMock(return_value=[]), config_overrides={"research_enabled": True})
    assert research.await_args.kwargs["skill"] == "existing"
    assert planner.await_args.kwargs["context"]["external_research"]
    assert "__external_research__:existing" in {call.kwargs["key"] for call in branch.repo.save_branch.await_args_list}
    branch.candidates.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_corroborated_research_is_materialized_in_candidate_entry_not_only_context(branch, monkeypatch):
    method = {"methodology_id": "method-1", "identity_scope": "cross_user",
              "evidence": [{"session_id": sid} for sid in ("s1", "s2")]}
    branch.services.extras = {"skill_methodology_miner": AsyncMock(return_value=[method])}
    supported = {"methodology_id": "method-1", "review": "checked", "topic": "首屏",
                 "skill_title": "先做对照", "skill_rule": "保持相同输入，换一组数据后复测。"}
    corroboration = {**supported, "skill_title": "重新对比", "limit": "只适用于可比输入"}
    unrelated = {**supported, "methodology_id": "other", "skill_rule": "无关建议"}
    research = AsyncMock(return_value=[supported, unrelated, corroboration])
    monkeypatch.setattr(cycle, "research", research)
    answer = proposal()
    answer["evidence_classification"]["team_skill"] = [
        {"methodology_id": "method-1", "supporting_session_ids": ["s1", "s2"]}]
    cases = [{"case_id": "held-out", "provenance": {"methodology_id": "method-1"}}]
    await branch.run(AsyncMock(return_value=answer), AsyncMock(return_value=cases),
                     config_overrides={"research_enabled": True, "auto_evaluate": False})
    saved = branch.candidates.create.await_args.kwargs
    text = saved["bundle"]["SKILL.md"].decode()
    assert text.count(supported["skill_rule"]) == 1 and "无关建议" not in text
    link, = saved["detail"]["research_links"]
    assert link["sources"] == [supported, corroboration] and link["ids"] == [1, 3]
    assert corroboration["limit"] not in text
