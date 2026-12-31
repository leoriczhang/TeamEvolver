"""Project verified findings into actual Candidate files with an exact, reviewable source map."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from session_ingestion.queries import SessionQueries
from team_skills.candidates.repository import CandidateRepository, CandidateStateError
from team_skills.candidates.research_edits import defaults, format_line, insert_edits, placement, similar_instructions
from team_skills.config import load_skills_config
from team_skills.evolution.history import candidate_baseline_bundle
from team_skills.evolution.kernel.helpers import parse_skill_content
from team_skills.evolution.rebase import current_baseline
from team_skills.evolution.repository import EvolutionRepository, digest, lock_key
from team_skills.evolution.research import NEXT
from team_skills.evolution.research_jobs import APPLIED, OPERATION, eligible
from team_skills.evolution.session_processing import linked_methodologies
from team_skills.library.bundle import (
    attach_bundle_payload,
    bundle_tree_sha256,
    diff_skill_bundles,
    encode_bundle_payload,
)
from team_skills.library.publication_policy import changed_paths
from team_skills.library.repository import SkillLibraryError, SkillLibraryRepository, SkillNotFound, validate_bundle
from team_skills.library.store import skill_scope
from teamevolver.managed_agents import MAError


def planned_edits(result, material, files, base, context, sessions, limits):
    """Only independently supported methods selected for this actual proposal qualify."""
    rows = context.get("external_research") or []
    if not rows:
        return material, files
    selected = linked_methodologies(result, context.get("corroborated_methodologies") or [], sessions)
    allowed = {m["methodology_id"]: [e["session_id"] for e in m["evidence"]] for m in selected}
    links = {}
    written = set(base.get("SKILL.md", b"").decode().splitlines())
    # IDs remain the one-based ordinals in the source report, even if a method was omitted.
    for index, row in enumerate(rows, 1):
        method = row.get("methodology_id")
        if method not in allowed or not row.get("review"):
            continue
        if not row.get("skill_rule") and not all(row.get(k) for k in ("topic", "procedure", "test", "limit")):
            continue
        try:
            edit = defaults([row])[0]
            text = edit["text"]
            if format_line(edit) in written:
                continue
            # Match manual previews: different evidence titles can support a single action.
            if rule := links.get(text):
                rule["ids"].append(index)
                rule["sources"].append(row)
                rule["session_ids"] = list(dict.fromkeys(rule["session_ids"] + allowed[method]))
                continue
            updated, (rule,) = insert_edits(files, [row], report_id=row.get("report_id", ""),
                                           session_ids=allowed[method])
            files = validate_bundle(material["name"], updated, limits)
        except SkillLibraryError:
            # Unusable model fields remain advisory. Never silently attribute them to the file.
            continue
        links[text] = {**rule, "ids": [index]}
    if links:
        material.update(parse_skill_content(material["name"], files["SKILL.md"].decode()))
        material = attach_bundle_payload(material, files, preserve_entrypoint=True)
        material["_research_links"] = list(links.values())
    return material, files


async def _source(conn, services, tenant, job, revision, *, applying=False):
    history = EvolutionRepository(services.tx)
    cfg = await load_skills_config(services.extras["config_repo"], conn)
    if revision != cfg.revision or not cfg.get("research_enabled"):
        raise CandidateStateError("研究配置已变化或已停用，请刷新后再操作")
    if applying:
        await lock_key(conn, tenant, "research-followup:" + job)
    cmd = await history.command(conn, job)
    if not cmd or cmd["payload"].get("operation") != OPERATION:
        raise SkillNotFound("研究报告不存在")
    raw, result = cmd["payload"], cmd["result"] or {}
    if (result.get("status") != "completed" or not result.get("findings") or not raw.get("target_skill")
            or raw.get("parent_cycle") or await history.branch(conn, job, NEXT)):
        raise CandidateStateError("仅可将指定了目标 Skill 的最新独立研究报告写入候选")
    name = raw["target_skill"]
    sources = await SessionQueries(services.tx).research_sources(conn, raw["session_ids"])
    if not raw.get("sources") or any(
        not eligible(sources.get(x["session_id"]), cfg, name)
        or sources[x["session_id"]]["content_hash"] != x["content_hash"] for x in raw["sources"]
    ):
        raise CandidateStateError("研究所用会话已改变或不再允许用于进化")
    connections = {r["meta"].get("ma_connection_id") or "" for r in sources.values()}
    if len(connections) != 1:
        raise CandidateStateError("不能跨 MA 连接应用研究")
    # Local review of an existing report does not reuse its research credentials or send data.
    return cfg, raw, result, connections.pop()


@asynccontextmanager
async def _scope(services, tenant, connection, pinned):
    if pinned:
        # The operator edits a stored draft, never the live MA version. Publication and
        # validation still require a successful cloud identity and baseline check.
        yield
    else:
        async with skill_scope(services, tenant, connection_id=connection):
            yield


async def propose_report(services, tenant, actor, *, job, revision, edits=None, preview=None):
    """Preview or commit a manual, unpublished revision. No LLM, publish, or evidence consumption."""
    tx = services.tx
    candidates, library, history = CandidateRepository(tx), SkillLibraryRepository(tx), EvolutionRepository(tx)
    async with tx.tenant_tx(tenant) as conn:
        cfg, raw, report, connection = await _source(conn, services, tenant, job, revision)
        name = raw["target_skill"]
        live = await candidates.live_for_skill(conn, name, for_update=False)
        receipt = await history.branch(conn, job, APPLIED)
        if receipt:
            if preview and preview != receipt["preview"]:
                raise CandidateStateError("报告已写入其他修订，请查看现有候选")
            return {"status": "staged", **receipt}
        pinned = bool(live and live["detail"].get("baseline_identity") and live["detail"].get("baseline_bundle"))
    try:
        async with _scope(services, tenant, connection, pinned):
            async with tx.tenant_tx(tenant) as conn:
                head = None if pinned else await library.get_skill(conn, name)
                if live:
                    if live["status"] != "open" or live["detail"].get("routing_merge"):
                        raise CandidateStateError("候选正在处理或涉及归并，请先完成审阅")
                    if not pinned and not current_baseline(live, head):
                        raise CandidateStateError("候选基线已过期，请先更新基线")
                    base = await candidate_baseline_bundle(conn, tx, live)
                    current = await candidates.read_bundle(conn, live["candidate_id"])
                    if bundle_tree_sha256(current) != live["tree_sha256"]:
                        raise CandidateStateError("候选内容已变化，请刷新")
                    identity = live["detail"].get("baseline_identity") or {}
                else:
                    if not head or head.get("deleted"):
                        raise SkillNotFound("没有同名 Skill 或待审候选，请先创建目标 Skill")
                    base = current = await library.read_version_bundle(conn, name, head["version"])
                    identity = ({k: head[k] for k in ("backend", "connection_id", "skill_id", "version")}
                                if head.get("backend") == "managed-agents" else {})
                if (identity.get("connection_id") or "") != connection:
                    raise CandidateStateError("研究来源与目标 Skill 的 MA 连接不一致")
                version = live["base_version"] if live else head["version"]
                if identity and (identity.get("version") != version or not identity.get("skill_id")):
                    raise CandidateStateError("候选缺少可核对的 MA 基线")
            findings = report["findings"]
            options = []
            changes = edits
            if edits is None:
                changes, options, unresolved = await asyncio.to_thread(placement, current, findings)
                overlaps = await asyncio.to_thread(similar_instructions, current, changes)
                if (unresolved or overlaps) and preview is None:
                    return {"status": "placement", "skill_name": name, "sections": options, "edits": changes,
                            "overlaps": overlaps,
                            "findings": len(findings), "changes": len(changes)}

            def prepare():
                files, links = insert_edits(current, findings, edits=changes, report_id=job,
                                            session_ids=raw["session_ids"])
                files = validate_bundle(name, files, cfg.bundle_limits)
                return files, links, diff_skill_bundles(base, files)

            files, links, diff = await asyncio.to_thread(prepare)
            token = digest([tenant, job, revision, name, identity, version, bundle_tree_sha256(base),
                            [live["candidate_id"], live["revision"], live["tree_sha256"]] if live else None,
                            changes, diff["after_tree_sha256"]])
            summary = {"skill_name": name, "base_version": version, "preview": token,
                       "candidate_id": live["candidate_id"] if live else "",
                       "candidate_revision": live["revision"] if live else 0, "changes": len(links),
                       "findings": len(findings), "pinned": pinned}
            if preview is None:
                return {**summary, "status": "preview", "edits": changes, "sections": options}
            if preview != token:
                raise CandidateStateError("候选、报告或修改内容已变化，请重新预览")
            async with tx.tenant_tx(tenant) as conn:
                await _source(conn, services, tenant, job, revision, applying=True)
                if saved := await history.branch(conn, job, APPLIED):
                    if saved["preview"] != preview:
                        raise CandidateStateError("报告已在其他窗口写入")
                    return {"status": "staged", **saved}
                if not pinned:
                    locked = await library.lock_evolution_head(conn, name)
                    if (not locked or locked.get("deleted") or locked["version"] != version
                            or locked.get("skill_id") != head.get("skill_id")):
                        raise CandidateStateError("Skill 基线已变化，请重新预览")
                await lock_key(conn, tenant, "candidate-skill:" + name)
                existing = await candidates.live_for_skill(conn, name)
                if ((existing and (existing["candidate_id"], existing["revision"], existing["status"])) !=
                        (live and (live["candidate_id"], live["revision"], "open"))):
                    raise CandidateStateError("候选已变化，请重新预览")
                old = (existing or {}).get("detail") or {}
                title = f"将 {len(findings)} 条研究建议整理为 {len(links)} 项 SKILL.md 修改。"
                detail = {
                    "rationale": title + (report.get("decision") or "") + (
                        "\n\n原候选说明　" + old["rationale"] if old.get("rationale") else ""),
                    "session_ids": list(dict.fromkeys([*old.get("session_ids", []), *raw["session_ids"]])),
                    "research_links": links, "user_modified": True,
                    "generation": {"actor": actor, "command_id": job, "origin": "research_review"},
                    "bundle_diff": diff, "change_group_manifest": {}, "static_validation": {},
                    "replay_preparation": {}, "edit_summary": {},
                    "file_changes": [{"path": p, "operation": "upsert" if p in files else "delete",
                                      "reason": title if p == "SKILL.md" else "保留既有候选改动"}
                                     for p in sorted(changed_paths(base, files))],
                    "evolution_context": {**old.get("evolution_context", {}),
                                          "research_goal": raw["config"].get("research_goal") or ""},
                }
                if identity and not existing:
                    detail.update(baseline_bundle=encode_bundle_payload(base), baseline_identity=identity)
                if existing:
                    # As with point selection, the input is already validated. Do not migrate unrelated
                    # legacy experience files, or overwrite user edits, while staging entrypoint text.
                    item = await candidates.select_changes(
                        conn, tenant_id=tenant, item=existing, bundle=files, actor=actor, detail=detail)
                else:
                    item = await candidates.create(
                        conn, tenant_id=tenant, skill_name=name, bundle=files, limits=cfg.bundle_limits,
                        proposed_action="update", base_version=version, actor=actor, detail=detail)
                if item["tree_sha256"] != diff["after_tree_sha256"]:
                    raise CandidateStateError("候选写入与预览文件不一致，未应用修改")
                saved = {**summary, "candidate_id": item["candidate_id"], "candidate_revision": item["revision"]}
                await history.save_branch(conn, tenant_id=tenant, command_id=job, key=APPLIED,
                                          session_ids=raw["session_ids"], result=saved)
                return {**saved, "status": "staged"}
    except MAError as exc:
        raise CandidateStateError("无法获取目标 Skill 的云端基线，请检查 MA 连接") from exc
