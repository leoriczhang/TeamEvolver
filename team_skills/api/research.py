"""Bounded research submissions and tenant-admin-only review."""
from fastapi import APIRouter, Request
from starlette.exceptions import HTTPException

from session_ingestion.queries import SessionQueries
from team_skills.api.candidates import accepted, actor, command_id
from team_skills.api.common import read_json
from team_skills.config import load_skills_config
from team_skills.evolution.kernel.enums import SLUG_RE
from team_skills.evolution.repository import EvolutionRepository, digest, lock_key
from team_skills.evolution.research import NEXT
from team_skills.evolution.research_candidate import propose_report
from team_skills.evolution.research_inputs import clean
from team_skills.evolution.research_jobs import OPERATION, eligible, enqueue_report, reports
from team_skills.evolution.research_reader import public_links
from team_skills.evolution.research_study import STOP
from team_skills.library.repository import SkillLibraryError
from teamevolver.tenants.registry import current_tenant_id


def create_router(services):
    router = APIRouter(tags=["skills"])
    tx = services.tx

    @router.get(
        "/api/skill-evolution/research", summary="查看独立研究报告",
        description="租户管理员查询手动研究与单会话研究任务。研究报告不等于已验证的 Skill。",
    )
    async def listing(request: Request, limit: int = 20):
        actor(request)
        async with tx.tenant_tx(current_tenant_id()) as conn:
            return {"reports": await reports(conn, services, max(1, min(limit, 50)))}

    @router.post(
        "/api/skill-evolution/research/candidate", summary="预览或写入研究驱动的候选正文",
        description="只使用已完成报告和当前 Skill。携带预览指纹后写入待审候选，不发布。",
    )
    async def stage(request: Request):
        reviewer = actor(request)
        raw = await read_json(request)
        job, revision, preview = raw.get("job_id"), raw.get("revision"), raw.get("preview")
        if (set(raw) - {"job_id", "revision", "preview", "edits"}
                or type(revision) is not int or not isinstance(job, str)
                or not job.startswith("research:") or len(job) > 200 or "\x00" in job
                or ("preview" in raw and (not isinstance(preview, str) or len(preview) != 64))):
            raise HTTPException(400, "请提交报告编号、当前配置版本和有效的预览指纹")
        try:
            return await propose_report(services, current_tenant_id(), reviewer, job=job, revision=revision,
                                        edits=raw.get("edits"), preview=preview)
        except SkillLibraryError as exc:
            raise HTTPException(exc.status_code, str(exc)) from None

    @router.post(
        "/api/skill-evolution/research", status_code=202, summary="提交历史会话研究",
        description="以 revision、session_ids 发起研究，或用 previous_job_id 追问。stop_job_id 停止研究。",
    )
    async def submit(request: Request):
        reviewer = actor(request)
        tenant = current_tenant_id()
        raw = await read_json(request)
        if "stop_job_id" in raw:
            job = raw["stop_job_id"]
            if (set(raw) != {"stop_job_id"} or not isinstance(job, str)
                    or not job.startswith("research:") or len(job) > 200 or "\x00" in job):
                raise HTTPException(400, "请指定有效的研究任务")
            async with tx.tenant_tx(tenant) as conn:
                await lock_key(conn, tenant, f"command:{job}")
                repo = EvolutionRepository(tx)
                command = await repo.command(conn, job)
                if not command or command["payload"].get("operation") != OPERATION:
                    raise HTTPException(404, "研究任务不存在")
                if not await repo.branch(conn, job, STOP):
                    if command["result"] is not None:
                        raise HTTPException(409, "研究已结束")
                    await repo.save_branch(conn, tenant_id=tenant, command_id=job, key=STOP,
                                           session_ids=[], result={"actor": reviewer})
                return accepted(command)
        previous_id, instruction = raw.get("previous_job_id"), raw.get("instruction")
        ids, target = raw.get("session_ids"), raw.get("target_skill", "")
        if previous_id is not None:
            if (set(raw) != {"revision", "previous_job_id", "instruction"} or type(raw.get("revision")) is not int
                    or not isinstance(previous_id, str) or not previous_id.startswith("research:")
                    or len(previous_id) > 200 or "\x00" in previous_id
                    or not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 1000
                    or not clean(instruction)):
                raise HTTPException(400, "请选择上一版研究报告并提供 1–1000 字追问")
        elif (set(raw) - {"revision", "session_ids", "target_skill"} or type(raw.get("revision")) is not int
                or not isinstance(ids, list) or not ids
                or any(not isinstance(i, str) or not i.strip() or len(i) > 512 or "\x00" in i for i in ids)
                or not isinstance(target, str) or (target and (len(target) > 128 or not SLUG_RE.fullmatch(target)))):
            raise HTTPException(400, "需要当前设置版本、会话归档 ID 和有效的可选 Skill 名称")
        try:
            instruction_urls = public_links(instruction or "", strict=True)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        job = command_id(request, "research")
        async with tx.tenant_tx(tenant) as conn:
            config = await load_skills_config(services.extras["config_repo"], conn)
            if config.get("research_enabled") is not True or raw["revision"] != config.revision:
                raise HTTPException(409, "深度研究未启用或设置已更新，请重新读取运行策略")
            if not previous_id and config.get("research_depth") != "deep" and len(ids) > 10:
                raise HTTPException(400, "标准研究最多选择 10 条会话")
            await lock_key(conn, tenant, f"command:{job}")
            prior = await EvolutionRepository(tx).command(conn, job)
            if prior:
                if prior["request_hash"] != digest(raw):
                    raise HTTPException(409, "相同请求标识已用于其他研究任务")
                return accepted(prior)
            previous = None
            repo = EvolutionRepository(tx)
            if previous_id:
                await lock_key(conn, tenant, "research-followup:" + previous_id)
                previous = await repo.command(conn, previous_id)
                if not previous or previous["payload"].get("operation") != OPERATION:
                    raise HTTPException(404, "研究报告不存在")
                frozen = previous["payload"]
                result = previous.get("result") or {}
                if (result.get("status") not in {"completed", "empty"} or not result.get("ma_session_id")
                        or frozen.get("parent_cycle") or not frozen.get("root_job_id")
                        or frozen["config"].get("research_grant") != config.get("research_grant")
                        or await repo.branch(conn, previous_id, NEXT)):
                    raise HTTPException(409, "请选择当前研究授权下最新完成的独立报告，不能并发追问")
                ids, target = frozen["session_ids"], frozen["target_skill"]
            query = SessionQueries(tx)
            sources = {}
            requested = list(dict.fromkeys(sid.strip() for sid in ids))
            rows = await query.research_sources(conn, requested)
            owners = {r["meta"]["analysis_owner"] for r in rows.values() if r["meta"].get("analysis_owner")}
            rows.update(await query.research_sources(conn, list(owners - rows.keys())))
            for sid in requested:
                row = rows.get(sid)
                if row and (owner := row["meta"].get("analysis_owner")):
                    row = rows.get(owner)
                if not row:
                    raise HTTPException(404, "会话归档不存在或尚未完成")
                if not eligible(row, config, target):
                    raise HTTPException(409, "所选会话不可用于研究，请检查分析状态、授权和证据范围")
                sources[row["session_id"]] = row
            if len({s["meta"].get("ma_connection_id") or "" for s in sources.values()}) > 1:
                raise HTTPException(400, "一个研究任务只能使用同一连接的会话")
            if previous:
                if any(sources.get(s["session_id"], {}).get("content_hash") != s["content_hash"]
                       for s in frozen["sources"]):
                    raise HTTPException(409, "来源会话已变化，请新建研究")
                await repo.save_branch(conn, tenant_id=tenant, command_id=previous_id, key=NEXT,
                                       session_ids=[], result={"job_id": job})
            return accepted(await enqueue_report(
                conn, services, tenant, job, config, sources.values(), target=target, actor=reviewer,
                request=raw, previous=previous, instruction=clean(instruction, 1000), instruction_urls=instruction_urls,
            ))

    return router
