import { Pill } from "@/components/common";
import type { EvidenceClassification } from "../api/client";

const action = {
  add: "新增", refine: "细化", replace: "替换", merge: "归并",
  split: "拆分", remove: "移除", promote: "纳入正式流程", demote: "移至参考经验",
};
type Delta = { operation: keyof typeof action; paths: string[]; before: string; after: string; check: string; boundary: string };

function valid(value: unknown): value is Delta {
  if (!value || typeof value !== "object") return false;
  const data = value as Partial<Delta>;
  return typeof data.operation === "string" && Object.prototype.hasOwnProperty.call(action, data.operation) &&
    [data.before, data.after, data.check, data.boundary].every(v => typeof v === "string" && v) &&
    Array.isArray(data.paths) && data.paths.length > 0 && data.paths.every(p => typeof p === "string");
}

export default function KnowledgeChanges({ evidence }: { evidence: EvidenceClassification }) {
  const changes = (evidence.team_skill || []).map(item => item && typeof item === "object" && item.knowledge_delta)
    .filter(valid);
  return <div>
    <div className="mb-1.5 text-xs font-semibold text-muted-foreground">证据归属</div>
    <div className="flex flex-wrap gap-1.5">
      <Pill tone="green">团队 SOP {evidence.team_skill?.length || 0}</Pill>
      <Pill tone="blue">用户 Memory 候选 {evidence.user_memory?.length || 0}</Pill>
      <Pill tone="gray">当前任务 {evidence.task_requirement?.length || 0}</Pill>
      <Pill tone="gray">运行时问题 {evidence.agent_runtime?.length || 0}</Pill>
    </div>
    {!!evidence.user_memory?.length && <div className="mt-1.5 text-xs text-muted-foreground">
      Memory 项仅为候选，不会随团队 Skill 发布。
    </div>}
    {!!changes.length && <div className="mt-3 space-y-2 text-xs">
      <h4 className="font-medium">提案时的行为变化与验证计划</h4>
      {changes.map((change, index) => <div className="space-y-2 rounded-lg border border-border p-3" key={index}>
        <div className="flex flex-wrap gap-2">
          <Pill tone="gray">{action[change.operation]}</Pill>
          {change.paths.map(p => <code key={p} className="break-all">{p}</code>)}
        </div>
        <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 break-words">
          <dt className="text-muted-foreground">原做法</dt><dd>{change.before}</dd>
          <dt className="text-muted-foreground">拟修改</dt><dd>{change.after}</dd>
          <dt className="text-muted-foreground">如何验证</dt><dd>{change.check}</dd>
          <dt className="text-muted-foreground">适用边界</dt><dd>{change.boundary}</dd>
        </dl>
      </div>)}
    </div>}
  </div>;
}
