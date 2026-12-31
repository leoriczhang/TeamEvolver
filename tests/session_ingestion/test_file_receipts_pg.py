"""A historical snapshot must flow through storage into the tenant-scoped console, without a live Skill."""
import hashlib
import json
import os

import pytest
from fastapi.testclient import TestClient

from session_ingestion.payloads import SessionPayloads
from session_ingestion.repository import SessionIngestionRepository
from team_ma.repository import MARepository
from team_ma.schemas import validate_config
from teamevolver.app import build_role_services, create_app
from teamevolver.config import TeamEvolverConfig
from teamevolver.managed_agents.events import turns
from teamevolver.skill_files import bind_native
from teamevolver.tenants.registry import TenantContext, reset_current_tenant, set_current_tenant
from tests.support.postgres import _run


@pytest.mark.postgres
def test_pinned_file_access_reaches_session_and_is_tenant_isolated(pg_env, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_ROOT_API_KEY", "test-root")
    events = [{"type": "user.message", "id": "u", "content": "create"},
              {"type": "agent.tool_use", "id": "call", "name": "Read",
               "input": {"path": "/mnt/skills/video/experience/state/color.md"}},
              {"type": "agent.tool_result", "id": "out", "tool_use_id": "call", "content": "render note"}]
    names = {"sid": "video"}
    sha = hashlib.sha256(b"render note").hexdigest()
    graph = {"entry_agent_id": "root", "agents": {"root": {"name": "maker", "skills": [
        {"skill_id": "sid", "version": "2"}]}}}

    async def prepare(conn):
        ma = MARepository(pg_env.tx)
        await ma.save(conn, tenant_id="alpha", connection_id="m", config=validate_config({
            "display_name": "Cloud", "entry_agent_id": "root", "environment_id": "env",
            "ma_secret_ref": "ref", "tenant_token_ref": "ref",
        }))
        for version in (2, 3):
            metadata = {"files": [{"path": "experience/state/color.md", "sha256": sha if version == 2 else "0" * 64}]}
            await conn.execute(f"""INSERT INTO {pg_env.schema}.ma_skill_snapshots
                (tenant_id,connection_id,skill_id,version,tree_sha256,metadata,bundle)
                VALUES ('alpha','m','sid',$1,'tree',$2,'{{}}')""", version, json.dumps(metadata))
        return await ma.file_manifests(conn, "m", [("sid", "2")])

    manifest = _run(pg_env, "alpha", prepare)
    assert list(manifest) == [("sid", "2")]
    projected = turns(events, names)
    bind_native(projected, graph, names, manifests=manifest)
    session = {"runtime": {"type": "managed-agents", "connection_id": "m", "agent_graph": graph},
               "turns": projected}
    token = set_current_tenant(TenantContext("alpha"))
    try:
        ref, _ = SessionPayloads(pg_env.tx).put_session("file-ingest", session, stage="session-analysis")
    finally:
        reset_current_tenant(token)

    async def archive(conn):
        repo = SessionIngestionRepository(pg_env.tx)
        await repo.accept(conn, tenant_id="alpha", ingestion_id="file-ingest", source="push")
        await repo.write_session(conn, tenant_id="alpha", session_id="file-archive", ingestion_id="file-ingest",
                                 user_id="alice", decision="valuable", content_ref=ref, content_hash="unit")

    _run(pg_env, "alpha", archive)
    cfg = TeamEvolverConfig(storage_pg_enabled=True, storage_pg_dsn=os.environ["TEAMEVOLVER_TEST_PG_DSN"],
                            storage_pg_schema=pg_env.schema, storage_pg_ssl="disable")
    with TestClient(create_app(services=build_role_services(role="api", tx=pg_env.tx, config=cfg))) as client:
        headers = {"Authorization": "Bearer test-root", "X-Tenant-Id": "alpha"}
        route = "/api/sessions/file-archive/content"
        response = client.get(route, headers=headers)
        assert response.status_code == 200
        receipt, = response.json()["skill_file_events"]
        assert receipt["event_id"] == "call" and receipt["version"] == "2" and receipt["file_sha256"] == sha
        assert client.get(route, headers={**headers, "X-Tenant-Id": "beta"}).status_code == 404
