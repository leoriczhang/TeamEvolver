"""Cloud provisioning through policy CAS -> worker -> MA wire -> usable research Session."""
import json
from types import SimpleNamespace

import httpx
import pytest

from session_ingestion.schemas import session_payload_hash
from team_skills.evolution.research_settings import DEFAULT_MODEL
from team_skills.handlers import register_handlers
from teamevolver.config_runtime import ConfigRepository
from teamevolver.runtime.services import build_services
from teamevolver.runtime.worker import process_once
from tests.support.app import H, _login, _pod
from tests.support.ma_research import CLOUD, REFERENCE, Cloud, ready
from tests.support.postgres import _run

pytestmark = pytest.mark.postgres
SETTINGS = "/api/skill-evolution/settings"
REPORT = "/api/skill-evolution/research"
KEY = CLOUD["research_api_key"]
SESSION = {"turns": [{"prompt_text": "参考这个案例 " + REFERENCE, "response_text": "待改进"}]}


class Service(Cloud):
    def __init__(self):
        super().__init__()
        self.resources = {"agents": [], "environments": []}
        self.created = []
        self.agent_refs = []
        self.fail_read = False

    def request(self, request):
        assert request.headers["authorization"] == "Bearer " + KEY
        path = request.url.path.removeprefix("/api/v3/").split("/")
        kind = path[0]
        if kind == "sessions":
            if request.method == "POST" and len(path) == 1:
                data = json.loads(request.content)
                self.agent_refs.append(data["agent"])
                assert data["agent"]["id"] == "agent-auto"
                assert data["environment_id"] == "env-auto"
                self.sessions["sesn-1"] = {**data, "id": "sesn-1", "status": "idle"}
                self.history["sesn-1"] = []
                return httpx.Response(200, json={"id": "sesn-1"})
            return super().request(request)
        records = self.resources[kind]
        if request.method == "GET":
            if len(path) == 2:
                return httpx.Response(200, json=next(row for row in records if row["id"] == path[1]))
            if self.fail_read:
                return httpx.Response(403, json={"error": {"code": "Forbidden", "message": KEY}})
            if "page" not in request.url.params:
                return httpx.Response(200, json={"data": [{"name": "business-agent"}], "next_page": "two"})
            return httpx.Response(200, json={"data": records})
        assert request.method == "POST" and len(path) == 1
        data = json.loads(request.content)
        assert KEY not in str(data) and "业务目标" not in str(data)
        if kind == "agents":
            assert not data["tools"][0]["default_config"]["enabled"]
            assert {t["name"] for t in data["tools"][0]["configs"]} == {"web_fetch", "web_search"}
            data.update(id="agent-auto", version=3)
        else:
            assert data["config"] == {"type": "cloud", "networking": {"type": "limited"}}
            data.update(id="env-auto")
        self.created.append(kind)
        records.append(data)
        if kind in self.lost:
            self.lost.remove(kind)
            raise httpx.ReadTimeout("lost")
        return httpx.Response(200, json={"id": data["id"]})


@pytest.fixture
def case(pg_env, tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_SECRET_MASTER_KEY", "isolated-test-key")
    cloud = Service()
    _run(pg_env, "default", lambda conn: conn.execute(
        "INSERT INTO sessions(tenant_id,session_id,source,user_id,decision,content_ref,content_hash,meta) "
        "VALUES ('default','s1','conversation','one','valuable','archive',$1,'{}')", session_payload_hash(SESSION)))

    def tick():
        services = build_services(role="worker", tx=pg_env.tx, handlers=register_handlers(), extras={
            "ma_research_client_factory": cloud.client, "config_repo": ConfigRepository(pg_env.tx),
            "session_payloads": SimpleNamespace(get_session=lambda ref: SESSION),
        })
        ready(pg_env)
        assert pg_env.tx.pool.run(process_once(services, owner_id="study", kinds=["skill.evolve"]))

    def state():
        return api.get(SETTINGS, headers=H).json()

    def save(code=202, **patch):
        res = api.put(SETTINGS, headers=H, json={"revision": state()["revision"], "evolve": patch})
        assert res.status_code == code, res.text
        assert KEY not in res.text and "secret_ref" not in res.text and "research_directions" not in res.text
        return res.json()

    with _pod(pg_env, tmp_path, monkeypatch, pod="onboard") as api:
        _login(api, bootstrap=True)
        yield SimpleNamespace(save=save, tick=tick, cloud=cloud, state=state, api=api)


def test_key_only_creates_read_only_resources_reuses_them_and_overrides_model_per_session(case):
    c = case
    result = c.save(research_enabled=True, research_api_key=KEY)
    assert not c.cloud.created and result["research_setup"]["status"] == "pending"
    assert result["evolve"]["research_binding"] == "auto"
    c.tick()
    setup = c.state()["research_setup"]
    assert setup["status"] == "ready" and setup["created_agent"] and setup["created_environment"]
    assert c.cloud.resources["agents"][0]["model"]["id"] == DEFAULT_MODEL == "doubao-seed-evolving"
    assert not c.cloud.sessions
    c.save(research_enabled=False, code=200)
    c.save(research_enabled=True)
    c.tick()
    setup = c.state()["research_setup"]
    assert setup["status"] == "ready" and not setup["created_agent"] and not setup["created_environment"]
    goal = "业务目标：客户在 10 秒内复述新旧产品的差异"
    result = c.save(research_model_id="ep-selected", research_sources=["references"], research_goal=goal, code=200)
    assert result["research_setup"]["job_id"] == setup["job_id"]
    body = {"revision": result["revision"], "session_ids": ["s1"]}
    assert c.api.post(REPORT, headers=H, json=body).status_code == 202
    c.tick()
    assert c.api.get(REPORT, headers=H).json()["reports"][0]["status"] == "running"
    c.tick()
    assert c.cloud.agent_refs == [{"type": "agent_with_overrides", "id": "agent-auto",
                                   "version": 3, "model": {"id": "ep-selected"}}]
    assert goal in c.cloud.prompts[0] and "public_directions" not in c.cloud.prompts[0]
    assert c.cloud.created == ["environments", "agents"]
    report, = c.api.get(REPORT, headers=H).json()["reports"]
    assert report["status"] == "completed" and report["model_id"] == "ep-selected" and report["goal"] == goal
    c.save(research_goal="另一个可观察的标准", code=200)
    follow = {"revision": c.state()["revision"], "previous_job_id": report["job_id"], "instruction": "再找证据"}
    assert c.api.post(REPORT, headers=H, json=follow).status_code == 409


def test_two_lost_receipts_recover_across_worker_restarts(case):
    c = case
    c.cloud.lost.update({"agents", "environments"})
    c.save(research_enabled=True, research_api_key=KEY, research_model_id="custom-model")
    for _ in range(3):
        c.tick()
    assert c.state()["research_setup"]["status"] == "ready"
    assert c.cloud.created == ["environments", "agents"]
    assert c.cloud.resources["agents"][0]["model"]["id"] == "custom-model"


def test_revoked_grant_never_creates_and_permission_errors_are_safe_to_retry(case):
    c = case
    c.save(research_enabled=True, research_api_key=KEY)
    c.save(research_enabled=False, code=200)
    c.tick()
    assert not c.cloud.created
    c.cloud.fail_read = True
    c.save(research_enabled=True)
    c.tick()
    result = c.state()["research_setup"]
    assert result["status"] == "failed" and KEY not in str(result)
    c.cloud.fail_read = False
    c.save(research_recheck=True)
    c.tick()
    assert c.state()["research_setup"]["status"] == "ready"


@pytest.mark.parametrize("kind", ["agents", "environments"])
def test_no_takeover_of_modified_resources(case, kind):
    c = case
    c.save(research_enabled=True, research_api_key=KEY)
    c.tick()
    item = c.cloud.resources[kind][0]
    if kind == "agents":
        item["tools"][0]["default_config"]["enabled"] = True
    else:
        item["config"]["networking"]["type"] = "unrestricted"
    c.save(research_recheck=True)
    c.tick()
    assert c.state()["research_setup"]["status"] == "failed"
    assert c.cloud.created == ["environments", "agents"] and not c.cloud.sessions


def test_rejects_bad_inputs_before_dispatch(case):
    c = case
    for invalid in ({"research_goal": "http://127.0.0.1/path"}, {"research_goal": "a" * 1001},
                    {"research_goal": "密码：private"}, {"research_model_id": "a/b"},
                    {"research_binding": "manual"}, {"research_binding": "other"}, {"research_model_id": 42}):
        c.save(code=400, research_enabled=True, research_api_key=KEY, **invalid)
    assert not c.cloud.created and not c.state()["evolve"]["research_enabled"]


def test_evolving_default_applies_to_reused_legacy_agent_and_http_links(case):
    c = case
    goal = "首屏参考 http://example.org/demo 和 https://example.org/case"
    c.save(research_enabled=True, research_api_key=KEY, research_goal=goal, research_sources=["references"])
    c.tick()
    agent = c.cloud.resources["agents"][0]
    agent["system"] = agent["system"].replace("公开 HTTP 和 HTTPS 网页", "公开 HTTPS")
    agent["model"] = {"id": "doubao-seed-2-1-lite-260915"}
    c.save(research_recheck=True)
    c.tick()
    assert c.state()["research_setup"]["status"] == "ready"
    body = {"revision": c.state()["revision"], "session_ids": ["s1"]}
    assert c.api.post(REPORT, headers=H, json=body).status_code == 202
    c.tick()
    c.tick()
    assert c.cloud.created == ["environments", "agents"]
    ref, = c.cloud.agent_refs
    assert ref["model"]["id"] == "doubao-seed-evolving"
    assert "公开 HTTP 和 HTTPS" in ref["system"] and ref["system"] != agent["system"]
    assert "http://example.org/demo" in c.cloud.prompts[0] and "https://example.org/case" in c.cloud.prompts[0]
    report, = c.api.get(REPORT, headers=H).json()["reports"]
    assert report["model_id"] == "doubao-seed-evolving" and report["status"] == "completed"
