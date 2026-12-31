"""Durable MA reports, revocation, restart, follow-ups and Skill Evolution handoff."""
from types import SimpleNamespace

import pytest

from session_ingestion.schemas import session_payload_hash
from team_skills.config import load_skills_config
from team_skills.evolution import research_jobs
from team_skills.evolution.repository import EvolutionRepository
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
SESSION = {"turns": [
    {"prompt_text": "制作产品网页", "response_text": "首屏罗列了六项功能。"},
    {"prompt_text": "效果不好，参考这个 Demo " + REFERENCE, "response_text": "已经修改首屏。"},
], "used_skills": ["product-page"]}


@pytest.fixture
def setup(pg_env, tmp_path, monkeypatch):
    monkeypatch.setenv("TEAMEVOLVER_SECRET_MASTER_KEY", "isolated-test-key")
    pg = pg_env
    cloud = Cloud()
    reads = []

    def read(ref):
        reads.append(ref)
        return SESSION

    def worker():
        return build_services(role="worker", tx=pg.tx, handlers=register_handlers(), extras={
            "ma_research_client_factory": cloud.client, "config_repo": ConfigRepository(pg.tx),
            "session_payloads": SimpleNamespace(get_session=read),
        })

    def tick():
        ready(pg)
        assert pg.tx.pool.run(process_once(worker(), owner_id="study", kinds=["skill.evolve"]))

    def save(**patch):
        revision = client.get(SETTINGS, headers=H).json()["revision"]
        response = client.put(SETTINGS, headers=H, json={"revision": revision, "evolve": patch})
        assert response.status_code == 200, response.text
        return response.json()["revision"]

    def reports():
        response = client.get(REPORT, headers=H)
        assert response.status_code == 200, response.text
        return response.json()["reports"]

    def post(body, key="manual"):
        return client.post(REPORT, headers={**H, "Idempotency-Key": key}, json=body)

    _run(pg, "default", lambda conn: conn.execute(
        "INSERT INTO sessions(tenant_id,session_id,source,user_id,decision,content_ref,content_hash,meta) "
        "VALUES ('default','s1','conversation','one','valuable','archive',$1,'{}'),"
        "('default','s2','push','one','valuable','archive',$1,'{\"analysis_owner\":\"s1\"}'),"
        "('default','no','push','one','valuable','archive',$1,'{\"evolution_eligible\":false}')",
        session_payload_hash(SESSION)))
    with _pod(pg, tmp_path, monkeypatch, pod="research") as client:
        _login(client, bootstrap=True)
        rev = save(**CLOUD)
        yield SimpleNamespace(pg=pg, client=client, rev=rev, post=post, save=save, reports=reports, tick=tick,
                              cloud=cloud, worker=worker, reads=reads,
                              raw={"revision": rev, "session_ids": ["s1", "s2"]})


def test_research_waits_without_rereading_inputs_and_follows_up_in_one_session(setup):
    e = setup
    assert e.post({**e.raw, "session_ids": ["no"]}).status_code == 409
    created = e.post(e.raw)
    assert created.status_code == 202, created.text
    job = created.json()["job_id"]
    assert e.post(e.raw).json()["job_id"] == job
    follow = {"revision": e.rev, "previous_job_id": job,
              "instruction": "增加对照方案 http://demo.example.com/contrast?theme=light"}
    assert e.post(follow, "early").status_code == 409
    e.tick()
    assert e.reports()[0]["status"] == "running"
    e.cloud.running = True
    e.tick()
    assert not e.reports()[0]["findings"]
    assert e.reports()[0]["tool_names"] == ["web_fetch"]
    e.cloud.running = False
    e.tick()
    report, = e.reports()
    assert report["can_continue"] and report["session_ids"] == ["s1"] and report["version"] == 1
    assert report["findings"][0]["url"] == REFERENCE and report["tool_names"] == ["web_fetch"]
    assert e.reads == ["archive"]
    assert e.client.get(REPORT, headers={"X-Tenant-Id": "alpha"}).json()["reports"] == []
    assert e.post(follow, "v2").status_code == 202
    assert e.post(follow, "v2").status_code == 202
    assert e.post(follow, "race").status_code == 409
    e.tick()
    e.tick()
    latest, original = e.reports()
    assert "http://demo.example.com/contrast?theme=light" in e.cloud.prompts[-1]
    assert latest["root_job_id"] == job and latest["version"] == 2 and not original["can_continue"]
    assert original["findings"] == report["findings"] and latest["findings"][0]["procedure"].endswith("第2版")
    assert len(e.cloud.sessions) == 1 and len(e.cloud.posts) == 3 and "增加对照方案" in e.cloud.prompts[-1]
    for table in ("skill_evolution_sessions", "skill_candidates", "skill_experience_sessions"):
        assert not _run(e.pg, "default", lambda conn: conn.fetchval(f"SELECT count(*) FROM {table}"))


def test_research_reconciles_both_lost_post_receipts_with_no_resend(setup):
    e = setup
    e.cloud.lost.update({"create", "send"})
    assert e.post(e.raw).status_code == 202
    e.tick()
    e.tick()
    e.tick()
    assert e.reports()[0]["status"] == "completed" and len(e.cloud.posts) == 2


def test_automatic_single_report_and_revocation(setup):
    e = setup

    async def archive(conn):
        await research_jobs.on_archive(conn, e.worker(), "default", "s1", SESSION)

    _run(e.pg, "default", archive)
    assert e.reports() == []
    e.save(evolution_trigger_mode="automatic")
    _run(e.pg, "default", archive)
    _run(e.pg, "default", archive)
    job, = e.reports()
    assert job["skill_name"] == "product-page"
    e.save(research_enabled=False)
    e.save(research_enabled=True)
    e.tick()
    assert e.reports()[0]["status"] == "skipped" and not e.cloud.posts


def test_changed_ownership_cannot_continue_or_reuse_another_cloud_session(setup):
    e = setup
    e.post(e.raw)
    e.tick()
    e.cloud.sessions["sesn-cloud-1"]["tags"] = []
    e.tick()
    assert e.reports()[0]["status"] == "failed" and not e.reports()[0]["findings"]


def test_research_handoff_to_evolution_is_fenced_and_resumable(setup):
    e = setup
    assert e.post(e.raw).status_code == 202
    e.tick()
    e.tick()
    e.cloud.method = "method-1"
    services = e.worker()
    job = "evolve:test"
    t = SimpleNamespace(task_id=job, tenant_id="default")
    methods = [{"methodology_id": "method-1", "procedure": "对比成效"}]
    sessions = [{**SESSION, "session_id": "s1", "content_hash": session_payload_hash(SESSION)}]

    async def prepare(conn):
        from team_skills.commands import enqueue_command

        cfg = await load_skills_config(ConfigRepository(e.pg.tx), conn)
        await enqueue_command(conn, services, tenant_id="default", command_id=job, kind="skill.evolve", request={},
                              payload={"config_revision": cfg.revision, "config": cfg.config})
        await conn.execute("UPDATE worker_tasks SET available_at=now()+interval '1 hour' WHERE task_id=$1", job)
        return cfg

    cfg = _run(e.pg, "default", prepare)
    from unittest.mock import AsyncMock

    services.tasks.require_current = AsyncMock()

    async def cycle():
        return await research_jobs.research(services, "default", cfg, methods, task=t, sessions=sessions,
                                            skill="product-page")

    with pytest.raises(research_jobs.ResearchPending):
        e.pg.tx.pool.run(cycle())
    assert e.pg.tx.pool.run(research_jobs.pending_research(services, "default", job))
    e.tick()
    e.tick()
    assert not e.pg.tx.pool.run(research_jobs.pending_research(services, "default", job))
    assert e.pg.tx.pool.run(cycle())[0]["methodology_id"] == "method-1"
    assert not e.reports()[0]["can_continue"]
    assert "prior_excerpts_to_recheck" in e.cloud.prompts[-1]
    assert _run(e.pg, "default", lambda conn: EvolutionRepository(e.pg.tx).has_command(conn, "default", job))


def _deep(prompt, finding):
    if "任务阶段 PLAN" in prompt:
        return {"diagnosis": "首屏缺少结果", "questions": [
            {"methodology_id": "lead", "question": "应该先讲什么", "acceptance": "能复述结果",
             "alternative": "可能是字号过小"}]}
    if "任务阶段 COLLECT" in prompt:
        return {"findings": [{**finding, "trial": {"task": "演示新版", "baseline": "功能后看结果",
                              "variant": "结果后看功能", "checks": [{"op": "before", "a": "结果", "b": "功能"}]}}]}
    if "任务阶段 SYNTHESIZE" in prompt:
        return {"decision": "先解决演示顺序", "selection": [{"id": 1, "rationale": "符合反馈"}]}
    assert "任务阶段 REVIEW" in prompt
    return {"reviews": [{"id": 1, "verdict": "keep", "reason": "原文先强调对比",
                         "counterexample": "没有基线时不可对比", "partner": 0}]}


def _start_deep(e, **settings):
    rev = e.save(research_depth="deep", **settings)
    e.cloud.study = _deep
    res = e.post({**e.raw, "revision": rev})
    assert res.status_code == 202, res.text
    return rev, res.json()["job_id"]


def test_deep_plans_persists_reviews_and_continues_in_main_session(setup):
    e = setup
    rev, job = _start_deep(e)
    e.cloud.lost.update({"create", "send"})
    for _ in range(4):
        e.tick()
    report, = e.reports()
    assert "检索与对照" in report["phase"] and report["diagnosis"] == "首屏缺少结果"
    assert not report["findings"] and len(e.cloud.sessions) == 1
    e.tick()
    assert "独立复核" in e.reports()[0]["phase"]
    e.tick()
    assert len(e.cloud.sessions) == 2
    assert e.cloud.sessions["sesn-cloud-1"]["tags"] != e.cloud.sessions["sesn-cloud-2"]["tags"]
    e.tick()
    assert "综合取舍" in e.reports()[0]["phase"]
    e.tick()
    assert "sesn-cloud-2" not in e.cloud.prompts[-1]
    e.tick()
    report, = e.reports()
    assert report["status"] == "completed" and report["turns"] == 4 and report["questions"][0]["accepted"] == 1
    assert report["questions"][0]["review_sessions"] == ["sesn-cloud-2"]
    assert report["decision"] == "先解决演示顺序" and report["findings"][0]["rationale"] == "符合反馈"
    finding, = report["findings"]
    assert finding["counterexample"] == "没有基线时不可对比"
    assert finding["trial"]["checks"][0]["variant"] and not finding["trial"]["checks"][0]["baseline"]
    assert len(e.cloud.prompts) == 4
    assert e.post({"revision": rev, "previous_job_id": job, "instruction": "再核对首屏"}, "again").status_code == 202
    e.tick()
    assert e.cloud.posts[-1].endswith("/sesn-cloud-1/events")
    assert "再核对首屏" in e.cloud.prompts[-1]


def test_deep_unbounded_running_and_explicit_interrupt(setup):
    e = setup
    _, job = _start_deep(e)
    e.tick()
    _run(e.pg, "default", lambda conn: conn.execute(
        "UPDATE worker_tasks SET created_at=now()-interval '4 days' WHERE task_id=$1", job))
    _run(e.pg, "default", lambda conn: conn.execute(
        """UPDATE skill_evolution_branches SET result=jsonb_set(result, '{done,__ma_send_intent__,at}', '1')
        WHERE command_id=$1""", job))
    e.cloud.running = True
    e.tick()
    assert e.reports()[0]["status"] == "running"
    for _ in range(2):
        assert e.post({"stop_job_id": job}, "stop").status_code == 202
    assert e.reports()[0]["stopping"]
    e.tick()
    assert e.cloud.interrupts == ["sesn-cloud-1"]
    assert e.reports()[0]["status"] == "stopped" and not e.reports()[0]["findings"]


def test_deep_unverified_reviewer_and_repeated_gap_never_approve(setup):
    e = setup
    _start_deep(e)
    for _ in range(5):
        e.tick()
    e.cloud.history["sesn-cloud-2"] = [event for event in e.cloud.history["sesn-cloud-2"]
                                      if event["type"] != "agent.tool_result"]
    e.tick()
    assert "第 2 轮" in e.reports()[0]["phase"]
    e.tick()
    assert "需重读" not in e.cloud.prompts[-1] and "请在指定链接" in e.cloud.prompts[-1]
    for _ in range(5):
        if e.reports()[0]["status"] == "empty":
            break
        e.tick()
    report, = e.reports()
    assert report["status"] == "empty" and not report["findings"] and report["questions"][0]["gap"]


def test_deep_permission_change_blocks_next_turn(setup):
    e = setup
    _start_deep(e)
    e.tick()
    e.tick()
    e.save(research_enabled=False)
    e.tick()
    assert e.reports()[0]["status"] == "skipped" and len(e.cloud.prompts) == 1


def test_deep_stop_does_not_interrupt_a_foreign_turn(setup):
    e = setup
    _, job = _start_deep(e)
    e.tick()
    e.cloud.running = True
    e.cloud.history["sesn-cloud-1"].append({"type": "user.message", "content": "another user"})
    assert e.post({"stop_job_id": job}, "stop").status_code == 202
    e.tick()
    assert e.reports()[0]["status"] == "stopped" and not e.cloud.interrupts


def test_read_only_key_status_cannot_be_written(setup):
    e = setup
    raw = {"revision": e.rev, "evolve": {"research_api_key_configured": False}}
    assert e.client.put(SETTINGS, headers=H, json=raw).status_code == 400
    assert e.client.get(SETTINGS, headers=H).json()["evolve"]["research_api_key_configured"] is True


def test_stopping_unsubmitted_study_does_not_start_a_billable_session(setup):
    e = setup
    _, job = _start_deep(e)
    assert e.post({"stop_job_id": job}, "stop").status_code == 202
    e.tick()
    assert e.reports()[0]["status"] == "stopped"
    assert e.cloud.posts == []


def test_incomplete_deep_plan_requests_correction_in_the_original_session(setup):
    e = setup
    _start_deep(e)

    def partial(prompt, finding):
        if len(e.cloud.prompts) == 1:
            return {"diagnosis": "有诊断，但未拆题"}
        return _deep(prompt, finding)

    e.cloud.study = partial
    for _ in range(10):
        e.tick()
    report, = e.reports()
    assert report["status"] == "completed" and report["turns"] == 5
    assert "上次输出不完整" in e.cloud.prompts[1] and "上次输出不完整" not in e.cloud.prompts[2]
    assert e.cloud.prompts[0].splitlines()[0] != e.cloud.prompts[1].splitlines()[0]
    assert len(e.cloud.sessions) == 2


def test_invalid_deep_output_cannot_repeat_forever_or_return_partial_evidence(setup):
    e = setup
    _start_deep(e)
    e.cloud.study = lambda *_: {"diagnosis": "没有研究问题"}
    for _ in range(4):
        e.tick()
    report, = e.reports()
    assert report["status"] == "failed" and not report["findings"] and "补正" in report["reason"]
    assert len(e.cloud.prompts) == 2 and len(e.cloud.sessions) == 1


@pytest.mark.parametrize("existing", [False, True])
def test_report_stages_real_review_points_and_preserves_the_published_skill(setup, existing):
    from team_skills.candidates.repository import CandidateRepository
    from team_skills.config import BundleLimits
    from team_skills.library.repository import SkillLibraryRepository
    from tests.support.skills import _skill_md

    e = setup
    name = "product-page"
    library = SkillLibraryRepository(e.pg.tx)
    repo = CandidateRepository(e.pg.tx)
    base = {"SKILL.md": _skill_md(name), "references/a.md": b"original"}

    async def seed(conn):
        await library.commit_bundle(conn, tenant_id="default", name=name, bundle=base, mutation_id="one",
                                    limits=BundleLimits())
        if existing:
            return await repo.create(conn, tenant_id="default", skill_name=name, base_version=1,
                                     bundle={**base, "references/a.md": b"pending"}, limits=BundleLimits(),
                                     detail={"session_ids": ["prior"]})

    live = _run(e.pg, "default", seed)
    job = e.post({**e.raw, "target_skill": name}).json()["job_id"]
    e.tick()
    e.tick()
    url = REPORT + "/candidate"
    request = {"job_id": job, "revision": e.rev}
    preview = e.client.post(url, headers=H, json=request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["status"] == "preview"
    bad = {**request, "preview": preview.json()["preview"],
           "edits": [{"ids": [1], "title": "另一种做法", "text": "更改预览后的内容"}]}
    assert e.client.post(url, headers=H, json=bad).status_code == 409
    body = {**request, "preview": preview.json()["preview"]}
    saved = e.client.post(url, headers=H, json=body)
    assert saved.status_code == 200, saved.text
    value = saved.json()
    assert value["candidate_revision"] == (2 if existing else 1)
    assert not live or live["candidate_id"] == value["candidate_id"]
    assert e.client.post(url, headers=H, json=body).json() == value
    row, = e.reports()
    assert row["candidate_id"] == value["candidate_id"] and not row["can_stage"]
    result = e.client.get("/api/skill-candidates/" + value["candidate_id"] + "/detail", headers=H)
    assert result.status_code == 200, result.text
    detail = result.json()
    assert detail["research_summary"] == {"changes": 1, "findings": 1}
    assert detail["review_status"] == "open" and detail["replay_verdict"] == ""
    assert "先展示对比第1版" in detail["candidate_skill_md"] and REFERENCE not in detail["candidate_skill_md"]
    assert "先展示对比第1版" in detail["skill_diff"]
    research, = [r for g in detail["change_groups"] for r in g.get("research", [])]
    source, = research["sources"]
    assert source["test"] and source["test"] not in detail["candidate_skill_md"]
    assert source["limit"] and source["limit"] not in detail["candidate_skill_md"]
    assert set(detail["session_ids"]) == ({"s1", "prior"} if existing else {"s1"})
    assert _run(e.pg, "default", lambda c: library.read_current_bundle(c, name))[1] == base
    pending = _run(e.pg, "default", lambda c: repo.read_bundle(c, value["candidate_id"]))
    assert pending["references/a.md"] == (b"pending" if existing else b"original")
