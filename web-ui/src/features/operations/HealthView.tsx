import { api } from "@/api/client";
import { runSkillCommand } from "@/features/skills/api/skillJobs";
import { Dot, Panel } from "@/components/common";
import type { Navigate } from "@/consoleNavigation";
import TaskActivity from "./TaskActivity";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { type UserProfile,type UsersListResp } from "@/features/admin/api/client";
import { type SharingConfig,type StorageStatus,type VikingDeployment,type VikingDirsReport } from "@/features/operations/api/client";
import { type ReplayAdapterInfo } from "@/features/replay/api/client";
import { type EvolveModelSettings,type SkillListResp,type StatusResp } from "@/features/skills/api/client";
import { toastErr,toastOk } from "@/lib/toast";
import { cn } from "@/lib/utils";
import { ArrowUpRight, CheckCircle2, ChevronDown, CircleAlert, CircleHelp, RefreshCw } from "lucide-react";
import { useCallback,useEffect,useRef,useState,type ReactNode } from "react";

type LoggingStatus = {
  path: string | null;
  file_state: string;
  last_write_error?: string | null;
  dropped_count: number;
  file_missed_count?: number;
};

type Check = {
  name: string;
  ok: boolean | null;
  detail: string;
  action?: string;
  configure?: () => void;
};

type SharingUpdate = {
  deployment: VikingDeployment;
  endpoint_override: string;
  account: string;
  team_user?: string;
  root_prefix?: string;
  api_key?: string;
};

export default function HealthView({
  active,
  user,
  onSharingConfigChange,
  activeTenantId,
  navigate,
  onOpenTaskLogs,
}: {
  active: boolean;
  user?: UserProfile | null;
  onSharingConfigChange?: (config: SharingConfig) => void;
  activeTenantId?: string;
  navigate?: Navigate;
  onOpenTaskLogs?: (id: string) => void;
}) {
  const [status, setStatus] = useState<StatusResp | null>(null);
  const [storage, setStorage] = useState<StorageStatus | null>(null);
  const [model, setModel] = useState<EvolveModelSettings | null>(null);
  const [users, setUsers] = useState<UserProfile[]>([]);
  const [skills, setSkills] = useState<SkillListResp | null>(null);
  const [health, setHealth] = useState<{ status?: string; ok?: boolean } | null>(null);
  const [archivedSessionCount, setArchivedSessionCount] = useState<number | null>(null);
  const [candidateCount, setCandidateCount] = useState<number | null>(null);
  const [sharing, setSharing] = useState<SharingConfig | null>(null);
  const [replay, setReplay] = useState<ReplayAdapterInfo | null>(null);
  const [logs, setLogs] = useState<LoggingStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [checked, setChecked] = useState<Date>();
  const [missing, setMissing] = useState<string[]>([]);
  const [taskRefresh, setTaskRefresh] = useState(0);
  const sequence = useRef(0);

  const refresh = useCallback(async () => {
    const id = ++sequence.current;
    setLoading(true);
    try {
      const [h, st, sto, mdl, us, sk, sess, cands, shr, replayInfo, logInfo] = await Promise.allSettled([
        api<{ status?: string; ok?: boolean }>("/healthz"),
        api<StatusResp>("/status"),
        api<StorageStatus>("/api/storage/status"),
        api<EvolveModelSettings>("/api/model-settings"),
        api<UsersListResp>("/api/users"),
        api<SkillListResp>("/api/skills"),
        api<{ sessions: any[]; total?: number }>("/api/sessions/page?grouped=true&limit=1&offset=0"),
        api<{ candidates: any[]; total?: number }>(
          "/api/skill-candidates?compact=true&limit=1&offset=0"
        ),
        api<SharingConfig>("/api/sharing-config"),
        api<ReplayAdapterInfo>("/api/replay-adapter"),
        user?.platform_role === "platform_admin" ? api<LoggingStatus>("/api/logging/status") : Promise.resolve(null),
      ]);
      if (id !== sequence.current) return;
      const results = { "控制台服务": h, "服务就绪": st, "对象存储": sto, "进化模型": mdl, "租户成员": us,
        "团队技能库": sk, "会话": sess, "候选": cands, "OpenViking": shr, "回放配置": replayInfo, "服务日志": logInfo };
      setMissing(Object.entries(results).filter(([, result]) => result.status === "rejected").map(([label]) => label));
      if (h.status === "fulfilled") setHealth(h.value);
      if (st.status === "fulfilled") setStatus(st.value);
      if (sto.status === "fulfilled") setStorage(sto.value);
      if (mdl.status === "fulfilled") setModel(mdl.value);
      if (us.status === "fulfilled") setUsers(us.value.users || []);
      if (sk.status === "fulfilled") setSkills(sk.value);
      if (shr.status === "fulfilled") {
        setSharing(shr.value);
        onSharingConfigChange?.(shr.value);
      }
      if (replayInfo.status === "fulfilled") setReplay(replayInfo.value);
      if (logInfo.status === "fulfilled") setLogs(logInfo.value);
      if (sess.status === "fulfilled") setArchivedSessionCount(sess.value.total ?? null);
      if (cands.status === "fulfilled") setCandidateCount(cands.value.total ?? null);
      setChecked(new Date());
    } catch (e: any) {
      toastErr("健康检查失败", e.message);
    } finally {
      if (id === sequence.current) setLoading(false);
    }
  }, [user?.platform_role, onSharingConfigChange]);

  useEffect(() => {
    if (active) void refresh();
    return () => { sequence.current++; };
  }, [active, activeTenantId, refresh]);

  const skillBackend = skills?.skill_backend === "postgres" ? "PostgreSQL"
    : skills?.skill_backend === "managed-agents" ? "方舟 MA"
    : skills?.skill_backend === "viking" ? "OpenViking" : skills?.skill_backend === "local" ? "本地对象存储" : "未知";
  const skillDelivery = skills?.delivery_mode === "cloud" ? "云端管理" : "Agent 拉取";
  const alive = health?.status === "ok" || health?.ok === true;
  const pg = storage?.effective_backend === "postgres" || storage?.backend === "postgres";
  const storageLabel = !storage ? "未读取" : pg ? "PostgreSQL" : storage.fallback_active ? "已回退到本地存储"
    : storage.effective_backend === "local" ? "内置本地存储" : "OpenViking";
  const checks: Check[] = [
    {
      name: "控制台服务",
      ok: health && status?.ready !== undefined ? alive && status.ready : null,
      detail: !health ? "无法确认服务状态" : !alive ? "服务未响应" : status?.ready === false
        ? "服务暂未就绪" : status?.ready ? "可接收请求" : "服务有响应，就绪状态未知",
      action: "刷新后仍未就绪，请检查 API 服务。",
    },
    {
      name: "对象存储",
      ok: storage ? !!storage.reachable && !storage.fallback_active && (!storage.pg || !!storage.pg.reachable) : null,
      detail: storage ? storageLabel + (storage.fallback_active ? "" : storage.reachable ? " · 可达" : " · 不可达")
        : "无法读取存储状态",
      action: pg ? "检查数据库连接和存储池状态。" : storage?.fallback_active
        ? "检查 OpenViking 连接。停机期间的本地数据不会自动回传。" : "请检查存储配置与网络。",
    },
    {
      name: "进化模型",
      ok: model ? !!model.model && !!model.base_url && !!model.api_key_present : null,
      detail: model ? model.model || "尚未选择模型" : "无法读取模型配置",
      action: "请核对模型、服务地址及密钥。",
      configure: () => navigate?.("evolution-settings", { settingsTab: "models" }),
    },
    {
      name: "租户成员", ok: checked ? users.length > 0 : null, detail: `${users.length} 个可见用户`,
      action: "请检查当前租户的成员关系。", configure: () => navigate?.("tenant-settings"),
    },
    {
      name: "团队技能库", ok: skills?.skills ? true : null,
      detail: skills ? skillBackend + " · " + skillDelivery : "无法读取技能列表",
      action: "请检查技能库连接。", configure: () => navigate?.("skills"),
    },
  ];
  if (user?.platform_role === "platform_admin") {
    checks.push({
      name: "服务日志", ok: logs?.file_state ? ["active", "disabled"].includes(logs.file_state) : null,
      detail: logs?.file_state === "active" ? "正在写入文件" : logs?.file_state === "disabled" ? "仅写入平台日志"
        : logs?.file_state === "degraded" ? "文件写入已降级" : "无法确认日志状态",
      action: "请检查日志目录和写入权限。",
    });
  }
  for (const check of checks) {
    if (missing.includes(check.name) || (check.name === "控制台服务" && missing.includes("服务就绪"))) {
      check.ok = null;
    }
  }
  const issues = checks.filter(check => check.ok === false);
  const unknown = checks.filter(check => check.ok === null);
  const heading = !checked ? "正在检查服务" : issues.length ? `${issues.length} 项检查需处理`
    : unknown.length ? `${unknown.length} 项状态待确认` : "服务检查通过";
  const Signal = !checked ? CircleHelp : issues.length ? CircleAlert : unknown.length ? CircleHelp : CheckCircle2;

  const isAdmin = user?.role === "admin";

  const saveDeployment = useCallback(
    async (settings: SharingUpdate) => {
      await api<SharingConfig>("/api/sharing-config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(settings),
      });
      toastOk(
        "已保存 OpenViking 设置",
        settings.deployment === "local" ? "本地自建" : "云端"
      );
      await refresh();
    },
    [refresh]
  );

  return <div className="ops-overview">
    <div className="ops-summary">
      <div className="ops-check-result" data-status={!checked ? "loading" : issues.length ? "error" : unknown.length ? "unknown" : "ok"}>
        <Signal aria-hidden size={19} />
        <strong role="status">{heading}</strong>
        {checked && <span>{checks.length - issues.length - unknown.length} / {checks.length} 项</span>}
      </div>
      <div className="ops-refresh">
        {checked && <span>检查于 {checked.toLocaleTimeString("zh-CN", { hour12: false })}</span>}
        <Button variant="outline" size="sm" disabled={loading} onClick={() => { setTaskRefresh(n => n + 1); void refresh(); }}>
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} />刷新
        </Button>
      </div>
    </div>
    {!!missing.length && <p className="ops-warning" role="alert">
      {missing.join("、")}未能更新，已有数据保留上次结果。
    </p>}
    <div className="ops-columns" data-problem={issues.length > 0}>
      {navigate && <TaskActivity activeView={active} refresh={taskRefresh} navigate={navigate} onOpenTaskLogs={onOpenTaskLogs} />}
      <div className="ops-side">
        <section className="ops-panel" aria-label="服务检查">
          <header><h2>服务检查</h2></header>
          {!checked ? <p className="ops-empty">正在读取状态…</p> :
          <table className="ops-checks"><tbody>
            {[...issues, ...unknown, ...checks.filter(check => check.ok)].map(check => (
              <tr key={check.name}>
                <td><strong>{check.name}</strong><small>{check.ok === null && check.name === "对象存储" && storage ? "上次记录 · " : ""}{check.detail}</small>
                  {check.ok === false && <small className="ops-advice">{check.action}
                    {navigate && check.configure && <button onClick={check.configure} className="ops-link">去配置 <ArrowUpRight size={12} /></button>}
                  </small>}
                </td>
                <td><span className="ops-state" data-tone={check.ok === null ? "gray" : check.ok ? "green" : "red"}>
                  {check.ok === null ? "待确认" : !check.ok ? "需处理" : check.name === "进化模型" ? "已配置" : "正常"}
                </span></td>
              </tr>
            ))}
          </tbody></table>}
        </section>
        <section className="ops-panel ops-resources" aria-label="租户数据">
          <header><h2>租户数据</h2></header>
          {([["已归档会话", archivedSessionCount, "dashboard"], ["待审候选", candidateCount, "candidates"],
            ["团队技能", skills?.skills?.length, "skills"]] as const).map(([label, count, key]) =>
            <button key={key} onClick={() => navigate?.(key)}>{label}<strong>{count?.toLocaleString() ?? "—"}</strong>
              <ArrowUpRight size={13} aria-hidden /></button>)}
        </section>
      </div>
    </div>
    <details className="ops-disclosure">
      <summary><ChevronDown size={15} />系统配置与连接详情</summary>
      <div className="grid gap-3 p-4 sm:grid-cols-2 lg:grid-cols-3">
        <Info label="存储后端" value={storageLabel} />
        <Info label="存储命名空间" value={storage?.namespace || "未返回"} />
        {storage?.pg && <Info label="PostgreSQL 存储池" value={`${storage.pg.reachable ? "可达" : "不可达"} · 延迟 ${storage.pg.ping_ms ?? "—"} ms · ${storage.pg.pool_idle ?? "—"}/${storage.pg.pool_size ?? "—"} 空闲 · 上限 ${storage.pg.pool_max ?? "—"}`} />}
        <Info label="技能镜像" value={storage?.mirror_enabled ? `OpenViking · 积压 ${storage.mirror?.backlog ?? 0}` : "关闭"} />
        <Info label="模型服务地址" value={model?.base_url || "未配置"} />
        <Info label="模型密钥" value={model ? model.api_key_present ? "已配置" : "未配置" : "未读取"} />
        <Info label="当前登录角色" value={user?.platform_role === "platform_admin" ? "平台管理员" : isAdmin ? "租户管理员" : "普通成员"} />
        {logs?.file_state && <Info label="服务日志" value={`${logs.last_write_error || logs.path || "平台日志"} · 队列丢弃 ${logs.dropped_count ?? 0} · 未落盘 ${logs.file_missed_count ?? 0}`} />}
        {replay && <Info label="回放环境" value={<>{replay.configured && replay.enabled ? replay.file : "未绑定"}
          <button className="ops-link ml-2" onClick={() => navigate?.("evolution-settings", { settingsTab: "replay" })}>管理回放</button></>} />}
      </div>
    </details>
    <details className="ops-disclosure">
      <summary><ChevronDown size={15} />OpenViking 部署与目录检查</summary>
      <DeploymentPanel sharing={sharing} isAdmin={isAdmin && user?.platform_role === "platform_admin"} onSave={saveDeployment} />
    </details>
  </div>;
}

function Info({ label, value, state }: { label: string; value: ReactNode; state?: "on" | "off" | "err" }) {
  return (
    <div className="rounded-lg border border-border bg-background/60 p-3">
      <div className="mb-1 flex items-center gap-2 text-xs font-semibold text-muted-foreground">
        {state && <Dot state={state} />}
        {label}
      </div>
      <div className="break-all text-sm font-semibold">{value}</div>
    </div>
  );
}

function DeploymentPanel({
  sharing,
  isAdmin,
  onSave,
}: {
  sharing: SharingConfig | null;
  isAdmin: boolean;
  onSave: (settings: SharingUpdate) => Promise<void>;
}) {
  const [deployment, setDeployment] = useState<VikingDeployment>("cloud");
  const [override, setOverride] = useState("");
  const [account, setAccount] = useState("default");
  const [rootKey, setRootKey] = useState("");
  const [rootKeyDirty, setRootKeyDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [bootstrapping, setBootstrapping] = useState(false);
  const [dirsReport, setDirsReport] = useState<VikingDirsReport | null>(null);

  // Sync local edit state from the server whenever the loaded config changes,
  // unless the user has an unsaved edit in flight.
  useEffect(() => {
    if (dirty || !sharing) return;
    setDeployment((sharing.deployment as VikingDeployment) || "cloud");
    setOverride(sharing.endpoint ?? sharing.endpoint_override ?? "");
    setAccount(sharing.account || "default");
    setRootKey("");
    setRootKeyDirty(false);
  }, [sharing, dirty]);

  const cloudEndpoint = sharing?.cloud_endpoint || "https://api.vikingdb.cn-beijing.volces.com/openviking";
  const localEndpoint = sharing?.local_endpoint || "http://localhost:1933";
  const effectiveEndpoint =
    override.trim() || (deployment === "local" ? localEndpoint : cloudEndpoint);
  const normalizeEndpoint = (endpoint: string | undefined) => (endpoint || "").trim().replace(/\/+$/, "");
  const currentReport = !dirty && dirsReport
    && normalizeEndpoint(dirsReport.endpoint) === normalizeEndpoint(effectiveEndpoint)
    && dirsReport.account_id === (account.trim() || "default")
    ? dirsReport : null;
  const reportOk = currentReport?.action === "ok"
    && !currentReport.error && !currentReport.errors?.length;
  const checkStatus = currentReport
    ? reportOk ? "目录检查通过" : currentReport.action === "partial" ? "部分目录检查失败" : "目录检查失败"
    : dirty ? "未检查（请先保存设置）" : "未检查";

  async function handleSave() {
    setSaving(true);
    try {
      await onSave({
        deployment,
        endpoint_override: override.trim(),
        account: account.trim() || "default",
        // team_user / root_prefix are no longer user-configurable: the account
        // is the tenant boundary, so the backend keeps its internal defaults.
        ...(rootKeyDirty && rootKey.trim() ? { api_key: rootKey } : {}),
      });
      setDirsReport(null);
      setDirty(false);
    } catch (e: any) {
      toastErr("保存失败", e.message);
    } finally {
      setSaving(false);
    }
  }

  // Check the OpenViking account namespace and create any missing directory
  // (shared skeleton + registered users' personal spaces). Idempotent: existing
  // directories are never modified. Mainly used to repair accounts created
  // before the automatic bootstrap existed.
  async function handleBootstrapDirs() {
    if (dirty || !sharing) return;
    setBootstrapping(true);
    setDirsReport(null);
    try {
      const result = await runSkillCommand<{ openviking_dirs: VikingDirsReport }>(
        "/api/sharing-config/bootstrap-dirs",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ account: account.trim() || undefined }),
        }
      );
      const report = result.openviking_dirs || {};
      setDirsReport(report);
      const summary =
        `新建 ${report.created?.length || 0} 个 · 已存在 ${report.existing?.length || 0} 个` +
        (report.errors?.length ? ` · ${report.errors.length} 个失败` : "");
      if (normalizeEndpoint(report.endpoint) !== normalizeEndpoint(effectiveEndpoint)
        || report.account_id !== (account.trim() || "default")) {
        toastErr("目录检查结果与当前设置不一致", `Endpoint=${report.endpoint || "—"}，Account=${report.account_id || "—"}`);
      } else if (report.action !== "ok" || report.error || report.errors?.length) {
        toastErr("目录检查失败", report.error || report.errors?.[0]?.error || "OpenViking 不可用");
      } else {
        toastOk("OpenViking 目录已就绪", summary);
      }
    } catch (e: any) {
      toastErr("目录检查失败", e.message);
    } finally {
      setBootstrapping(false);
    }
  }

  const options: Array<{ key: VikingDeployment; title: string; desc: string }> = [
    {
      key: "cloud",
      title: "火山云 OpenViking",
      desc: "使用火山引擎托管的 OpenViking 服务，开箱即用。",
    },
    {
      key: "local",
      title: "自建 OpenViking",
      desc: "连接自建的 openviking-server（本机或远程机器，默认 localhost:1933，可在下方 Endpoint 覆盖中填写远程地址）。",
    },
  ];

  return (
    <Panel title="OpenViking 部署">
      <div className="space-y-4 p-4">
        <div className="grid gap-3 md:grid-cols-2">
          {options.map((opt) => {
            const selected = deployment === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                disabled={!isAdmin}
                onClick={() => {
                  setDeployment(opt.key);
                  setDirty(true);
                }}
                className={cn(
                  "rounded-lg border p-4 text-left transition",
                  selected ? "border-primary bg-primary/5" : "border-border bg-background/60",
                  isAdmin ? "clickable" : "cursor-default opacity-80"
                )}
              >
                <div className="flex items-center gap-2">
                  <Dot state={selected ? "on" : "off"} />
                  <span className="text-sm font-bold">{opt.title}</span>
                </div>
                <div className="mt-1.5 text-xs leading-relaxed text-muted-foreground">{opt.desc}</div>
              </button>
            );
          })}
        </div>

        <div>
          <div className="mb-1.5 text-xs font-semibold text-muted-foreground">
            Endpoint 覆盖（自建远程地址填这里，如 http://openviking.example.com:1933；留空使用默认地址）
          </div>
          <Input
            aria-label="OpenViking Endpoint"
            value={override}
            disabled={!isAdmin}
            placeholder={deployment === "local" ? localEndpoint : cloudEndpoint}
            onChange={(e) => {
              setOverride(e.target.value);
              setDirty(true);
            }}
          />
          <div className="mt-1.5 text-[11px] text-muted-soft">
            {dirty ? "待保存地址" : "生效地址"}：<span className="mono break-all">{effectiveEndpoint || "—"}</span>
            {" · "}{checkStatus}
          </div>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <ConfigInput
            label="OpenViking Account"
            value={account}
            disabled={!isAdmin}
            onChange={(value) => { setAccount(value); setDirty(true); }}
          />
          <ConfigInput
            label={`OpenViking Root Key${sharing?.api_key_present ? "（已配置，留空保留）" : ""}`}
            value={rootKey}
            type="password"
            disabled={!isAdmin}
            onChange={(value) => { setRootKey(value); setRootKeyDirty(true); setDirty(true); }}
          />
        </div>

        <div className="rounded-lg border border-border bg-background/60 p-3 text-xs leading-relaxed text-muted-foreground">
          Trusted 模式只配置一个 Root Key。服务端通过 Account + Name 访问个人记忆和团队资源，普通用户不持有个人 Key。
        </div>

        {isAdmin ? (
          <div className="flex justify-end gap-2">
            <Button
              variant="outline"
              disabled={bootstrapping || saving || dirty || !sharing}
              title={dirty ? "请先保存部署设置，再检查目录" : undefined}
              onClick={handleBootstrapDirs}
            >
              {bootstrapping ? "检查中…" : "检查并补齐目录"}
            </Button>
            <Button
              variant="outline"
              disabled={saving || bootstrapping || !dirty}
              onClick={() => {
                setDeployment((sharing?.deployment as VikingDeployment) || "cloud");
                setOverride(sharing?.endpoint ?? sharing?.endpoint_override ?? "");
                setAccount(sharing?.account || "default");
                setRootKey("");
                setRootKeyDirty(false);
                setDirty(false);
              }}
            >
              重置
            </Button>
            <Button disabled={saving || bootstrapping || !dirty} onClick={handleSave}>
              {saving ? "保存中…" : "保存部署设置"}
            </Button>
          </div>
        ) : (
          <div className="rounded-lg border border-border bg-background/60 p-3 text-xs text-muted-foreground">
            仅管理员可切换 OpenViking 部署（云上 / 本地）。
          </div>
        )}

        {dirsReport ? (
          <div className="rounded-lg border border-border bg-background/60 p-3 text-xs leading-relaxed text-muted-foreground">
            {currentReport ? "目录检查" : "上次检查（与当前设置不一致）"}
            （Endpoint=<span className="mono break-all">{dirsReport.endpoint || "—"}</span>，
            account=<span className="mono break-all">{dirsReport.account_id || "—"}</span>）：
            新建 <span className="font-semibold">{dirsReport.created?.length || 0}</span> 个 ·
            已存在 <span className="font-semibold">{dirsReport.existing?.length || 0}</span> 个
            {dirsReport.errors?.length ? (
              <span className="text-destructive">
                {" "}· {dirsReport.errors.length} 个失败：
                {dirsReport.errors
                  .slice(0, 3)
                  .map((item) => `${item.uri}（${item.error}）`)
                  .join("；")}
                {dirsReport.errors.length > 3 ? " …" : ""}
              </span>
            ) : null}
            {dirsReport.error ? (
              <span className="text-destructive"> · {dirsReport.error}</span>
            ) : null}
          </div>
        ) : null}
      </div>
    </Panel>
  );
}

function ConfigInput({
  label,
  value,
  onChange,
  disabled,
  placeholder,
  type = "text",
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  placeholder?: string;
  type?: "text" | "password";
}) {
  return (
    <div>
      <div className="mb-1.5 text-xs font-semibold text-muted-foreground">{label}</div>
      <Input
        aria-label={label}
        type={type}
        value={value}
        disabled={disabled}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}
