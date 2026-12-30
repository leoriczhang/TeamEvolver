import { api } from "@/api/client";
import { Empty, PaginationControls, usePagedItems } from "@/components/common";
import { useEffect, useMemo, useState } from "react";
import { AuditRecord, AuditRefresh, AuditSearch, AuditTime, auditTime } from "./auditRecords";

type Change = { id?: string; platform_role?: string; status?: string };
type Event = {
  id: string; created_at: number; actor: string; action: string; tenant_id: string;
  details: {
    user_id?: string; role?: string; status?: string; reason?: string; expires_at?: number;
    changes?: Change[]; removed?: string[]; [key: string]: unknown;
  };
};

const actions = new Map(Object.entries({
  "membership.update": "更新租户成员", "membership.import": "导入租户成员",
  "support.start": "开启临时支持", "support.stop": "结束临时支持",
  "user.bootstrap": "初始化管理员", "user.register": "用户注册", "user.import": "导入用户",
  "user.agent_bind": "绑定 Agent", "user.agent_register": "注册 Agent 账号",
  "user.update": "保存用户", "user.profile": "修改资料", "user.delete": "删除用户",
  "user.access": "更新平台权限",
}));
const labels = new Map(Object.entries({
  platform_admin: "平台超级管理员", user: "普通账号", tenant_admin: "租户管理员",
  member: "普通成员", active: "正常", disabled: "已停用",
}));

function access(role?: string, status?: string) {
  return [role, status].map(k => k && (labels.get(k) || k)).filter(Boolean).join(" · ");
}

function impacts({ details: d, action, tenant_id }: Event) {
  const lines: string[] = [];
  if (d.user_id) lines.push([d.user_id, access(d.role, d.status)].filter(Boolean).join(" · "));
  for (const change of d.changes ?? []) {
    lines.push([change.id, access(change.platform_role, change.status)].filter(Boolean).join(" · "));
  }
  for (const id of d.removed ?? []) lines.push("已删除账号 " + id);
  if (d.reason) lines.push("原因 · " + d.reason);
  if (action === "support.start" && d.expires_at) lines.push("原定结束 · " + auditTime(d.expires_at));
  if (action === "support.stop") lines.push(tenant_id ? "已结束对该租户的临时访问" : "已结束临时访问");
  return lines.filter(Boolean);
}

export default function IdentityAuditView({ active }: { active: boolean }) {
  const [events, setEvents] = useState<Event[]>([]);
  const [refresh, setRefresh] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [action, setAction] = useState("");
  const [scope, setScope] = useState("");
  useEffect(() => {
    if (!active) return;
    let current = true;
    setLoading(true);
    setError("");
    api<{ events: Event[] }>("/api/identity/audit?limit=200")
      .then(({ events }) => { if (current) setEvents(events); })
      .catch(e => {
        if (!current) return;
        setEvents([]);
        setError(e.status === 403 || e.message === "PLATFORM_ADMIN_REQUIRED"
          ? "仅平台超级管理员可查看权限审计。" : "加载权限记录失败，" + e.message);
      })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [active, refresh]);

  const records = useMemo(() => events.map(event => ({
    event, label: actions.get(event.action) || event.action, impact: impacts(event),
  })), [events]);
  const needle = search.trim().toLowerCase();
  const matches = records.filter(({ event, label, impact }) =>
    (!action || action === event.action) && (!scope || scope === (event.tenant_id || "平台")) &&
    (!needle || [label, event.action, event.actor, event.tenant_id, event.id, ...impact].join(" ").toLowerCase().includes(needle)));
  const pager = usePagedItems(matches, 20);
  const reset = () => { setAction(""); setScope(""); setSearch(""); pager.setPage(1); };

  return <section className="audit-records" aria-label="权限变更记录">
    <div className="audit-record-tools">
      <AuditSearch label="搜索操作人、账号或原因" value={search}
        onChange={value => { setSearch(value); pager.setPage(1); }} />
      <select aria-label="操作类型" value={action} onChange={e => { setAction(e.target.value); pager.setPage(1); }}>
        <option value="">全部操作</option>
        {[...new Set(events.map(e => e.action))].map(k => <option key={k} value={k}>{actions.get(k) || k}</option>)}
      </select>
      <select aria-label="权限范围" value={scope} onChange={e => { setScope(e.target.value); pager.setPage(1); }}>
        <option value="">全部范围</option>
        {[...new Set(events.map(e => e.tenant_id || "平台"))].map(k => <option key={k} value={k}>{k}</option>)}
      </select>
      {(search || action || scope) && <button className="text-xs text-accent" onClick={reset}>清除筛选</button>}
      <span className="ml-auto text-xs text-muted-foreground" aria-live="polite">
        {loading ? "正在加载…" : !error && `匹配 ${matches.length} 条 · 最近 ${events.length} 条记录`}
      </span>
      <AuditRefresh loading={loading} onClick={() => setRefresh(n => n + 1)} />
    </div>
    {error && <p role="alert" className="audit-record-error">{error}</p>}
    {!error && !loading && !matches.length && <Empty>{events.length ? "没有匹配的记录" : "暂无权限变更记录"}</Empty>}
    {!!matches.length && <>
      <div className="audit-record-grid audit-record-head">
        <span>北京时间</span><span>操作</span><span>操作人 / 范围</span><span>影响对象与结果</span>
      </div>
      {pager.items.map(({event, label, impact}) =>
        <AuditRecord key={event.id} summary={<>
          <AuditTime value={event.created_at} />
          <strong className="font-semibold text-accent">{label}</strong>
          <span>{event.actor || "未记录操作人"}<span className="audit-record-sub">{event.tenant_id || "平台"}</span></span>
          <span>
            <span className="line-clamp-2">{impact[0] || (actions.has(event.action) ? "未记录具体变更" : "展开查看记录")}</span>
            {impact.length > 1 && <span className="audit-record-sub">
              {event.action === "support.start" ? impact[1] : `另有 ${impact.length - 1} 项`}
            </span>}
          </span>
        </>}>
          <dl>
            {!!impact.length && <><dt>变更详情</dt><dd>{impact.map((item, i) => <p key={i}>{item}</p>)}</dd></>}
            <dt>操作标识</dt><dd><code>{event.action}</code></dd>
            <dt>审计记录 ID</dt><dd><code>{event.id}</code></dd>
          </dl>
          <details><summary className="text-accent">原始字段</summary>
            <pre className="mt-2">{JSON.stringify(event.details, null, 2)}</pre>
          </details>
        </AuditRecord>)}
      <PaginationControls {...pager} onPageChange={pager.setPage} />
    </>}
  </section>;
}
