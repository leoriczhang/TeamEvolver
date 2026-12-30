import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowUpRight, ChevronDown, RefreshCw, Search, SlidersHorizontal } from "lucide-react";
import { api, getActiveTenantId } from "@/api/client";
import { EntityReferences } from "@/components/EntityReferences";
import { PaginationControls, usePagedItems } from "@/components/common";
import { Button } from "@/components/ui/button";
import { fmtTime } from "@/lib/format";
import type { EvolveHistoryCycle } from "./api/client";
import {
  auditAction, auditCycle, auditExplanation, auditOutcome, auditReason, auditState, entryName, entryReason,
  needsAuditRefresh, type AuditCycle, type AuditEntry, type AuditJob,
} from "./evolutionAudit";
import EvolutionThresholdSettings from "./EvolutionThresholdSettings";
import "./evolutionAudit.css";

type OpenLogs = (id: string) => void;
const initialQuery = { sessionId: "", limit: 50 };

function link(view: string, focus: Record<string, string>) {
  const params = new URLSearchParams({ view, ...focus });
  const tenant = getActiveTenantId();
  if (tenant) params.set("tenant", tenant);
  return `?${params}`;
}

function CandidateLink({ entry }: { entry: AuditEntry }) {
  const id = entry.candidate_id || entry.job_id;
  if (!id) return null;
  return <a href={link("candidates", { candidate: id })} target="_blank" rel="noopener noreferrer"
    title={id}>查看候选{entry.candidate_revision ? ` r${entry.candidate_revision}` : ""}<ArrowUpRight size={13} aria-hidden /></a>;
}

function AuditDetail({ cycle: c, onOpenTaskLogs }: { cycle: AuditCycle; onOpenTaskLogs?: OpenLogs }) {
  return <div className="ea-detail">
    {c.sources?.length ? <p>来源技能　{c.sources.join("、")}</p> : null}
    {c.reason && <p><EntityReferences text={auditReason(c.reason)} /></p>}
    {c.judge?.rationale && <p>会话评审　<EntityReferences text={c.judge.rationale} /></p>}
    {c.entries.map((entry, i) => {
      const counts = entry.evidence_counts;
      const reason = entryReason(entry);
      return <div className="ea-entry" key={i}>
        <div className="ea-line">
          <strong>{c.kind === "merge" ? c.target || "归并候选" : entryName(entry)}</strong>
          {entry.version != null && <span>v{entry.version}</span>}
          <span>{auditAction(entry.action)}</span>{entry.uploaded && <span>已上传</span>}
          {!!entry.session_ids?.length && <span className="ea-muted">关联 {entry.session_ids.length} 个会话</span>}
          <CandidateLink entry={entry} />
        </div>
        {reason && <p><EntityReferences text={reason} /></p>}
        {counts && <p className="ea-muted">独立会话 {counts.sessions} / 最少 {counts.min_sessions} · 不同用户 {counts.users} / 最少 {counts.min_users}</p>}
        {entry.validation_acceptance?.reason && <p>验证未启动　{entry.validation_acceptance.reason}</p>}
        {(entry.candidate_id || entry.job_id) && <p className="ea-muted">候选 ID　<code>{entry.candidate_id || entry.job_id}</code></p>}
        {!!entry.file_changes?.length && <details><summary>变更文件（{entry.file_changes.length}）</summary>
          {entry.file_changes.map((file, n) => <p key={n}>{file.operation === "delete" ? "删除" : "更新"}　{file.path} {file.reason}</p>)}
        </details>}
      </div>;
    })}
    <div className="ea-line ea-muted">
      {c.finished_at && <span>完成于 {fmtTime(c.finished_at)}</span>}
      {c.command_id && <span>任务 ID　<code>{c.command_id}</code></span>}
      {c.retry_job_id && (onOpenTaskLogs
        ? <button type="button" onClick={() => onOpenTaskLogs(c.retry_job_id!)}>查看重试任务日志</button>
        : <span>重试任务　{c.retry_job_id}</span>)}
    </div>
    {!!c.session_ids?.length && <details>
      <summary>来源会话（{c.session_ids.length}）</summary>
      {c.session_ids.map(id => <p key={id}><a href={link("dashboard", { session_ref: id })} target="_blank"
        rel="noopener noreferrer">{id} <ArrowUpRight size={13} aria-hidden /></a></p>)}
    </details>}
  </div>;
}

function AuditRow({ cycle: c, onOpenTaskLogs }: { cycle: AuditCycle; onOpenTaskLogs?: OpenLogs }) {
  const [expanded, setExpanded] = useState(false);
  const state = auditState(c);
  const time = fmtTime(c.timestamp);
  const explanation = auditExplanation(c);
  const candidate = c.entries.find(e => e.candidate_id || e.job_id);
  const stats = c.kind === "evolution" && c.hasResult && (c.sessions != null || c.entries.length > 0)
    ? `${c.sessions ?? c.session_ids?.length ?? 0} 会话 / ${c.skill_groups} 技能组` : "";
  return <li className="ea-row" data-expanded={expanded}>
    <div className="ea-summary">
      <button type="button" className="ea-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
        <span className="ea-time"><ChevronDown size={14} aria-hidden /><time dateTime={c.timestamp}>{time}</time></span>
        <span className="ea-type">{c.taskType}{stats && <small>{stats}</small>}</span>
        <span className="ea-state" data-tone={state.tone}>{state.label}</span>
        <span className="ea-outcome"><strong>{auditOutcome(c)}</strong>
          {explanation && <small>{explanation}</small>}
        </span>
      </button>
      <span className="ea-actions">
        {candidate && !expanded && <CandidateLink entry={candidate} />}
        {c.command_id && onOpenTaskLogs && <button type="button"
          onClick={() => onOpenTaskLogs(c.command_id!)}>查执行日志</button>}
      </span>
    </div>
    {expanded && <AuditDetail cycle={c} onOpenTaskLogs={onOpenTaskLogs} />}
  </li>;
}

export default function AuditView({ active, canManage = false, onOpenTaskLogs }: {
  active: boolean; canManage?: boolean; onOpenTaskLogs?: OpenLogs;
}) {
  const [cycles, setCycles] = useState<AuditCycle[]>([]);
  const [sessionId, setSessionId] = useState("");
  const [keyword, setKeyword] = useState("");
  const [bySession, setBySession] = useState(false);
  const [kind, setKind] = useState("");
  const [state, setState] = useState("");
  const [settings, setSettings] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [query, setQuery] = useState(initialQuery);
  const requestSequence = useRef(0);
  const fetching = useRef(false);

  const refresh = useCallback(async (filters: typeof query, quiet = false) => {
    if (quiet && fetching.current) return;
    const sequence = ++requestSequence.current;
    fetching.current = true;
    if (!quiet) setLoading(true);
    try {
      const qs = new URLSearchParams({ limit: String(filters.limit) });
      if (filters.sessionId) qs.set("session_id", filters.sessionId);
      const data = await api<{ cycles: EvolveHistoryCycle[] }>(`/history?${qs}`);
      const next = (data.cycles || []).map(auditCycle).filter((c): c is AuditCycle => c !== null);
      const unfinished = next.filter(c => !c.hasResult && c.command_id);
      // Unfinished history rows have no task status. Read it with bounded concurrency.
      for (let offset = 0; offset < unfinished.length; offset += 4) {
        if (sequence !== requestSequence.current) return;
        const batch = unfinished.slice(offset, offset + 4);
        const jobs = await Promise.allSettled(batch.map(c => api<AuditJob>(
          `/api/jobs/${encodeURIComponent(c.command_id!)}`,
        )));
        jobs.forEach((job, index) => {
          if (job.status === "fulfilled") {
            batch[index].taskStatus = job.value.status;
            batch[index].taskError = job.value.error_code;
          }
        });
      }
      if (sequence === requestSequence.current) { setCycles(next); setError(""); }
    } catch (e) {
      if (sequence === requestSequence.current) setError(e instanceof Error ? e.message : "加载失败");
    } finally {
      if (sequence === requestSequence.current) {
        fetching.current = false;
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (active) void refresh(query);
    return () => { requestSequence.current++; };
  }, [active, query, refresh]);

  const pending = cycles.some(needsAuditRefresh);
  useEffect(() => {
    if (!active || !pending) return;
    const timer = window.setInterval(() => { void refresh(query, true); }, 5000);
    return () => window.clearInterval(timer);
  }, [active, pending, query, refresh]);

  const search = keyword.trim().toLowerCase();
  const filtered = cycles.filter(c => (!kind || kind === c.kind) && (!state || state === auditState(c).filter)
    && (!search || [c.command_id, c.taskType, c.target, auditReason(c.reason || ""), c.taskError, ...(c.sources ?? []),
      ...c.entries.flatMap(e => [e.skill_name, e.candidate_id, e.job_id, entryReason(e)])]
      .some(value => value?.toLowerCase().includes(search))));
  const pager = usePagedItems(filtered, 15);
  const { setPage } = pager;
  useEffect(() => { setPage(1); }, [kind, state, query, search, setPage]);
  const generated = filtered.reduce((n, c) => n + Number(c.candidates_queued ?? 0), 0);
  const uploaded = filtered.reduce((n, c) => n + Number(c.uploaded_skills ?? 0), 0);
  const sessions = filtered.reduce((n, c) => n + Number(c.sessions ?? c.session_ids?.length ?? 0), 0);

  function request(next: typeof query) {
    if (next.sessionId === query.sessionId && next.limit === query.limit) void refresh(query);
    else { setCycles([]); setError(""); setQuery(next); }
  }

  return <section className="evolution-audit" aria-label="进化记录">
    <form className="ea-filters" onSubmit={e => {
      e.preventDefault();
      request({ ...query, sessionId: sessionId.trim() });
    }}>
      <div className="ea-search">
        <select aria-label="搜索范围" value={bySession ? "session" : "keyword"}
          onChange={e => {
            setBySession(e.target.value === "session");
            setKeyword(""); setSessionId("");
            if (query.sessionId) request({ ...query, sessionId: "" });
          }}>
          <option value="keyword">关键词</option><option value="session">会话 ID</option>
        </select>
        <input type="search" aria-label={bySession ? "会话 ID" : "搜索技能、任务或原因"} value={bySession ? sessionId : keyword}
          placeholder={bySession ? "输入完整会话 ID" : "搜索技能、任务或原因"}
          onChange={e => bySession ? setSessionId(e.target.value) : setKeyword(e.target.value)} />
        <button type="submit" aria-label="查询" disabled={loading}><Search size={15} /></button>
      </div>
      <select aria-label="任务类型" value={kind} onChange={e => setKind(e.target.value)}>
        <option value="">全部类型</option><option value="evolution">技能进化</option>
        <option value="merge">技能归并</option><option value="dependencies">归并联动检查</option>
      </select>
      <select aria-label="执行状态" value={state} onChange={e => setState(e.target.value)}>
        <option value="">全部状态</option><option value="pending">处理中</option>
        <option value="completed">已完成</option><option value="skipped">跳过或未归并</option>
        <option value="attention">需关注</option><option value="stopped">已停止</option>
      </select>
      <select aria-label="查询条数" value={query.limit}
        onChange={e => request({ ...query, limit: Number(e.target.value) })}>
        {[20, 50, 100, 200].map(n => <option key={n} value={n}>最近 {n} 条</option>)}
      </select>
      {canManage && <Button type="button" size="sm" variant="ghost" aria-expanded={settings} onClick={() => setSettings(!settings)}>
        <SlidersHorizontal size={14} />证据门槛
      </Button>}
      <Button type="button" size="sm" variant="outline" onClick={() => void refresh(query)} disabled={loading}>
        <RefreshCw size={14} className={loading ? "animate-spin" : ""} />刷新
      </Button>
    </form>
    {settings && canManage && <div className="ea-settings"><EvolutionThresholdSettings active={active} /></div>}
    {error && <p className="ea-message text-destructive" role="alert">进化记录加载失败，{error}</p>}
    <div className="ea-counts" aria-label="进化记录统计">
      <strong>{filtered.length} 条任务</strong>
      <span>涉及会话 {sessions}</span><span>生成候选 {generated}</span>
      {!!uploaded && <span>上传技能 {uploaded}</span>}
      {pending && <span className="ea-refresh">每 5 秒刷新</span>}
      {(search || kind || state || query.sessionId) && <button type="button" onClick={() => {
        setKeyword(""); setSessionId(""); setKind(""); setState("");
        if (query.sessionId) request({ ...query, sessionId: "" });
      }}>清空筛选</button>}
    </div>
    {filtered.length ? <>
      <div className="ea-head" aria-hidden="true">
        <span>开始时间</span><span>任务类型</span><span>状态</span><span>产出与原因</span><span>操作</span>
      </div>
      <ul className="ea-list">
        {pager.items.map((c, i) => <AuditRow key={c.command_id || `${c.timestamp}-${pager.start + i}`}
          cycle={c} onOpenTaskLogs={onOpenTaskLogs} />)}
      </ul>
      <PaginationControls {...pager} onPageChange={setPage} />
    </> : !error && <p className="ea-message">{loading ? "正在读取进化任务…" :
      query.sessionId || search || kind || state ? "没有符合筛选条件的记录" : "暂无进化记录"}</p>}
  </section>;
}
