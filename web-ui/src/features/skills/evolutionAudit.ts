import type { EvolveHistoryCycle, EvolveHistoryResult } from "./api/client";
import type { PillTone } from "@/components/common";

export type AuditEntry = NonNullable<EvolveHistoryResult["evolutions"]>[number] & {
  validation_acceptance?: { status?: string; reason?: string };
};

interface HistoryResult extends EvolveHistoryResult {
  reason?: string;
  candidate_id?: string;
  target?: string;
  sources?: string[];
  retry_job_id?: string;
  peers?: { name: string; status: string; reason?: string; candidate_id?: string; revision?: number }[];
}

export interface AuditCycle extends EvolveHistoryCycle {
  kind: "evolution" | "merge" | "dependencies";
  taskType: string;
  hasResult: boolean;
  taskStatus: string;
  taskError?: string;
  entries: AuditEntry[];
  reason?: string;
  target?: string;
  sources?: string[];
  retry_job_id?: string;
}

export interface AuditJob {
  status: string;
  error_code?: string;
}

const taskTypes = [
  ["routing:peers:", "dependencies", "归并联动检查"],
  ["routing:auto:", "merge", "自动归并"],
  ["routing:", "merge", "手动归并"],
  ["evolve:auto:", "evolution", "自动进化"],
  ["evolve:retry:", "evolution", "进化重试"],
  ["evolve:recall:", "evolution", "历史会话进化"],
  ["evolve:", "evolution", "手动进化"],
] as const;

const pending = ["queued", "running", "retry_wait", "waiting_external", "reconciling"];

/** /history also contains model checks and setup jobs. Only include evolution and routing commands. */
export function auditCycle(row: EvolveHistoryCycle): AuditCycle | null {
  const nested = Object.prototype.hasOwnProperty.call(row, "result");
  const type = taskTypes.find(([prefix]) => row.command_id?.startsWith(prefix));
  if (nested && !type) return null;
  const [, kind, taskType] = type ?? ["", "evolution", "技能进化"];
  const result: HistoryResult = (nested ? row.result : row) ?? {};
  const hasResult = Object.keys(result).length > 0 && !pending.includes(result.status ?? "");
  let entries: AuditEntry[] = result.evolutions || [];
  if (kind === "dependencies") {
    entries = (result.peers ?? []).map(peer => ({
      skill_name: peer.name, action: peer.status, reason: peer.reason,
      candidate_id: peer.candidate_id, candidate_revision: peer.revision,
    }));
  } else if (kind === "merge" && result.candidate_id) {
    entries = [{ skill_name: result.target, action: "candidate_created", candidate_id: result.candidate_id }];
  }
  return {
    ...row, ...result, kind, taskType, hasResult, entries,
    timestamp: row.created_at || row.timestamp,
    session_ids: result.session_ids ?? [...new Set(entries.flatMap(e => e.session_ids || []))],
    skill_groups: result.skill_groups ?? entries.length,
    candidates_queued: result.candidates_queued ?? entries.filter(e =>
      e.action === "candidate_created" || e.action === "staged").length,
    uploaded_skills: result.uploaded_skills ?? entries.filter(e => e.uploaded).length,
    taskStatus: hasResult ? "succeeded" : result.status ?? "unknown",
  };
}

export function needsAuditRefresh(cycle: AuditCycle): boolean {
  return !cycle.hasResult && !!cycle.command_id && !["failed", "cancelled"].includes(cycle.taskStatus);
}

export type AuditState = { label: string; tone: PillTone; filter: string };
const taskStates: Record<string, AuditState> = {
  queued: { label: "排队中", tone: "gray", filter: "pending" },
  running: { label: "运行中", tone: "blue", filter: "pending" },
  retry_wait: { label: "等待重试", tone: "amber", filter: "pending" },
  waiting_external: { label: "等待外部任务", tone: "amber", filter: "pending" },
  reconciling: { label: "核对中", tone: "amber", filter: "pending" },
  failed: { label: "失败", tone: "red", filter: "attention" },
  cancelled: { label: "已取消", tone: "gray", filter: "stopped" },
  succeeded: { label: "结果待同步", tone: "amber", filter: "pending" },
};

export function auditState(c: AuditCycle): AuditState {
  if (!c.hasResult) return taskStates[c.taskStatus] ?? { label: "状态待确认", tone: "gray", filter: "pending" };
  if (c.status === "failed" || c.had_processing_error) return taskStates.failed;
  if (c.status === "cancelled") return taskStates.cancelled;
  if (c.status === "partial") return { label: "部分完成", tone: "amber", filter: "attention" };
  if (c.status === "blocked") return { label: "受阻", tone: "red", filter: "attention" };
  if (c.status === "stale") return { label: "已过期", tone: "gray", filter: "stopped" };
  if (c.status === "no_merge") return { label: "未归并", tone: "gray", filter: "skipped" };
  if (c.entries.length && c.entries.every(e => e.action === "skip")) {
    return { label: "已跳过", tone: "gray", filter: "skipped" };
  }
  return { label: "已完成", tone: "green", filter: "completed" };
}

const reasons: Record<string, string> = {
  "insufficient distinct Sessions for team evidence": "独立会话数不足",
  "insufficient distinct users for team evidence": "不同用户数不足",
  "Skill Candidate validation is running; retain Evidence for the next evolution": "候选正在验证，证据留到下一轮进化",
  "No corroborated method linking the new Session to consumed history": "新会话与历史记录未能印证同一方法",
  "No corroborated source repair with limited user identity": "用户身份信息不足，现有修复方案缺少交叉印证",
  "Confirmed MA evidence does not match the current Skill identity": "MA 证据与当前技能不匹配",
  "Previous Skill Evidence archived after manual update": "人工修改后已归档原技能证据",
  "Source connection is unavailable or disabled": "来源连接不可用或已停用",
  "Historical execution snapshot is incomplete": "历史执行快照不完整",
  "Historical execution fingerprint is incomplete": "历史执行环境指纹不完整",
  "planner returned no proposal": "未提出可执行的改进方案",
  "Formal proposal did not change the Skill": "新方案未改变技能内容",
  "Research requires corroborated Session citations": "研究结论缺少相互印证的会话引用",
  "Missing new and historical method citations": "缺少新会话与历史方法的引用",
  "No independently sourced experience cited": "没有引用独立来源的经验",
  "No cited, corroborated methodology in proposal": "方案缺少可交叉验证的方法依据",
  "Reference notes are produced by experience distillation": "参考记录由经验提炼生成",
  "Cloud Skill retired on the selected MA connection": "当前 MA 连接中的技能已下线",
  "Cloud Skill is not mounted on the current MA Agent": "当前 MA 智能体未挂载该技能",
  "Previous branch archived after manual update": "人工修改后已归档原分支",
  "Previous Candidate archived after manual update": "人工修改后已归档原候选",
  "Cloud Skill was unmounted before Candidate persistence": "保存候选前技能已解除挂载",
  "Skill changed while planning; previous proposal archived": "技能在规划期间发生变化，原方案已归档",
  "Candidate preparation timed out": "准备候选超时",
};

export function auditReason(reason: string): string {
  if (typeof reason !== "string") return "";
  return reason.split("; ").map(part => typeof reasons[part] === "string" ? reasons[part] : part).join("；");
}

const actions: Record<string, string> = {
  skip: "跳过", candidate_created: "已生成候选", create: "新建", update: "更新", merge: "合并",
  evidence_extraction_failed: "证据提取失败", planning_deferred: "暂缓生成",
  staged: "已生成联动候选", compatible_draft: "已有兼容候选", unchanged: "无需调整", blocked: "受阻",
};
export function auditAction(action?: string): string {
  return action ? actions[action] ?? action : "未记录动作";
}

export function entryName(entry: AuditEntry): string {
  return entry.skill_name === "__no_skill__" ? "未关联技能" : entry.skill_name || "未记录技能名称";
}

export function entryReason(entry: AuditEntry): string {
  return auditReason(entry.reason || entry.rationale || "");
}

export function auditOutcome(c: AuditCycle): string {
  if (!c.hasResult) {
    if (c.taskError) return "任务错误 · " + c.taskError;
    if (c.taskStatus === "failed") return "任务执行失败，未返回结果";
    if (c.taskStatus === "cancelled") return "任务已取消，未返回结果";
    return "结果尚未生成";
  }
  const generated = Number(c.candidates_queued || 0);
  const uploaded = Number(c.uploaded_skills || 0);
  if (c.kind === "dependencies" && c.entries.length) {
    const blocked = c.entries.filter(e => e.action === "blocked").length;
    return [`检查 ${c.entries.length} 个技能`, generated && `生成 ${generated} 个联动候选`,
      blocked && `${blocked} 个受阻`].filter(Boolean).join(" · ");
  }
  if (generated || uploaded) return [generated && `生成 ${generated} 个${c.kind === "merge" ? "归并" : ""}候选`,
    uploaded && `上传 ${uploaded} 个技能`].filter(Boolean).join(" · ");
  if (c.target) return c.target;
  if (c.status === "no_merge") return "保留原有技能入口";
  if (c.status === "stale") return "归并目录已变化";
  if (c.status === "blocked") return "任务无法继续";
  if (c.status === "partial") return "部分分组未完成";
  if (c.status === "failed" || c.had_processing_error) return "任务执行失败";
  if (c.status === "cancelled") return "任务已取消";
  if (c.kind === "dependencies") return "没有待联动的技能";
  if (c.kind === "merge") return c.status === "candidate" ? "已生成归并候选" : "未记录归并产出";
  return c.entries.length && c.entries.every(e => e.action === "skip")
    ? `${c.entries.length} 个分组全部跳过` : "未生成候选";
}

export function auditExplanation(c: AuditCycle): string {
  if (!c.hasResult) return "";
  if (c.reason) return auditReason(c.reason);
  const first = c.entries.find(e => ["blocked", "planning_deferred", "evidence_extraction_failed"].includes(e.action || ""))
    ?? c.entries.find(e => e.action === "candidate_created" || e.action === "staged") ?? c.entries[0];
  if (!first) return "";
  return [first.skill_name && entryName(first), entryReason(first)].filter(Boolean).join(" · ")
    .replace(/<(skill|session|candidate|dataset|case)>([^<>]+)<\/\1>/g, "$2");
}
