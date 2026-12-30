import { useEffect, useState } from "react";
import { ArrowLeft, ChevronDown, Ellipsis } from "lucide-react";
import { DropdownMenu } from "radix-ui";
import { operations, type Navigate, type OperationView, type ViewKey } from "@/consoleNavigation";
import type { UserProfile } from "@/features/admin/api/client";
import IdentityAuditView from "@/features/admin/IdentityAuditView";
import PlatformAssetsView from "@/features/platform-docs/PlatformAssetsView";
import SessionFilterView from "@/features/sessions/SessionFilterView";
import AuditView from "@/features/skills/AuditView";
import type { SharingConfig } from "./api/client";
import HealthView from "./HealthView";
import ObservabilityView from "./ObservabilityView";
import TaskLogsView from "./TaskLogsView";
import "./operations.css";

const descriptions: Record<OperationView, string> = {
  health: "查看任务进度和服务状态。",
  "evolution-audit": "查看每轮进化的产出，追踪未生成候选的原因。",
  "filter-audit": "查看会话的价值判定与过滤原因。通过筛选的会话仍需满足进化条件。",
  "task-logs": "按任务追踪执行过程，定位异常发生在哪一步。",
  platform: "只读查看平台保存的会话、候选和验证文件。这些文件不会直接提供给 Agent。",
  "identity-audit": "查看全平台的账号、成员和权限变动。",
  observability: "管理全平台的 Langfuse 链路上报。这里的更改影响所有租户。",
};

export default function OperationsWorkspace({ view, canView, navigate, user, tenantId, taskLogId, onSharingConfigChange }: {
  view: OperationView;
  canView: (view: ViewKey) => boolean;
  navigate: Navigate;
  user?: UserProfile | null;
  tenantId: string;
  taskLogId?: string;
  onSharingConfigChange: (config: SharingConfig) => void;
}) {
  const visible = operations.items.filter(item => canView(item.key));
  const tools = visible.filter(item => ["platform", "identity-audit", "observability"].includes(item.key));
  const primary = visible.filter(item => !tools.includes(item));
  const selectedTool = tools.find(item => item.key === view);
  const global = selectedTool && "platformOnly" in selectedTool;
  const [origin, setOrigin] = useState<{ view: OperationView; button?: HTMLElement }>();
  const openLogs = (id: string) => {
    const element = document.activeElement;
    setOrigin({ view, button: element instanceof HTMLElement ? element : undefined });
    navigate("task-logs", { taskLogId: id });
  };
  const returning = view === "task-logs" && origin;
  useEffect(() => {
    if (origin && view !== "task-logs") {
      if (origin.view === view) window.requestAnimationFrame?.(() => {
        origin.button?.focus({ preventScroll: true });
        origin.button?.scrollIntoView?.({ block: "nearest" });
      });
      setOrigin(undefined);
    }
  }, [view, origin]);
  return <div className="ops-workspace">
    <header className="ops-header">
      <h1>运行与审计</h1>
      {canView(view) && <span>{global ? "全平台" : tenantId}</span>}
    </header>
    <nav aria-label="运行与审计页面" className="ops-tabs">
      {primary.map(({ key, label, icon: Icon }) =>
        <button type="button" key={key} aria-current={key === view ? "page" : undefined}
          onClick={() => { if (key !== view) navigate(key); }}><Icon aria-hidden="true" size={15} />{label}</button>)}
      {!!tools.length && <DropdownMenu.Root>
        <DropdownMenu.Trigger className="ops-tools" aria-current={selectedTool ? "page" : undefined}>
          <Ellipsis aria-hidden="true" size={16} /><span>{selectedTool?.label || "更多工具"}</span><ChevronDown size={13} />
        </DropdownMenu.Trigger>
        <DropdownMenu.Portal>
          <DropdownMenu.Content align="end" sideOffset={5} className="ops-tool-menu">
            {tools.map(({ key, label, icon: Icon }) =>
              <DropdownMenu.Item key={key} onSelect={() => navigate(key)} aria-current={key === view ? "page" : undefined}>
                <Icon size={15} aria-hidden="true" />{label}
              </DropdownMenu.Item>)}
          </DropdownMenu.Content>
        </DropdownMenu.Portal>
      </DropdownMenu.Root>}
    </nav>
    {!canView(view) ? <p className="ops-hint" role="alert">当前账号没有此页面的访问权限，请选择其他页面。</p> : <>
      {view !== "health" && <div className="ops-hint">
        {returning && <button className="ops-link" onClick={() => window.history.back()}><ArrowLeft size={13} />
          返回{visible.find(item => item.key === returning.view)?.label}</button>}
        <span>{descriptions[view]}</span>
      </div>}
      {(view === "health" || returning && returning.view === "health") && <div hidden={view !== "health"}>
        <HealthView active={view === "health"} activeTenantId={tenantId} user={user} navigate={navigate}
          onOpenTaskLogs={openLogs} onSharingConfigChange={onSharingConfigChange} />
      </div>}
      {(view === "evolution-audit" || returning && returning.view === "evolution-audit") && <div hidden={view !== "evolution-audit"}>
        <AuditView active={view === "evolution-audit"} onOpenTaskLogs={canView("task-logs") ? openLogs : undefined} />
      </div>}
      {view === "filter-audit" && <SessionFilterView active />}
      {view === "task-logs" && <TaskLogsView key={taskLogId} initialTaskId={taskLogId} />}
      {view === "platform" && <PlatformAssetsView active />}
      {view === "identity-audit" && <IdentityAuditView active />}
      {view === "observability" && <ObservabilityView active user={user} />}
    </>}
  </div>;
}
