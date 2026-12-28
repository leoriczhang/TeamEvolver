import asyncio

import httpx
import pytest
from fastapi import FastAPI

from team_ma.api import create_router
from team_ma.repository import MARepository
from teamevolver.app import build_role_services
from teamevolver.config import TeamEvolverConfig
from teamevolver.security import SecretBox, SecretRepository
from teamevolver.tenants.registry import TenantContext, reset_current_tenant, set_current_tenant

pytestmark = pytest.mark.postgres


def test_console_rbac_secret_redaction_cas_and_data_plane_etag(pg_env):
    services = build_role_services(role="api", tx=pg_env.tx, config=TeamEvolverConfig(sharing_viking_account="alpha"))
    services.extras["secret_repo"] = SecretRepository(pg_env.tx, SecretBox("test-key"))
    app = FastAPI()
    app.include_router(create_router(services))

    @app.middleware("http")
    async def identity(request, call_next):
        tenant = request.headers.get("x-test-tenant", "alpha")
        token = set_current_tenant(TenantContext(tenant))
        request.state.console_user = {"id": "operator", "tenant_id": tenant, "capabilities":
                                     ["tenant.manage"] if request.headers.get("x-test-role") == "admin" else []}
        request.state.tenant_source = ("token" if request.headers.get("authorization") == "Bearer tevt_test"
                                       else "console")
        try:
            return await call_next(request)
        finally:
            reset_current_tenant(token)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            body = {"connection_id": "generic", "display_name": "Editor", "entry_agent_id": "root",
                    "environment_id": "env", "default_user_id": "employee", "ma_api_key": "private-ark-key",
                    "tenant_token": "tevt_test"}
            assert (await client.post("/api/ma/connections", json=body)).status_code == 403
            headers = {"x-test-role": "admin"}
            creation_headers = {**headers, "Idempotency-Key": "creation"}
            created = await client.post("/api/ma/connections", json=body, headers=creation_headers)
            assert created.status_code == 202
            assert "private-ark-key" not in created.text and "tevt_test" not in created.text
            assert created.json()["connection"]["config"]["ma_credential_configured"]
            repeated = await client.post("/api/ma/connections", json=body, headers=creation_headers)
            assert repeated.status_code == 202 and repeated.json()["job_id"] == created.json()["job_id"]
            changed = await client.post("/api/ma/connections", json={**body, "display_name": "Changed"},
                                        headers=creation_headers)
            assert changed.status_code == 409
            updated = await client.put("/api/ma/connections/generic", headers=headers,
                                       json={"expected_revision": 1, "enabled": False})
            assert updated.status_code == 200 and updated.json()["revision"] == 2
            assert (await client.put("/api/ma/connections/generic", headers=headers,
                                     json={"expected_revision": 1, "enabled": True})).status_code == 409
            auto = await client.put("/api/ma/connections/generic", headers=headers,
                                    json={"expected_revision": 2, "enabled": True, "replay_enabled": True})
            assert auto.status_code == 202
            assert auto.json()["connection"]["config"]["replay_environment_id"] == ""
            assert auto.json()["connection"]["detail"]["replay_resources"]["status"] == "preparing"
            async with pg_env.tx.tenant_tx("alpha") as conn:
                operation = await MARepository(pg_env.tx).operation(conn, auto.json()["job_id"])
                assert operation["input"]["revision"] == 3
                assert await conn.fetchval(f"SELECT count(*) FROM {pg_env.schema}.ma_external_effects") == 0
            cross = await client.get("/api/ma/connections/generic", headers={"x-test-tenant": "beta"})
            assert cross.status_code == 404
            assert (await client.post("/api/ma/connections/generic/collect", headers=headers,
                                      json={"session_ids": ["one", {}]})).status_code == 400
            assert (await client.post("/api/ma/connections/generic/collect", headers=headers,
                                      json={"from_timestamp": "yesterday"})).status_code == 400
            first = await client.post("/api/ma/connections/generic/discover",
                                      headers={**headers, "Idempotency-Key": "same"}, json={})
            again = await client.post("/api/ma/connections/generic/discover",
                                      headers={**headers, "Idempotency-Key": "same"}, json={})
            assert first.json()["job_id"] == again.json()["job_id"] and again.json()["dedupe"]
            assert (await client.get("/sync/ma/generic?user_id=employee")).status_code == 401
            assert (await client.get("/sync/ma/generic?user_id=employee",
                                     headers={"Authorization": "Bearer tevt_test"})).status_code == 503
            async with pg_env.tx.tenant_tx("alpha") as conn:
                repo = MARepository(pg_env.tx)
                await repo.save_release(conn, tenant_id="alpha", connection_id="generic", release_id="release",
                                        manifest_hash="tree", status="applied",
                                        record={"release_id": "release", "entry_agent_version": "2",
                                                "environment": {"config": {"setup_script": "private-script"}}})
                await repo.bind(conn, tenant_id="alpha", connection_id="generic", kind="agent", name="root",
                                record={"id": "root", "snapshot": {"system": "private-script"}})
            public = await client.get("/api/ma/connections/generic/resources")
            assert "private-script" not in public.text
            published = await client.get("/sync/ma/generic?user_id=employee",
                                         headers={"Authorization": "Bearer tevt_test"})
            assert published.status_code == 200 and "private-script" not in published.text
            cached = await client.get("/sync/ma/generic?user_id=employee", headers={
                "Authorization": "Bearer tevt_test", "If-None-Match": published.headers["etag"],
            })
            assert cached.status_code == 304
            assert (await client.delete("/api/ma/connections/generic")).status_code == 403
            assert (await client.delete("/api/ma/connections/generic", headers=headers)).status_code == 409
            paused = await client.put("/api/ma/connections/generic", headers=headers,
                                      json={"expected_revision": 3, "enabled": False})
            assert paused.status_code == 200 and paused.json()["revision"] == 4
            accepted = await client.delete("/api/ma/connections/generic", headers=headers)
            assert accepted.status_code == 202
            delete_job = accepted.json()["job_id"]
            from team_ma.deletion import delete_connection_data

            async with pg_env.tx.tenant_tx("alpha") as conn:
                operation = await MARepository(pg_env.tx).operation(conn, delete_job)
                assert operation["kind"] == "ma.delete"
                schema = pg_env.schema
                await conn.execute(
                    f"INSERT INTO {schema}.sessions(tenant_id,session_id,ingestion_id,meta,content_ref,content_hash) "
                    "VALUES('alpha','s-1','ing-1','{\"ma_connection_id\":\"generic\"}','ref','hash-1')")
                await conn.execute(
                    f"INSERT INTO {schema}.ingestions(tenant_id,ingestion_id,source) VALUES('alpha','ing-1','pull')")
                await conn.execute(
                    f"INSERT INTO {schema}.storage_objects(tenant_id,key,content,content_hash) "
                    "VALUES('alpha','ingest/alpha/ing-1.json',decode('78','hex'),'x')")
                await conn.execute(
                    f"INSERT INTO {schema}.skill_evidence(tenant_id,skill_name,session_id,content_hash,projection) "
                    "VALUES('alpha','note','s-1','hash-1','{}')")
                await conn.execute(
                    f"INSERT INTO {schema}.skill_experience_sessions(tenant_id,session_id,content_hash,command_id) "
                    "VALUES('alpha','s-1','hash-1','cmd-1')")
                await conn.execute(
                    f"INSERT INTO {schema}.skill_candidates(tenant_id,candidate_id,skill_name,detail,validate_task_id) "
                    "VALUES('alpha','cand-1','note','{\"session_ids\":[\"s-1\"]}','evaluate:cand-1:r1')")
                await conn.execute(
                    f"INSERT INTO {schema}.datasets(tenant_id,dataset_id,name,document_hash) "
                    "VALUES('alpha','ds-1','note dataset','dh')")
                await conn.execute(
                    f"INSERT INTO {schema}.dataset_revisions(tenant_id,dataset_id,revision,document,document_hash) "
                    "VALUES('alpha','ds-1',1,'{\"source\":{\"candidate_id\":\"cand-1\"},\"cases\":[]}','dh')")
                await conn.execute(
                    f"INSERT INTO {schema}.skill_replay_runs(tenant_id,run_id,subject_id,"
                    "request_hash,input_hash,input) VALUES('alpha','evaluate:cand-1:r1','note','rh','ih','{}')")
                await conn.execute(
                    f"INSERT INTO {schema}.replay_preparations(tenant_id,run_id,input_hash,result,result_hash) "
                    "VALUES('alpha','evaluate:cand-1:r1','ih','{}','rh')")
                await conn.execute(
                    f"INSERT INTO {schema}.workbench_usage_events(tenant_id,connection_id,source_key,"
                    "source_session_id,event_id,receipt_id,kind,asset_key,skill_name,label,occurred_at) "
                    "VALUES('alpha','generic','generic:native','native','ev','rc','skill','note','note','note',now())")
                await conn.execute(
                    f"INSERT INTO {schema}.workbench_usage_projection(tenant_id,archive_id,content_hash,revision,"
                    "source_key,available) VALUES('alpha','s-1','hash-1',1,'generic:native',false)")
                result = await delete_connection_data(
                    conn, schema=schema, tenant_id="alpha", connection_id="generic", keep_task_id=delete_job)
                assert result["sessions"] == 1 and result["candidates"] == 1 and result["datasets"] == 1
            assert (await client.get("/api/ma/connections/generic", headers=headers)).status_code == 404
            assert (await client.delete("/api/ma/connections/generic", headers=headers)).status_code == 404
            async with pg_env.tx.tenant_tx("alpha") as conn:
                for table in ("ma_connections", "ma_connection_revisions", "ma_operations", "ma_releases",
                              "ma_resource_bindings", "ma_session_cursors", "ma_skill_snapshots",
                              "ma_external_effects"):
                    count = await conn.fetchval(
                        f"SELECT count(*) FROM {pg_env.schema}.{table} WHERE connection_id='generic'")
                    assert count == 0, table
                for table, column in (
                    ("sessions", "session_id"), ("ingestions", "ingestion_id"), ("skill_evidence", "session_id"),
                    ("skill_experience_sessions", "session_id"), ("skill_candidates", "candidate_id"),
                    ("datasets", "dataset_id"), ("dataset_revisions", "dataset_id"),
                    ("skill_replay_runs", "run_id"), ("replay_preparations", "run_id"),
                    ("workbench_usage_events", "connection_id"), ("workbench_usage_projection", "archive_id"),
                ):
                    assert await conn.fetchval(
                        f"SELECT count(*) FROM {pg_env.schema}.{table} WHERE {column}=$1", "generic"
                        if table == "workbench_usage_events" else
                        {"sessions": "s-1", "ingestions": "ing-1", "skill_evidence": "s-1",
                         "skill_experience_sessions": "s-1", "skill_candidates": "cand-1",
                         "datasets": "ds-1", "dataset_revisions": "ds-1",
                         "skill_replay_runs": "evaluate:cand-1:r1",
                         "replay_preparations": "evaluate:cand-1:r1",
                         "workbench_usage_projection": "s-1"}[table]) == 0, table
    asyncio.run(run())
