"""One bounded Worker visit to a cloud research turn. No local research engine."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone

import httpx

from team_skills.evolution.repository import EvolutionRepository, digest, lock_key
from team_skills.evolution.research_events import inspect_turn, parse_findings
from team_skills.evolution.research_inputs import media_blocks
from team_skills.evolution.research_scan import latest_user, read_stage
from team_skills.evolution.research_settings import DEFAULT_MODEL, MA_BASE_URL, research_token, still_allowed
from team_skills.evolution.research_setup import SYSTEM, SetupError, specs, verify
from team_skills.evolution.research_study import SAFETY, STOP, STUDY, stage_prompt, transition
from teamevolver.managed_agents import MAClient, MAError
from teamevolver.managed_agents.client import _bounded
from teamevolver.managed_agents.events import tag_values, text
from teamevolver.runtime import HandlerResult

CREATE = "__ma_create_intent__"
SESSION = "__ma_research_session__"
SEND = "__ma_send_intent__"
SENT = "__ma_sent__"
NEXT = "__ma_next_turn__"
PROGRESS = "__ma_progress__"
STEPS = [CREATE, SESSION, SEND, SENT, PROGRESS]
_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,199}")


def marker(tenant, job):
    return "TE_RESEARCH_TURN_" + digest([tenant, job])[:28]


def _owned(session, owner):
    return f"te-research:{owner}" in tag_values(session.get("tags"))


def _sid(value):
    ident = value.get("id") or value.get("session_id")
    if not isinstance(ident, str) or not _ID.fullmatch(ident):
        raise ValueError("Invalid MA session identity")
    return ident


class ResearchClient(MAClient):
    """Read backwards to the requested user turn. Do not load large historic reports or media into TE."""

    async def progress(self, sid, token):
        # One bounded peek per turn. No SSE connection or recurring history scan.
        params = {"order": "desc", "limit": 20, "types": ["user.message", "agent.tool_use"]}
        async with self.http.stream("GET", f"sessions/{sid}/events", params=params) as response:
            if response.status_code != 200:
                return []
            events = json.loads(await _bounded(response, 128 * 1024)).get("data", [])
        return inspect_turn(list(reversed(events)), "running", token)["tool_names"]

    async def turn_events(self, sid, token):
        cursor, events, remaining = None, [], 6 * 1024 * 1024
        for _ in range(12):
            params = {"order": "desc", "limit": 50}
            if cursor:
                params["page"] = cursor
            async with self.http.stream("GET", f"sessions/{sid}/events", params=params) as response:
                if response.status_code != 200:
                    raise MAError(response.status_code, "EventsUnavailable")
                raw = await _bounded(response, remaining)
            remaining -= len(raw)
            page = json.loads(raw)
            for event in page.get("data") or []:
                if not isinstance(event, dict):
                    raise ValueError("Invalid MA event")
                events.append(event)
                if event.get("type") == "user.message" and token in text(event):
                    return list(reversed(events))
            cursor = page.get("next_page")
            if not cursor:
                return list(reversed(events))
        raise MAError(413, "HistoryTooLong")


async def _recover(client, agent, owner):
    # A response may have been lost after POST. Look up the unique visible
    # receipt for our opaque tag. Never create another paid Session on ambiguity.
    cursor = None
    found = set()
    for _ in range(3):
        page = await client.page("sessions", agent_id=agent, limit=50, **({"page": cursor} if cursor else {}))
        found.update(_sid(row) for row in page.get("data", []) if _owned(row, owner))
        cursor = page.get("next_page")
        if not cursor:
            break
    if len(found) > 1:
        raise ValueError("Ambiguous MA research session")
    return next(iter(found), "")


def phase(done):
    if SENT in done:
        return "云端研究中"
    if SEND in done:
        return "核对云端消息"
    if SESSION in done:
        return "已绑定云端会话"
    if CREATE in done:
        return "核对云端会话"
    return "等待提交"


class StopRequested(Exception):
    """Discard a new side effect if stop was requested during preparation."""


async def advance(task, services, config, payload, done, prepare, *, resources=None, study=None, stop=False):
    """Return a result dict, or defer to release the worker lane between polls."""
    tenant, job = task.tenant_id, task.task_id
    root = payload["root_job_id"]
    reviewing = study and study["stage"] == "review"
    turn = [job, study["step"]] if study else job
    owner = digest([tenant, turn if reviewing else root])[:32]
    token = marker(tenant, turn)
    repo = EvolutionRepository(services.tx)
    agent = resources["agent_id"] if resources else config.get("research_agent_id")
    environment = resources["environment_id"] if resources else config.get("research_environment_id")
    model = config.get("research_model_id") or (DEFAULT_MODEL if resources else "")
    agent_ref = {"id": agent}
    if model:
        agent_ref.update(type="agent_with_overrides", model={"id": model})
    if resources:
        agent_ref["version"] = resources["agent_version"]
        if study:
            agent_ref["system"] = SAFETY
        elif not resources.get("public_http"):
            agent_ref["system"] = SYSTEM
    main = study["main"] if study else payload.get("ma_session_id", "")
    sid = (done.get(SESSION) or {}).get("id") or ("" if reviewing else main)

    async def save(step=None, **data):
        async with services.tx.tenant_tx(tenant) as conn:
            await services.tasks.require_current(conn, task)
            await lock_key(conn, tenant, f"command:{job}")
            if await repo.branch(conn, job, STOP):
                raise StopRequested()
            if step:
                data["at"] = datetime.now(timezone.utc).timestamp()
                done[step] = data
            if study:
                await repo.checkpoint_study(conn, tenant_id=tenant, command_id=job, key=STUDY, state=study)
            else:
                await repo.save_branch(conn, tenant_id=tenant, command_id=job, key=step, session_ids=[], result=data)

    def age(step):
        return datetime.now(timezone.utc).timestamp() - done[step]["at"]

    def result(status, reason, *, findings=None, tools=None):
        return {"status": status, "reason": reason, "ma_session_id": sid,
                "tool_names": tools or [], "findings": findings or []}

    def later():
        return HandlerResult.defer("ma_research_pending", backoff_seconds=15 if SENT in done else 10)

    async def visit(client):
        nonlocal sid
        if stop:
            if sid and SEND in done:
                current = await client.request("GET", f"sessions/{sid}")
                if current.get("status") == "running":
                    if (_sid(current) != sid or not _owned(current, owner)
                            or not await latest_user(client, sid, token)
                            or not await still_allowed(services, tenant, config)):
                        return result("stopped", "本地已停止。无法确认当前轮次，请在方舟核对。")
                    await client.request("POST", f"sessions/{sid}/events",
                                         json={"events": [{"type": "user.interrupt", "scope": "turn"}]})
                    return result("stopped", "已停止后续研究并向方舟发送本轮中断请求。")
            return result("stopped", "已停止研究，未采纳未完成的结果。")
        # Source archives and their potentially large attachments are not
        # deserialized again during polling. Only authorized public links leave TE.
        if SEND not in done:
            if study:
                urls = study["urls"]
                prompt = stage_prompt(study, token)
            else:
                prepared = await prepare()
                if not prepared:
                    return result("skipped", "没有可用的用户反馈或符合设置的公开参考链接。")
                prompt, urls = prepared
            if not sid:
                if CREATE in done:
                    sid = await _recover(client, agent, owner)
                    if not sid:
                        if age(CREATE) < 120:
                            return later()
                        return result("failed", "创建结果未确认，请在方舟核对标签 te-research:" + owner)
                else:
                    if not await still_allowed(services, tenant, config):
                        return result("skipped", "研究设置已变更。")
                    if resources:
                        await verify(client, "environments", environment, specs(config)["environments"])
                    await save(CREATE)
                    response = await client.request("POST", "sessions", json={
                        "agent": agent_ref, "environment_id": environment,
                        "tags": [{"key": "te-research", "value": owner}],
                    })
                    sid = _sid(response)
            elif SESSION not in done:
                # Follow-up: reject an active, changed or externally continued Session.
                previous = (study and study["previous"]) or marker(tenant, payload["previous_job_id"])
                current = await client.request("GET", f"sessions/{sid}")
                if _sid(current) != sid or not _owned(current, owner) or current.get("status") != "idle":
                    return result("failed", "上一轮未空闲或会话归属已变化，未发送追问。")
                if study:
                    valid = await latest_user(client, sid, previous)
                else:
                    events = await client.turn_events(sid, previous)
                    valid = inspect_turn(events, "idle", previous)["status"] == "idle"
                if not valid:
                    return result("failed", "云端已出现其他轮次，未追加追问。")
            if SESSION not in done:
                await save(SESSION, id=sid)
            if not await still_allowed(services, tenant, config):
                return result("skipped", "研究设置已变更，未发送资料。")
            await save(SEND, urls=urls)
            await client.request("POST", f"sessions/{sid}/events", json={"events": [{
                "type": "user.message", "content": [{"type": "text", "text": prompt}, *media_blocks(urls)],
            }]})
            await save(SENT)
            return later()

        current = await client.request("GET", f"sessions/{sid}")
        if _sid(current) != sid or not _owned(current, owner):
            return result("failed", "云端会话归属无法核实。")
        status = current.get("status")
        if status == "running":
            if PROGRESS not in done:
                try:
                    tools = await client.progress(sid, token)
                except (ValueError, TypeError, AttributeError, MAError, httpx.HTTPError):
                    tools = []
                await save(PROGRESS, tool_names=tools)
            return later()
        if status in ("terminated", "failed", "cancelled", "expired"):
            return result("failed", "云端会话已终止或失效。")
        if study:
            if status != "idle":
                return later()
            if "scan" not in study and not await latest_user(client, sid, token):
                if age(SEND) < 120:
                    return later()
                return result("failed", "当前消息未确认或已有其他轮次，未自动重发。")
            try:
                state = await read_stage(client, sid, token, study, save)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                return result("failed", "无法核对当前阶段的结构化输出或事件，未采用研究建议。")
            if state == "paging":
                return HandlerResult.defer("ma_research_paging", backoff_seconds=1)
            if state == "pending" and age(SEND) < 120:
                return later()
            if state != "idle":
                return result("failed", "本轮未确认、已被追加消息或没有完整交付物，未自动重发。")
            if not await still_allowed(services, tenant, config):
                return result("skipped", "研究授权已变化，未采用本轮结果。")
            if reviewing:
                study.setdefault("review_sessions", []).append(sid)
            else:
                study.update(main=sid, previous=token)
            scan = study["scan"]
            if scan["output"] is None and study.get("repair"):
                return result("failed", "本阶段补正后仍缺少有效结构化输出，已停止，未采用不完整建议。")
            if not transition(study, scan["output"], set(scan["verified"])):
                await save()
                return HandlerResult.defer("ma_research_next_stage", backoff_seconds=1)
            findings = study["findings"]
            reason = ("建议已在独立会话中复核，效果仍需回放验证。" if findings else
                      "综合评估后没有选用建议，请查看取舍理由。" if study.get("decision") else
                      "没有通过独立复核的建议。请查看各子问题的证据缺口。")
            final = result("completed" if findings else "empty", reason, findings=findings, tools=study["tool_names"])
            return {**final,
                    "ma_session_id": study["main"], "last_marker": study["previous"],
                    "diagnosis": study["diagnosis"], "questions": study["answers"], "turns": study["step"],
                    "decision": study.get("decision", "")}
        observed = inspect_turn(await client.turn_events(sid, token), status, token)
        state = observed["status"]
        if state == "pending":
            if age(SEND) > 120:
                return result("failed", "本轮消息未获确认，已停止自动重发。")
            return later()
        if state == "running":
            return later()
        if state != "idle":
            return result("failed", "云端轮次冲突或未正常结束，未采纳中间结果。")
        findings = parse_findings(
            observed, allowed_methods={m["methodology_id"] for m in payload.get("methods") or []} or {"lead"},
            sources=[*config.get("research_sources"), *(["references"] if done[SEND]["urls"] else [])],
            urls=done[SEND]["urls"],
            deep=config.get("research_depth") == "deep",
        )
        if not await still_allowed(services, tenant, config):
            return result("skipped", "研究授权已变化，未采用本轮结果。")
        reason = ("已核对本轮工具记录，建议仍需独立验证。" if findings else
                  "MA 已结束，但没有可核对的建议。请检查工具授权、引文、返回格式或追加研究要求。")
        return result("completed" if findings else "empty", reason, findings=findings, tools=observed["tool_names"])

    if not stop and CREATE in done and SESSION not in done and age(CREATE) > 120:
        return result("failed", "未能核实创建结果，请在方舟核对研究标签 te-research:" + owner)
    if not stop and config.get("research_depth") != "deep" and SEND in done and age(SEND) > 900:
        return result("failed", "已停止等待超时的研究任务。云端可能仍在运行，请到方舟核对。")
    try:
        if study and not stop and "brief" not in study:
            prepared = await prepare()
            if not prepared:
                return result("skipped", "没有可用的用户反馈或符合设置的公开参考链接。")
            prompt, urls = prepared
            channels = set(config.get("research_sources")) | ({"references"} if urls else set())
            study.update(brief=prompt, urls=urls, channels=sorted(channels))
        async with asyncio.timeout(32):
            api_key = await research_token(services, tenant, config)
            factory = services.extras.get("ma_research_client_factory") or ResearchClient
            async with factory(MA_BASE_URL, api_key) as client:
                return await visit(client)
    except StopRequested:
        return HandlerResult.defer("ma_research_stop", backoff_seconds=1)
    except SetupError as exc:
        return result("failed", str(exc))
    except MAError as exc:
        if exc.status == 429 or exc.status >= 500 or (exc.status == 404 and SEND in done and age(SEND) < 60):
            return later()
        if exc.status in (401, 403):
            return result("failed", "方舟拒绝访问，请核对研究凭证、Agent 和 Environment 权限。")
        if exc.status == 413:
            return result("failed", "云端事件超出读取上限，请缩小研究范围。")
        if exc.status == 400 and model:
            return result("failed", "方舟未接受请求，请核对研究模型或接入点 ID 和资源配置。未自动切换模型。")
        return result("failed", f"方舟请求未完成（HTTP {exc.status}），请核对会话与研究配置。")
    except (TimeoutError, httpx.HTTPError):
        return later()
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return result("failed", "无法核实研究配置或 MA 回执，请在方舟核对。")
