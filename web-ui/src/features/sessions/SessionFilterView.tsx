import { api } from "@/api/client";
import { agentRuntimeLabel } from "@/components/AgentRuntimeMark";
import { Empty, PaginationControls } from "@/components/common";
import { Button } from "@/components/ui/button";
import { AuditRecord, AuditRefresh, AuditSearch, AuditTime, auditTime } from "@/features/admin/auditRecords";
import SessionModal, { type SessTab } from "@/features/skills/dashboard/SessionModal";
import { useEffect, useState } from "react";
import type { LedgerRow, SessionFilterAuditItem, SessionFilterAuditResp } from "./api/client";
import SessionSkillChips from "./components/SessionSkillChips";
import { useSessionList, type SessionListFilters } from "./hooks/useSessionList";

const PAGE_SIZE = 20;
const day = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" });
const permissions = "需要当前租户的管理员权限才能查看会话过滤记录。";
const labels = new Map(Object.entries({
  valuable: "有价值", skipped: "已跳过", chitchat: "闲聊", memory_candidate: "个人记忆候选", task_only: "仅当前任务",
  model: "模型分析", heuristic: "规则判断", merged: "联合分析", archived: "已归档", queued: "排队中", consumed: "已消费",
  push: "主动上报", pull: "数据源拉取", conversation: "整段会话",
}));
const label = (key?: string) => key ? labels.get(key) ?? key : "未记录";
type FilterAudit = SessionFilterAuditItem["value_judge"];
// The page returns a storage decision. The finer classification and reason live in the archived record.
type AuditSession = LedgerRow & { decision?: string; judge?: { evidence_reason?: string } };
type OpenSession = (sid: string, tab: SessTab) => void;

function auditError(message: string) {
  return message === "TENANT_ADMIN_REQUIRED" ? permissions : message;
}

function SessionEvidence({ row, open }: { row: AuditSession; open: OpenSession }) {
  const [audit, setAudit] = useState<FilterAudit>(row.value_judge);
  const [error, setError] = useState("");
  const [waiting, setWaiting] = useState(false);
  const pending = row.analysis_state === "pending";
  useEffect(() => {
    if (pending || row.value_judge?.reason) return;
    let current = true;
    setWaiting(true);
    api<{ filter_audit?: FilterAudit }>(`/api/sessions/${encodeURIComponent(row.session_id)}`)
      .then(data => { if (current) setAudit(data.filter_audit); })
      .catch(e => { if (current) setError(auditError(e.message)); })
      .finally(() => { if (current) setWaiting(false); });
    return () => { current = false; };
  }, [pending, row.session_id, row.value_judge?.reason]);

  return <>
    {!pending && <dl>
      <dt>判定依据</dt>
      <dd>{waiting ? "正在读取判定依据…" : error ? <span role="alert">{error}</span> :
        audit?.reason || "未记录判定依据"}</dd>
      {audit?.decision && <><dt>分析结论</dt>
        <dd>{[label(audit.decision), audit.mode && label(audit.mode), audit.model,
          audit.confidence != null && `置信度 ${Math.round(audit.confidence * 100)}%`].filter(Boolean).join(" · ")}</dd></>}
      {row.judge?.rationale && <><dt>评分说明</dt><dd>{row.judge.rationale}</dd></>}
    </dl>}
    <div className="flex flex-wrap gap-2">
      <Button variant="outline" size="sm" onClick={() => open(row.session_id, "detail")}>
        {pending ? "查看首批会话" : "查看会话原文"}
      </Button>
      {!pending && <Button variant="outline" size="sm" onClick={() => open(row.session_id, "process")}>查看分析过程</Button>}
    </div>
    {!!row.batches?.length && <details>
      <summary className="text-accent">归档批次 · {row.batches.length}</summary>
      <ol>{row.batches.map((batch, i) => <li key={batch.session_id} className="mt-1.5">
        <button className="text-left text-accent hover:underline" onClick={() => open(batch.session_id, "detail")}>
          第 {i + 1} 批 · {batch.title || batch.session_id}
          {batch.num_turns != null && ` · ${batch.num_turns} 轮`}
        </button>
        <p>发生 {auditTime(batch.timestamp)} · 入库 {auditTime(batch.ingested_at)}</p>
      </li>)}</ol>
    </details>}
    <details>
      <summary className="text-accent">来源、模型与 Skill 版本</summary>
      <dl className="mt-2">
        <dt>会话 ID</dt><dd>{row.session_id}</dd>
        {row.meta?.user_id && <><dt>用户 ID</dt><dd>{row.meta.user_id}</dd></>}
        {row.meta?.trace_id && <><dt>Trace ID</dt><dd>{row.meta.trace_id}</dd></>}
        <dt>归档</dt><dd>{label(row.source)} · {label(row.status)} · 入库 {auditTime(row.ingested_at)}</dd>
        <dt>模型</dt><dd>{row.models?.join("、") || "未记录"}</dd>
        {row.meta?.client_source_id && <><dt>核对缺失轮次</dt>
          <dd><code className="select-all">te session reconcile --source-id {row.meta.client_source_id}</code></dd></>}
      </dl>
      <div className="mt-2 [&>div]:!min-w-0 [&>div]:!w-full"><SessionSkillChips row={row} /></div>
    </details>
  </>;
}

function SessionRow({ row, open }: { row: AuditSession; open: OpenSession }) {
  const decision = row.decision || row.value_judge?.decision;
  const pending = row.analysis_state === "pending";
  const score = row.judge?.overall_score;
  const reason = row.value_judge?.reason;
  const assessment = row.judge?.evidence_reason || row.judge?.rationale;
  return <AuditRecord summary={<>
    <AuditTime value={row.timestamp} />
    <span>
      <strong className={decision === "valuable" && !pending ? "text-emerald-700" : "text-accent"}>
        {pending ? "待分析" : label(decision)}
      </strong>
      <span className="audit-record-sub">{score != null ? "评分 " + score.toFixed(2) : label(row.status)}</span>
    </span>
    <span>{row.user_alias || row.meta?.user_id || "未记录提交人"}
      {row.meta?.user_attribution === "connection_default" && " · 默认归属"}
      <span className="audit-record-sub">
        {row.meta?.runtime_type ? agentRuntimeLabel(row.meta.runtime_type) : label(row.source)}
        {row.num_turns != null && ` · ${row.turn_count_basis === "batch_sum" ? "各批合计 " : ""}${row.num_turns} 轮`}
        {!!row.meta?.capture?.partial_turns && " · 部分轨迹"}
      </span>
    </span>
    <span>
      <span className="line-clamp-2 font-medium">{row.title || row.session_id}</span>
      <span className="mt-1 line-clamp-1 text-xs text-muted-foreground">
        {pending ? "等待整段会话分析" : reason ? "判定依据 · " + reason : assessment ? "评审 · " + assessment : "展开查看判定依据"}
      </span>
    </span>
  </>}>
    <SessionEvidence row={row} open={open} />
  </AuditRecord>;
}

export default function SessionFilterView({ active }: { active: boolean }) {
  const [stats, setStats] = useState<SessionFilterAuditResp["stats"] | null>(null);
  const [statsError, setStatsError] = useState("");
  const [filters, setFilters] = useState<SessionListFilters>({});
  const [search, setSearch] = useState("");
  const [skill, setSkill] = useState("");
  const [range, setRange] = useState("");
  const [order, setOrder] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [selected, setSelected] = useState<{ sid: string; tab: SessTab } | null>(null);
  const sessions = useSessionList({ filters, grouped: true, pageSize: PAGE_SIZE, enabled: active });

  useEffect(() => {
    if (!active) return;
    let current = true;
    setStatsError("");
    api<SessionFilterAuditResp>("/api/sessions/analysis")
      .then(data => { if (current) setStats(data.stats || null); })
      .catch(e => {
        if (!current) return;
        setStats(null);
        setStatsError(auditError(e.message));
      });
    return () => { current = false; };
  }, [active, refresh]);

  const update = (patch: SessionListFilters) => {
    sessions.setPage(1);
    setFilters({ ...filters, search: search.trim(), skill: skill.trim(), ...patch });
  };
  const reset = () => {
    setSearch(""); setSkill(""); setRange(""); setOrder(""); sessions.setPage(1); setFilters({});
  };
  const records = sessions.rows ?? [];
  const skills = [...new Set(records.flatMap(row => [...(row.used_skills || []), ...(row.available_skills || [])]))];
  const rows = [...records];
  if (order === "turns") rows.sort((a, b) => (b.num_turns ?? -1) - (a.num_turns ?? -1));
  if (order === "high" || order === "low") {
    rows.sort((a, b) => {
      const left = a.judge?.overall_score, right = b.judge?.overall_score;
      if (left == null || right == null) return Number(left == null) - Number(right == null);
      return order === "high" ? right - left : left - right;
    });
  }
  const start = (sessions.page - 1) * PAGE_SIZE;
  const pageError = auditError(sessions.error || "");
  const decisions = stats?.decisions ?? {};
  const modes = Object.entries(stats?.modes ?? {}).map(([mode, count]) => `${label(mode)} ${count}`).join(" · ");
  const options = [...new Set(["valuable", "skipped", ...Object.keys(decisions)])].filter(Boolean);
  if (statsError === permissions || pageError === permissions) return <p role="alert" className="audit-record-error">{permissions}</p>;

  return <section className="audit-records" aria-label="会话过滤记录">
    <div className="audit-record-bar" aria-label="全部已分析会话">
      {statsError ? <span role="alert">汇总加载失败，{statsError}</span> : <>
        <span>已分析<strong>{stats?.total ?? "—"}</strong></span>
        {options.map(k => <span key={k}>{label(k)}<strong>{stats ? decisions[k] ?? 0 : "—"}</strong></span>)}
        <span className="text-muted-foreground">{modes}</span>
      </>}
      <span className="ml-auto">汇总不含待分析会话，不随筛选变化</span>
    </div>
    <form className="audit-record-tools" onSubmit={e => { e.preventDefault(); update({}); }}>
      <AuditSearch label="搜索会话标题或 ID" value={search} onChange={setSearch} />
      <input className="w-32" aria-label="筛选 Skill" list="audit-skill-options" value={skill}
        placeholder="全部 Skill" onChange={e => setSkill(e.target.value)} />
      <datalist id="audit-skill-options">{skills.map(s => <option key={s} value={s} />)}</datalist>
      <select aria-label="过滤结果" value={filters.decision || ""} onChange={e => update({ decision: e.target.value })}>
        <option value="">全部结果</option>{options.map(k => <option key={k} value={k}>{label(k)}</option>)}
      </select>
      <select aria-label="会话发生时间" value={range} onChange={e => {
        const value = e.target.value;
        setRange(value);
        if (value === "custom") return;
        const since = Date.now() - (Number(value) - 1) * 86400000;
        update({ start: value && day.format(since) + "T00:00:00+08:00", end: value && day.format(Date.now()) + "T23:59:59.999999+08:00" });
      }}>
        <option value="">全部时间</option><option value="1">今天</option>
        {[3, 7, 30, 90].map(n => <option key={n} value={n}>最近 {n} 天</option>)}
        <option value="custom">自定义日期</option>
      </select>
      {range === "custom" && <>
        <input type="date" aria-label="开始日期" value={filters.start?.slice(0,10) || ""} max={filters.end?.slice(0,10)}
          onChange={e => update({ start: e.target.value && e.target.value + "T00:00:00+08:00" })} />
        <input type="date" aria-label="结束日期" value={filters.end?.slice(0,10) || ""} min={filters.start?.slice(0,10)}
          onChange={e => update({ end: e.target.value && e.target.value + "T23:59:59.999999+08:00" })} />
      </>}
      <select aria-label="排序" value={order} onChange={e => {
        setOrder(e.target.value);
        if (e.target.value === "oldest" || order === "oldest") {
          update({ sort_by: e.target.value === "oldest" ? "time" : "", order: e.target.value === "oldest" ? "asc" : "" });
        }
      }}>
        <option value="">最新优先</option><option value="oldest">最旧优先</option>
        <option value="low">本页低分优先</option><option value="high">本页高分优先</option>
        <option value="turns">本页轮数最多</option>
      </select>
      <Button size="sm" type="submit" variant="outline">查询</Button>
      {(search || skill || range || order || Object.values(filters).some(Boolean)) &&
        <button type="button" className="text-xs text-accent" onClick={reset}>清除筛选</button>}
      <span className="ml-auto text-xs text-muted-foreground" aria-live="polite">
        {sessions.loading ? "正在加载…" : !pageError && `共 ${sessions.total} 条`}
      </span>
      <AuditRefresh loading={sessions.loading} onClick={() => { setRefresh(n => n + 1); sessions.reload(); }} />
    </form>
    {pageError && <p className="audit-record-error" role="alert">读取会话失败，{pageError}</p>}
    {!pageError && !sessions.loading && !rows.length && <Empty>暂无匹配的会话</Empty>}
    {!pageError && !!rows.length && <>
      <div className="audit-record-grid audit-record-head">
        <span>北京时间</span><span>过滤结果</span><span>提交人 / 来源</span><span>会话与判定依据</span>
      </div>
      {rows.map(row => <SessionRow key={row.session_id + ":" + refresh} row={row}
        open={(sid, tab) => setSelected({sid, tab})} />)}
      <PaginationControls page={sessions.page} totalPages={Math.ceil(sessions.total / PAGE_SIZE)}
        total={sessions.total} start={start} end={start + rows.length} onPageChange={sessions.setPage} />
    </>}
    {selected && <SessionModal sid={selected.sid} initialTab={selected.tab} open={active} onClose={() => setSelected(null)} />}
  </section>;
}
