"""Durable Ark research turns. Workers yield between polls and never run a local fallback."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from session_ingestion.evolution_consent import allows_learning
from session_ingestion.queries import SessionQueries
from session_ingestion.schemas import session_payload_hash
from session_ingestion.skill_versions import used_skill_names
from team_skills.commands import enqueue_command
from team_skills.config import SkillsModuleConfig, load_skills_config
from team_skills.evolution.evidence_range import matches
from team_skills.evolution.repository import EvolutionRepository, digest, lock_key, unpack
from team_skills.evolution.research import NEXT, PROGRESS, SEND, SESSION, STEPS, advance, marker, phase
from team_skills.evolution.research_inputs import brief, signals
from team_skills.evolution.research_reader import public_links
from team_skills.evolution.research_settings import DEFAULT_MODEL, LEGACY_DEFAULT_MODEL, still_allowed
from team_skills.evolution.research_setup import setup_state
from team_skills.evolution.research_study import STAGES, STOP, STUDY, initial, skill_outline
from teamevolver.runtime import HandlerResult

OPERATION = "external_research"
APPLIED = "__research_candidate__"
_TERMINAL = {"failed", "cancelled", "succeeded"}


class ResearchPending(Exception):
    """A cloud report is running. Resume with the original frozen inputs."""


def eligible(row, config, target=""):
    if (not row or not row["content_ref"] or not row["content_hash"] or not allows_learning(row)
            or row["meta"].get("analysis_owner") or row["meta"].get("analysis_pending")
            or row["meta"].get("evolution_eligible") is False or row["decision"] not in {"valuable", "skipped"}):
        return False
    connection = row["meta"].get("ma_connection_id")
    rules = [r for r in config.get("ma_evidence_ranges") or [] if r["connection_id"] == connection]
    return not rules or any(matches(row, r) and (not target or target == r["skill_name"]) for r in rules)


async def enqueue_report(conn, services, tenant, job, config, sources, *, target="", actor="", request=None,
                         previous=None, instruction="", instruction_urls=(), parent="", methods=None, outline=None):
    selected = [{k: item[k] for k in ("session_id", "content_ref", "content_hash")} for item in sources]
    pinned = {key: value for key, value in config.config.items()
              if key.startswith("research_") or key == "ma_evidence_ranges"}
    payload = {"operation": OPERATION, "actor": actor, "target_skill": target, "root_job_id": job, "version": 1,
               "config": {**pinned, "prompt_snapshot": {}}, "config_revision": config.revision,
               "sources": selected, "session_ids": [s["session_id"] for s in selected],
               "parent_cycle": parent, "methods": methods or []}
    if config.get("research_depth") == "deep":
        payload.update(study_version=1, skill_outline=outline or {})
    # Keep historical receipts and follow-ups tied to the actual original default.
    if config.get("research_binding") == "auto" and not config.get("research_model_id"):
        payload["default_model"] = DEFAULT_MODEL
    if previous:
        prior = previous["payload"]
        payload["default_model"] = prior.get("default_model", LEGACY_DEFAULT_MODEL)
        links = list(dict.fromkeys([*instruction_urls, *prior.get("instruction_urls", [])]))
        payload["instruction_urls"] = links if payload.get("study_version") else links[:8]
        payload["previous_marker"] = previous["result"].get("last_marker") or marker(tenant, previous["command_id"])
        payload.update(root_job_id=prior["root_job_id"], version=prior["version"] + 1,
                       previous_job_id=previous["command_id"], ma_session_id=previous["result"]["ma_session_id"],
                       instruction=instruction)
    command, _ = await enqueue_command(
        conn, services, tenant_id=tenant, command_id=job, kind="skill.evolve",
        request=request or {"sources": selected, "target_skill": target}, payload=payload,
    )
    return command


async def on_archive(conn, services, tenant, session_id, session):
    """Queue one report per distinct correction, without consuming the business Session."""
    if not allows_learning(session):
        return
    config = await load_skills_config(services.extras["config_repo"], conn)
    if config.get("research_enabled") is not True or config.get("evolution_trigger_mode") != "automatic":
        return
    observed = signals([session])
    if not observed["triggers"] or (set(config.get("research_sources")) == {"references"}
            and not observed["urls"] and not public_links(config.get("research_goal") or "")):
        return
    row = await SessionQueries(services.tx).get_session(conn, session_id=session_id)
    names = [name for name in used_skill_names(session) if name != "te-connect"]
    target = names[0] if len(names) == 1 else ""
    if not eligible(row, config, target):
        return
    job = "research:auto:" + digest([session_id, observed["triggers"], config.get("research_grant")])
    if not await EvolutionRepository(services.tx).has_command(conn, tenant, job):
        await enqueue_report(conn, services, tenant, job, config, [row], target=target, actor="scheduler")


async def run_report(task, services, payload):
    tenant, tx, job = task.tenant_id, services.tx, task.task_id
    config = SkillsModuleConfig(payload["config_revision"], payload["config"])
    target = payload["target_skill"]
    repo = EvolutionRepository(tx)
    async with tx.tenant_tx(tenant) as conn:
        steps = await repo.branches(conn, job, [*STEPS, STUDY, STOP])
        queued = await services.tasks.get(conn, task_id=job)
    stop = STOP in steps
    study = (steps.get(STUDY) or initial(payload)) if payload.get("study_version") else None
    done = study["done"] if study else steps
    sid = (done.get(SESSION) or {}).get("id") or (study and study["main"]) or payload.get("ma_session_id", "")

    async def finish(status, reason, **extra):
        async with tx.tenant_tx(tenant) as conn:
            await services.tasks.require_current(conn, task)
            await lock_key(conn, tenant, f"command:{job}")
            if status != "stopped" and await repo.branch(conn, job, STOP):
                status, reason, extra = "stopped", "已停止本地研究，请在方舟核对已提交的任务。", {}
            if study:
                await repo.checkpoint_study(conn, tenant_id=tenant, command_id=job, key=STUDY, state={})
            await repo.finish(conn, job, {
                "status": status, "reason": reason, "findings": [], "ma_session_id": sid,
                "session_ids": payload["session_ids"], "skill_name": target, **extra,
            })
        return HandlerResult.succeed(job)

    if not payload.get("root_job_id") or not await still_allowed(services, tenant, config):
        return await finish("skipped", "研究授权已变更，已停止本地处理。已提交的云端任务可能仍在运行。")
    if stop and SEND not in done:
        return await finish("stopped", "已停止后续研究。")
    if (not stop and config.get("research_depth") != "deep" and
            (datetime.now(timezone.utc) - queued["created_at"]).total_seconds() > 2400):
        return await finish("failed", "已超过研究等待上限，请在方舟核对。")
    async with tx.tenant_tx(tenant) as conn:
        if parent := payload.get("parent_cycle"):
            state = await services.tasks.get(conn, task_id=parent)
            if not state or state["cancel_requested"] or state["status"] in _TERMINAL:
                return HandlerResult.cancelled()
        changed = False
        rows = await SessionQueries(tx).research_sources(conn, payload["session_ids"])
        for source in payload["sources"]:
            row = rows.get(source["session_id"])
            if not eligible(row, config, target) or row["content_hash"] != source["content_hash"]:
                changed = True
                break
    if not stop and (changed or not payload["sources"]):
        return await finish("skipped", "归档内容或授权已变化，请按最新会话重新研究。")

    async def prepare():
        signals_data = {"examples": [], "urls": []}
        for source in payload["sources"]:
            get = services.extras["session_payloads"].get_session
            session = await asyncio.to_thread(get, source["content_ref"])
            if not allows_learning(session) or session_payload_hash(session) != source["content_hash"]:
                return None
            parts = signals([session], manual=True, deep=bool(study))
            for key in signals_data:
                signals_data[key].extend(parts[key])
            del session
        leads = []
        if payload.get("parent_cycle"):
            async with tx.tenant_tx(tenant) as conn:
                leads = await repo.research_quotes(
                    conn, sources={s["session_id"]: s["content_hash"] for s in payload["sources"]},
                    grant=config.get("research_grant"), skill=target,
                )
        return brief(config, payload, (), marker(tenant, job), leads=leads, prepared=signals_data)

    automatic = config.get("research_binding") == "auto" and config.get("research_namespace")
    resources = None
    if automatic:
        async with tx.tenant_tx(tenant) as conn:
            resources = await setup_state(conn, services, config)
        if resources and resources["status"] == "pending":
            return HandlerResult.defer("research_setup_pending", backoff_seconds=6)
        if not resources or resources["status"] != "ready":
            return await finish("failed", "云端研究资源未就绪，请在运行策略中重新检查。")
    outcome = await advance(task, services, config, payload, done, prepare, resources=resources, study=study, stop=stop)
    if stop and (isinstance(outcome, HandlerResult) or outcome["status"] != "stopped"):
        return await finish("stopped", "已停止本地研究，未确认云端中断，请在方舟核对。")
    if isinstance(outcome, HandlerResult):
        return outcome
    return await finish(**outcome)


async def research(services, tenant, config, methods, *, task, sessions, skill, bundle=None):
    """Fork an independently polled cloud job. The parent cycle owns no MA resources."""
    if not sessions or not await still_allowed(services, tenant, config):
        return []
    if (set(config.get("research_sources")) == {"references"} and not public_links(config.get("research_goal") or "")
            and not signals(sessions, manual=True)["urls"]):
        return []
    repo = EvolutionRepository(services.tx)
    job = "research:plan:" + digest([task.task_id, skill])
    async with services.tx.tenant_tx(tenant) as conn:
        await services.tasks.require_current(conn, task)
        command = await repo.command(conn, job)
        if command:
            if command["result"] is not None:
                frozen = command["payload"]
                if frozen.get("study_version") and frozen.get("skill_outline") != skill_outline(bundle):
                    return []
                available = {(s["session_id"], s.get("content_hash")) for s in sessions}
                if any((s["session_id"], s["content_hash"]) not in available for s in frozen["sources"]):
                    return []
                return [{**f, "report_id": job} for f in command["result"].get("findings", [])]
            child = await services.tasks.get(conn, task_id=job)
            if not child or child["status"] in _TERMINAL:
                return []
            raise ResearchPending()
        # Only authorized archive bytes that actually support a method.
        sources = []
        ordered = sorted(sessions, key=lambda s: not signals([s], manual=True)["urls"])
        if config.get("research_depth") != "deep":
            ordered = ordered[:10]
        rows = await SessionQueries(services.tx).research_sources(conn, [s["session_id"] for s in ordered])
        for session in ordered:
            row = rows.get(session["session_id"])
            if eligible(row, config, skill) and row["content_hash"] == session.get("content_hash"):
                sources.append(row)
        if not sources:
            return []
        plans = [{key: m.get(key) for key in ("methodology_id", "when", "procedure", "acceptance")} for m in methods]
        await enqueue_report(conn, services, tenant, job, config, sources, target=skill, actor="evolution",
                             methods=plans, parent=task.task_id, outline=skill_outline(bundle))
        await repo.save_branch(conn, tenant_id=tenant, command_id=task.task_id, key="__await_cloud__:" + skill,
                               session_ids=[], result={"job_id": job})
    raise ResearchPending()


async def pending_research(services, tenant, job):
    """Poll only tiny local receipts before opening a Skill snapshot or reloading Sessions."""
    repo = EvolutionRepository(services.tx)
    async with services.tx.tenant_tx(tenant) as conn:
        children = await conn.fetch(
            f"SELECT result->>'job_id' AS id FROM {repo.schema}.skill_evolution_branches "
            "WHERE command_id=$1 AND starts_with(branch_key,'__await_cloud__:')", job,
        )
        for row in children:
            task = await services.tasks.get(conn, task_id=row["id"])
            if task and task["status"] not in _TERMINAL:
                return True
    return False


async def reports(conn, services, limit):
    schema = services.tx.pool.schema
    rows = await conn.fetch(
        "SELECT c.command_id,c.created_at,c.payload->>'target_skill' AS target,"
        "c.payload->'session_ids' AS session_ids,c.result,c.payload->>'root_job_id' AS root,"
        "c.payload->>'version' AS version,c.payload->>'parent_cycle' AS parent,"
        "c.payload->>'default_model' AS original_default,"
        "c.payload#>>'{config,research_grant}' AS grant_id,c.payload#>>'{config,research_goal}' AS goal,"
        "c.payload#>>'{config,research_model_id}' AS model,c.payload#>>'{config,research_binding}' AS binding,"
        " (SELECT jsonb_object_agg(b.branch_key,CASE WHEN b.branch_key=$4 THEN "
        "b.result - ARRAY['brief','candidates','findings','scan','seen','provisional','urls'] ELSE b.result END) "
        f"FROM {schema}.skill_evolution_branches b "
        "WHERE b.command_id=c.command_id AND b.branch_key=ANY($3::text[])) AS steps "
        f"FROM {schema}.skill_commands c WHERE c.kind='skill.evolve' AND c.payload->>'operation'=$1 "
        "ORDER BY c.created_at DESC,c.command_id LIMIT $2", OPERATION, limit,
        [*STEPS, NEXT, STOP, STUDY, APPLIED], STUDY,
    )
    config = await load_skills_config(services.extras["config_repo"], conn)
    output = []
    for row in rows:
        done = unpack(row["steps"]) or {}
        study = done.get(STUDY) or {}
        stopping = STOP in done
        if study:
            done.update(study["done"])
        result = unpack(row["result"]) or {}
        status = result.get("status")
        if not status:
            task = await services.tasks.get(conn, task_id=row["command_id"])
            status = task["status"] if task else "failed"
            if status == "retry_wait" and (SEND in done or study):
                status = "running"
        sid = result.get("ma_session_id") or study.get("main") or (done.get(SESSION) or {}).get("id", "")
        state = phase(done)
        if study:
            state = STAGES[study["stage"]]
            if study["stage"] in ("collect", "review", "assess"):
                state += f" · 问题 {study['index'] + 1}/{len(study['questions'])} · 第 {study['round']} 轮"
        if stopping:
            state = "正在停止"
        can_continue = bool(sid and status in {"completed", "empty"} and not row["parent"] and NEXT not in done
                            and config.get("research_enabled") and config.get("research_grant") == row["grant_id"])
        output.append({"job_id": row["command_id"], "created_at": row["created_at"].isoformat(),
                       "goal": row["goal"] or "",
                       "model_id": row["model"] or ((row["original_default"] or LEGACY_DEFAULT_MODEL)
                                                    if row["binding"] == "auto" else ""),
                       "skill_name": row["target"] or "", "session_ids": unpack(row["session_ids"]) or [],
                       "root_job_id": row["root"] or row["command_id"], "version": int(row["version"] or 1),
                       "ma_session_id": sid, "can_continue": can_continue,
                       "candidate_id": (done.get(APPLIED) or {}).get("candidate_id", ""),
                       "candidate_revision": (done.get(APPLIED) or {}).get("candidate_revision"),
                       "can_stage": bool(status == "completed" and not row["parent"] and row["target"]
                                         and NEXT not in done and APPLIED not in done and result.get("findings")
                                         and config.get("research_enabled")),
                       "decision": result.get("decision", ""),
                       "diagnosis": result.get("diagnosis") or study.get("diagnosis", ""),
                       "questions": result.get("questions") or study.get("answers", []),
                       "turns": result.get("turns") or study.get("step", 0),
                       "active_review": ((done.get(SESSION) or {}).get("id", "")
                                         if study.get("stage") == "review" else ""),
                       "stopping": stopping and not result,
                       "phase": state if status in {"running", "retry_wait", "queued"} else "",
                       "tool_names": result.get("tool_names") or list(dict.fromkeys(
                           [*study.get("tool_names", []), *done.get(PROGRESS, {}).get("tool_names", [])])),
                       "status": status, "reason": result.get("reason", ""), "findings": result.get("findings", [])})
    return output
