"""Tenant-scoped MA research credentials, grant pinning and legacy opt-in behavior."""
from types import SimpleNamespace

import pytest

from team_ma.repository import MARepository
from team_ma.schemas import validate_config
from team_skills.config import SkillsModuleConfig, load_skills_config
from team_skills.evolution.research_settings import research_token, still_allowed, update_research
from teamevolver.config_runtime import ConfigRepository
from teamevolver.logging_runtime import redact
from teamevolver.security import SecretBox, SecretRepository
from tests.support.app import H, _login, _pod
from tests.support.postgres import _run

pytestmark = pytest.mark.postgres
SETTINGS = "/api/skill-evolution/settings"
RESOURCE = {"research_agent_id": "agent-cloud-study", "research_environment_id": "env-cloud-study"}
MASTER = "only-for-tests"


@pytest.fixture
def services(pg_env, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_SECRET_MASTER_KEY", MASTER)
    return SimpleNamespace(tx=pg_env.tx, extras={
        "config_repo": ConfigRepository(pg_env.tx),
        "secret_repo": SecretRepository(pg_env.tx, SecretBox(MASTER)),
    })


def change(pg, services, patch, tenant="alpha"):
    async def write(conn):
        repo = services.extras["config_repo"]
        row = await repo.read_tenant_module(conn, "skills")
        changes = await update_research(pg.tx, conn, tenant, row.config, patch, row.revision)
        await repo.write_tenant_module(conn, module="skills", expected_revision=row.revision,
                                       config={**row.config, **changes})
        return await load_skills_config(repo, conn)
    return _run(pg, tenant, write)


def connection(pg, services, name, revision=0, **settings):
    async def create(conn):
        ma = await services.extras["secret_repo"].store(
            conn, tenant_id="alpha", plaintext=f"ark-synthetic-{name}-{revision}", purpose="managed-agents")
        config = validate_config({
            "display_name": name, "entry_agent_id": f"agent-customer-{name}", "environment_id": "business-only",
            "ma_secret_ref": ma.ref, "tenant_token_ref": "unused", "vault_ids": ["vault-business"], **settings,
        })
        return await MARepository(pg.tx).save(conn, tenant_id="alpha", connection_id=name, config=config,
                                               expected_revision=revision)
    return _run(pg, "alpha", create)


def test_explicit_credentials_encrypted_redacted_and_revocable(pg_env, services):
    key = "ark-research-example"
    enabled = change(pg_env, services, {**RESOURCE, "research_enabled": True, "research_api_key": key})
    assert "research_api_key" not in enabled.config and key not in str(enabled.config)
    assert enabled.get("research_secret_ref").startswith("sref_")
    assert pg_env.tx.pool.run(research_token(services, "alpha", enabled)) == key
    assert key not in redact("bad credential " + key)
    assert not pg_env.tx.pool.run(still_allowed(services, "beta", enabled))
    with pytest.raises(ValueError):
        pg_env.tx.pool.run(research_token(services, "beta", enabled))
    unrelated = change(pg_env, services, {"min_group_sessions": 4})
    assert enabled.get("research_grant") == unrelated.get("research_grant")
    assert pg_env.tx.pool.run(still_allowed(services, "alpha", enabled))
    changed = change(pg_env, services, {"research_environment_id": "env-2"})
    assert not pg_env.tx.pool.run(still_allowed(services, "alpha", enabled))
    with pytest.raises(ValueError):
        change(pg_env, services, {"research_api_key": ""})
    disabled = change(pg_env, services, {"research_enabled": False, "research_api_key": ""})
    assert not disabled.get("research_secret_ref")
    assert not pg_env.tx.pool.run(still_allowed(services, "alpha", changed))


def test_connection_pins_only_selected_ma_key_and_rejects_rotation(pg_env, services):
    pick = {**RESOURCE, "research_connection_id": "one", "research_enabled": True}
    connection(pg_env, services, "one")
    with pytest.raises(ValueError):
        change(pg_env, services, pick, tenant="beta")
    with pytest.raises(ValueError):
        change(pg_env, services, {**pick, "research_api_key": "ambiguous"})
    change(pg_env, services, {"research_api_key": "separate-key"})
    first = change(pg_env, services, pick)
    assert first.get("research_connection_revision") == 1
    assert first.get("research_agent_id") == RESOURCE["research_agent_id"]
    assert "business" not in str(first.config) and "agent-customer" not in str(first.config)
    assert pg_env.tx.pool.run(research_token(services, "alpha", first)) == "ark-synthetic-one-0"
    connection(pg_env, services, "one", revision=1)
    assert not pg_env.tx.pool.run(still_allowed(services, "alpha", first))
    with pytest.raises(ValueError):
        pg_env.tx.pool.run(research_token(services, "alpha", first))
    second = change(pg_env, services, pick)
    assert second.get("research_grant") != first.get("research_grant")
    assert pg_env.tx.pool.run(research_token(services, "alpha", second)) == "ark-synthetic-one-1"
    connection(pg_env, services, "one", revision=2, enabled=False)
    assert not pg_env.tx.pool.run(still_allowed(services, "alpha", second))
    with pytest.raises(ValueError):
        pg_env.tx.pool.run(research_token(services, "alpha", second))
    assert not change(pg_env, services, {"research_enabled": False}).get("research_enabled")


def test_only_enabled_beijing_ma_connections_are_allowed(pg_env, services):
    connection(pg_env, services, "paused", enabled=False)
    connection(pg_env, services, "foreign", provider="byteplus-managed-agents")
    connection(pg_env, services, "proxy", ma_base_url="https://custom.example.org/api/v3")
    for name in ("paused", "foreign", "proxy", "missing"):
        with pytest.raises(ValueError):
            change(pg_env, services, {**RESOURCE, "research_enabled": True, "research_connection_id": name})


def test_legacy_local_provider_cannot_authorize_cloud_or_default_to_model_key(pg_env, services, tmp_path, monkeypatch):
    async def seed(conn):
        repo = services.extras["config_repo"]
        row = await repo.read_tenant_module(conn, "skills")
        legacy = {**row.config, "research_enabled": True, "research_grant": "old-local-grant",
                  "research_web_secret_ref": "sref_legacy", "model": {"secret_ref": "sref_model"}}
        await repo.write_tenant_module(conn, module="skills", expected_revision=row.revision, config=legacy)
        return SkillsModuleConfig(row.revision + 1, legacy)
    old = _run(pg_env, "default", seed)
    assert not pg_env.tx.pool.run(still_allowed(services, "default", old))
    with _pod(pg_env, tmp_path, monkeypatch, pod="ma-policy") as client:
        _login(client, bootstrap=True)
        status = client.get(SETTINGS, headers=H).json()
        assert not status["evolve"]["research_enabled"]
        assert not status["evolve"]["research_api_key_configured"]
        assert "sref_" not in str(status)
        for patch in ({}, RESOURCE, {**RESOURCE, "research_web_key": "legacy"},
                      {**RESOURCE, "research_secret_ref": "sref_other"}, {**RESOURCE, "research_agent_id": "../id"},
                      {**RESOURCE, "research_api_key": "a\nb"}, {**RESOURCE, "research_environment_id": ""}):
            invalid = {"revision": status["revision"], "evolve": {**patch, "research_enabled": True}}
            assert client.put(SETTINGS, headers=H, json=invalid).status_code == 400
        key = "ark-test-credential"
        valid = {"revision": status["revision"], "evolve": {**RESOURCE, "research_api_key": key,
                                                            "research_enabled": True}}
        result = client.put(SETTINGS, headers=H, json=valid)
        assert result.status_code == 200, result.text
        assert result.json()["evolve"]["research_api_key_configured"]
        assert key not in result.text and "secret_ref" not in result.text
        after = _run(pg_env, "default", lambda c: services.extras["config_repo"].read_tenant_module(c, "skills"))
        assert not after.config.get("research_web_secret_ref")
        assert not pg_env.tx.pool.run(still_allowed(services, "default", old))
