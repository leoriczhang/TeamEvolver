import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from session_ingestion.commands import accept
from session_ingestion.conversation import assemble, identity, revision
from session_ingestion.handlers import SessionIngestionDeps, register_handlers
from session_ingestion.payloads import SessionPayloads
from session_ingestion.queries import SessionQueries
from session_ingestion.schemas import IngestionTaskPayload, session_payload_hash
from session_ingestion.stages import SessionStages
from team_skills.evolution.repository import EvolutionRepository
from teamevolver.config_runtime import ConfigRepository
from teamevolver.runtime.services import build_services
from teamevolver.runtime.worker import process_once
from teamevolver.tenants.registry import TenantContext, reset_current_tenant, set_current_tenant


def test_late_child_batches_only_merge_when_the_parent_and_overlapping_evidence_match():
    user, runtime, source = "alice", "claude-code", "a" * 64
    owner = identity(user, runtime, source)
    main = {"client_turn_id": "b" * 64, "timestamp": "2026-12-28T02:00:00Z", "prompt_text": "Delegate",
            "response_text": "Reported", "tool_calls": [{"id": "spawn"}]}
    one = {"session_thread_id": "child1", "timestamp": "2026-12-28T02:00:02Z", "response_text": "verified"}
    two = {"session_thread_id": "child2", "timestamp": "2026-12-28T02:00:03Z", "response_text": "verified"}

    def run(turns):
        docs = {str(index): {"runtime": {"type": runtime}, "runtime_context": {"client_source_id": source},
                             "turns": [turn]} for index, turn in enumerate(turns)}
        inputs = [{"session_id": key, "content_ref": key, "content_hash": session_payload_hash(doc)}
                  for key, doc in docs.items()]
        manifest = {"inputs": inputs, "runtime": runtime, "source": source}
        payload = IngestionTaskPayload("session-ingestion.v1", "push", "cv_fixture", "alpha", "", user, "",
                                       pull={"client_conversation": owner, "revision": revision(inputs)})
        return assemble(payload, manifest, docs.__getitem__)["turns"]

    out, = run([main, {**main, "agent_threads": [one]}, {**main, "agent_threads": [one, two]}])
    assert len(out["archive_sources"]) == 3
    assert [t["session_thread_id"] for t in out["agent_threads"]] == ["child1", "child2"]
    unavailable = {**main, "capture": {"source": "native-trajectory", "status": "partial",
                                      "unpaired_tool_calls": 0, "gaps": ["delegated-trace-unavailable"]}}
    filled, = run([unavailable, {**main, "agent_threads": [one]}])
    assert "capture" not in filled and len(filled["archive_sources"]) == 2
    conflicting = [{**main, "agent_threads": [one]},
                   {**main, "agent_threads": [{**one, "response_text": "changed"}]}]
    assert len(run(conflicting)) == 2
    assert len(run([main, {**main, "response_text": "changed", "agent_threads": [one]}])) == 2


@pytest.mark.postgres
@pytest.mark.parametrize("opt_out", [False, True], ids=["contributes", "opted-out"])
def test_whole_conversation_is_the_model_and_skill_input_including_late_turns(pg_env, opt_out):
    tx, tenant, source = pg_env.tx, "alpha", "b" * 64
    calls = []
    store = SessionPayloads(tx)

    async def judge(doc):
        calls.append([t["prompt_text"] for t in doc["turns"]])
        doc.update(value_judge={"decision": "valuable", "mode": "merged"}, _summary="one workflow",
                   _judge_scores={"source": "llm", "overall_score": 9})
        return doc["value_judge"]

    async def trace(doc):
        return []

    async def no_split(*args):
        pytest.fail("native conversation should not split at upload or topic boundaries")

    runner = SessionStages(store, no_split, judge, trace)
    services = build_services(role="worker", tx=tx, handlers=register_handlers(), extras={
        "config_repo": ConfigRepository(tx), "session_payloads": store,
        "session_ingestion": SessionIngestionDeps(payloads=store, stage_runner=runner)})

    async def run():
        owner = identity("alice", "codex", source)
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)

        async def submit(tag, seq, *, excluded=False):
            turns = [{"timestamp": (start + timedelta(minutes=i)).isoformat(), "prompt_text": f"requirement {i}",
                      "turn_num": j, "response_text": "observed", "client_turn_id": f"{i:064x}",
                      **({"evolution_eligible": False} if excluded else {})}
                     for j, i in enumerate(seq, 1)]
            doc = {"session_id": tag, "turns": turns, "runtime": {"type": "codex"},
                   "runtime_context": {"client_source_id": source}, "business_time": turns[0]["timestamp"]}
            return await accept(services, tenant_id=tenant, user_id="alice", account_id="", source="push",
                                external_id=tag, session=doc, dedupe_key=f"push:{tag}")

        async def drain(kind):
            for _ in range(20):
                if await process_once(services, owner_id="test", tenants=(tenant,), kinds=(kind,)) is None:
                    return
            pytest.fail("did not drain")

        first = await submit("first", [2])
        await drain("session.normalize")
        await drain("session.split")
        await drain("session.analyze")
        assert calls == [["requirement 2"]]
        # Arrival before the first archive commits must not make the partial result current.
        await submit("earlier", [1, 2])
        await submit("last", [3])
        await drain("session.normalize")
        await drain("session.archive")
        async with tx.tenant_tx(tenant) as conn:
            assert await SessionQueries(tx).get_session(conn, session_id=owner) is None
        await drain("session.split")
        await drain("session.analyze")
        await drain("session.archive")
        assert calls == [["requirement 2"], ["requirement 1", "requirement 2", "requirement 3"]]
        async with tx.tenant_tx(tenant) as conn:
            batch_id = "session_" + first.ingestion_id
            queries = SessionQueries(tx)
            whole = await queries.get_session(conn, session_id=owner)
            batch = await queries.get_session(conn, session_id=batch_id)
            assert whole["decision"] == "valuable" and batch["decision"] == ""
            assert whole["meta"]["analyzed_batches"] == 3 and whole["meta"]["num_turns"] == 3
            assert [r["session_id"] for r in await queries.evolution_page(conn, session_ids=[batch_id])] == [owner]
            assert [r["session_id"] for r in await EvolutionRepository(tx).pending_experience_sessions(
                conn, limit=10)] == [owner]
        out = await asyncio.to_thread(store.get_session, whole["content_ref"])
        assert out["session_id"] == owner
        assert len(out["turns"][1]["archive_sources"]) == 2
        assert len((await asyncio.to_thread(store.get_session, batch["content_ref"]))["turns"]) == 1
        # A later correction revises the same evidence row; an old in-flight evolution cannot revive it.
        evidence = EvolutionRepository(tx)
        v1 = {"session_id": owner, "content_hash": whole["content_hash"], "_summary": "draft"}
        async with tx.tenant_tx(tenant) as conn:
            await evidence.record_evidence(conn, tenant_id=tenant, name="notes", sessions=[v1])
            assert [r["_summary"] for r in await evidence.evidence(conn, "notes")] == ["draft"]
        await submit("acceptance", [2, 4], excluded=opt_out)
        await drain("session.normalize")
        async with tx.tenant_tx(tenant) as conn:
            assert not await evidence.evidence(conn, "notes")
        for stage in ("split", "analyze", "archive"):
            await drain("session." + stage)
        async with tx.tenant_tx(tenant) as conn:
            fresh = await queries.get_session(conn, session_id=owner)
            assert fresh["content_hash"] != whole["content_hash"]
            if opt_out:
                assert fresh["meta"]["evolution_eligible"] is False
                assert fresh["meta"]["num_turns"] == 4 and fresh["decision"] == "valuable"
                assert not await queries.evolution_page(conn, session_ids=[batch_id, owner])
                assert not await EvolutionRepository(tx).pending_experience_sessions(conn, limit=10)
                assert not await evidence.evidence(conn, "notes")
                return
            v2 = {**v1, "content_hash": fresh["content_hash"], "_summary": "includes final acceptance"}
            for version in [v2, v1]:
                await evidence.record_evidence(conn, tenant_id=tenant, name="notes", sessions=[version])
            assert [r["_summary"] for r in await evidence.evidence(conn, "notes")] == ["includes final acceptance"]

    marker = set_current_tenant(TenantContext(tenant))
    try:
        asyncio.run(run())
    finally:
        reset_current_tenant(marker)
