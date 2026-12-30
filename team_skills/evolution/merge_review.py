"""Evidence and preservation checks for automatically retiring whole Skill entries."""

from collections import Counter

from team_skills.candidates.repository import CandidateStateError
from team_skills.evolution.session_processing import evidence_counts


def automatic(plan):
    if "automatic" in plan:
        return plan["automatic"]
    return plan.get("requested_by") == "scheduler" or str(plan.get("command_id", "")).startswith("routing:auto:")


def blocked_reason(plan):
    """Also applies to persisted proposals created before these checks were introduced."""
    if not automatic(plan):
        return ""
    sources = {s["name"] for s in plan["sources"]}
    target = plan["target"]
    reasons = []
    retained = sources.intersection(plan.get("remaining") or {})
    if retained:
        reasons.append(f"{'、'.join(sorted(retained))} 仍需独立保留，却被列为发布后撤下的来源")
    # A newly matched request cannot compensate for losing an existing workflow.
    losses = Counter()
    for row in plan.get("route_checks") or ():
        prior = row.get("before")
        if not prior:
            continue
        expected = target if prior in sources else prior
        if row.get("after") != expected:
            losses[prior] += 1
    if losses:
        reasons.append("历史问题未被原入口或归并目标承接（" +
                       "、".join(f"{name} {count} 条" for name, count in sorted(losses.items())) + "）")
    return "；".join(reasons)


def require_safe_plan(plan):
    if reason := blocked_reason(plan):
        raise CandidateStateError(f"自动归并已暂停：{reason}。请驳回该提案，保留原入口。")


def supporting_tasks(selection, contexts, config):
    """Only source-owned, cited user turns count. Keep counterexamples out of the positive sample."""
    inputs = set(selection["sources"])
    if selection["target"] in contexts:
        inputs.add(selection["target"])
    witnesses = selection.get("evidence")
    if not isinstance(witnesses, dict) or set(witnesses) != inputs:
        return {}, "归并缺少逐个入口的原始任务依据"
    sessions = {}
    for name in sorted(inputs):
        ctx, ids = contexts[name], witnesses[name]
        if not isinstance(ids, list) or not ids:
            return {}, f"{name} 缺少支持整体归并的原始问题"
        for ref in ids:
            if not isinstance(ref, str) or ref not in ctx["queries"]:
                return {}, f"{name} 引用的问题不属于这个入口"
            sid = ref.rsplit(":", 1)[0]
            sessions[sid] = ctx["witnesses"][sid]
    counts = evidence_counts(list(sessions.values()), config)
    if counts["sessions"] < counts["min_sessions"] or counts["users"] < counts["min_users"]:
        return {}, (f"支持归并的独立任务 {counts['sessions']}/{counts['min_sessions']}，"
                    f"用户 {counts['users']}/{counts['min_users']}，未达到团队证据要求")
    return {"evidence_tasks": counts["sessions"], "evidence_users": counts["users"],
            "evidence": witnesses, "session_ids": sorted(sessions)}, ""


def review_gain(verdict, sources, old_entries, content):
    """Require a transferable operation and check in the proposed instructions, not just the rationale."""
    if verdict.get("approved") is not True:
        reason = str(verdict.get("reason") or "").strip()[:600]
        return {}, reason or "未证明归并比原入口单独改进更有效"
    covered = verdict.get("covered")
    if not isinstance(covered, dict) or set(covered) != set(sources):
        return {}, "未逐项核实撤下来源后的能力覆盖"
    gain = {key: verdict.get(key) for key in ("gap", "method", "verification")}
    if any(not isinstance(t, str) or not t.strip() or len(t) > 600 for t in (*gain.values(), *covered.values())):
        return {}, "缺少明确的旧流程缺口、增量方法或验证步骤"
    method, check = gain["method"].strip(), gain["verification"].strip()
    if method == check or not all(t.strip() in content for t in (method, check, *covered.values())):
        return {}, "无法在归并正文中定位新增方法、验证步骤或承接的职责"
    if any(" ".join(method.split()) in " ".join(entry.split()) for entry in old_entries):
        return {}, "提出的方法已在原入口中，未证明有新的执行步骤"
    return {"gain": gain, "covered": covered}, ""
