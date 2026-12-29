from datetime import datetime, timezone

import pytest

from team_skills.config import SkillsModuleConfig
from team_skills.evolution.consumed_history import corroborated, recall_batch, recalled_inputs
from team_skills.evolution.repository import EvolutionRepository
from tests.support.postgres import _run


@pytest.mark.postgres
def test_recall_freezes_independent_archives_and_preserves_first_receipt(pg_env):
    repo = EvolutionRepository(pg_env.tx)
    config = SkillsModuleConfig(1, {"min_group_sessions": 2, "min_group_users": 1, "evolution_max_sessions": 20})

    async def verify(conn):
        for sid, runtime in [("first", "harness"), ("second", "harness"), ("different", "other")]:
            await conn.execute(
                "INSERT INTO sessions(tenant_id,session_id,source,user_id,decision,content_ref,content_hash,meta)"
                " VALUES ('default',$1,'conversation','one','valuable','archive',$1,"
                "jsonb_build_object('runtime_type',$2::text,'used_skills','[]'::jsonb))", sid, runtime)
        await conn.execute("INSERT INTO skill_commands(tenant_id,command_id,kind,request_hash,payload_hash,payload) "
                           "VALUES ('default','previous','skill.evolve','x','x','{}')")
        await repo.consume(conn, tenant_id="default", command_id="previous",
                           sessions=[{"session_id": i, "content_hash": i} for i in ("first", "different")])
        key, recall = await recall_batch(conn, repo, config, "default")
        assert recall == {"anchor": "second", "hashes": {"second": "second", "first": "first"}}
        assert not await recall_batch(conn, repo, SkillsModuleConfig(1, {**config.config, "min_group_users": 2}),
                                      "default")
        payload = {"config": config.config, "accepted_at": datetime.now(timezone.utc).isoformat(),
                   "history_recall": recall}
        assert {s["session_id"] for s in await recalled_inputs(conn, repo, pg_env.tx, payload)} == {"first", "second"}
        await conn.execute("INSERT INTO skill_commands(tenant_id,command_id,kind,request_hash,payload_hash,payload) "
                           "VALUES ('default',$1,'skill.evolve','x','x','{}')", key)
        assert not await recall_batch(conn, repo, config, "default")
        await conn.execute("UPDATE sessions SET content_hash='updated' WHERE session_id='first'")
        assert not await recalled_inputs(conn, repo, pg_env.tx, payload)
        assert await conn.fetchval("SELECT command_id FROM skill_evolution_sessions WHERE session_id='first'") \
            == "previous"
    _run(pg_env, "default", verify)


def test_only_methods_shared_with_new_conversation_survive():
    def method(*ids):
        return {"evidence": [{"session_id": sid} for sid in ids]}
    valid = method("first", "second")
    assert corroborated([method("first", "third"), method("second", "second"), valid], "second") == [valid]


@pytest.mark.asyncio
async def test_empty_history_is_queried_once_per_runtime_even_below_user_threshold():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    config = SkillsModuleConfig(1, {"min_group_sessions": 2, "min_group_users": 2, "evolution_max_sessions": 100})
    anchors = [{"session_id": str(i), "runtime_type": "codex", "user_alias": "one",
                "content_hash": str(i), "attribution": "{}"} for i in range(100)]
    conn = SimpleNamespace(fetch=AsyncMock(side_effect=[anchors, []]))
    assert await recall_batch(conn, SimpleNamespace(schema="test"), config, "default") is None
    assert conn.fetch.await_count == 2
