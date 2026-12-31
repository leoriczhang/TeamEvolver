"""Bounded, file-scoped leads for planning and review. A lead is not a validation verdict."""
from __future__ import annotations

import hashlib
from collections import defaultdict

from teamevolver.client.file_access import file_kind
from teamevolver.skill_files import session_events

ACTIONS = ("add", "refine", "replace", "merge", "split", "remove", "promote", "demote")
FIELDS = ("before", "after", "check", "boundary")


def file_activity(sessions, skill, editable, *, limit=16):
    """Never add two witnesses for two accesses, reruns or split ranges of a task."""
    from .session_processing import task_groups

    tasks = task_groups(sessions)
    proof = defaultdict(lambda: defaultdict(set))
    current = {}
    for session in sessions:
        task = tasks.get(session.get("session_id"))
        if not task:
            continue
        for row in session_events(session, skill=skill):
            path = row["path"]
            if path not in editable or path == "SKILL.md":
                continue
            if path not in current:
                current[path] = hashlib.sha256(editable[path].encode()).hexdigest()
            if current[path] != row.get("file_sha256"):
                continue
            proof[path][row["action"]].add(task)
    entries = []
    for path, by_action in proof.items():
        actual = by_action["read"] | by_action["execute"]
        entries.append({"path": path, "read": len(by_action["read"]), "execute": len(by_action["execute"]),
                        "search_only": len(by_action["search"] - actual)})
    return sorted(entries, key=lambda r: (-r["execute"], -r["read"], -r["search_only"], r["path"]))[:limit]


def delta_errors(decision, ctx):
    """Old templates can supply a causal_link only. Check structured claims against the proposed edit."""
    changes = (decision.get("skill") or {}).get("file_changes") or []
    if not isinstance(changes, list):
        return ["file_changes 应为文件改动列表"]
    patch = {r["path"]: r.get("operation") for r in changes if isinstance(r, dict) and isinstance(r.get("path"), str)}
    original = ctx.editable_files
    if not decision.get("target_candidate_id") and (unread := (patch.keys() & original.keys()) - ctx.read_bundle_paths):
        return ["先用 read_bundle_file 核对将要修改的已有文件：" + "、".join(sorted(unread)[:8])]
    issues = []
    for item in (decision.get("evidence_classification") or {}).get("team_skill", []):
        if not isinstance(item, dict) or "knowledge_delta" not in item:
            continue
        data = item["knowledge_delta"]
        if (not isinstance(data, dict) or data.get("operation") not in ACTIONS
                or set(data) - {*FIELDS, "operation", "paths"}
                or not all(isinstance(data.get(k), str) and 0 < len(data[k].strip()) <= 240 for k in FIELDS)):
            return ["knowledge_delta 需要操作类型、涉及文件、原行为、新行为、验证办法和不适用情形。每个说明限 240 字。"]
        paths = data.get("paths")
        if (not isinstance(paths, list) or not paths or len(paths) > 16
                or any(not file_kind(p) or p != "SKILL.md" and p not in patch for p in paths)
                or len(set(paths)) != len(paths)):
            return ["knowledge_delta.paths 必须是本次改动的 Bundle 路径，不能引用无关文件。"]
        if data["before"].strip() == data["after"].strip():
            return ["新旧行为相同。请具体说明改动会改变哪一步操作，否则跳过。"]
        if not item.get("supporting_session_ids"):
            return ["请为本项知识改动引用独立的来源会话。"]
        op = data["operation"]
        if op == "remove" and not any(patch.get(p) == "delete" for p in paths) and paths != ["SKILL.md"]:
            issues.append("移除整个文件需要对应的 delete 改动。只调整正文时请使用 refine。")
        if op in ("merge", "split") and len(paths) < 2:
            issues.append("文件拆分或归并应指出多个受影响路径。单文件内部修改用 refine。")
    return issues
