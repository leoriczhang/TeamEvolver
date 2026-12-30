import { useEffect, useRef, useState } from "react";
import { api } from "@/api/client";
import { Panel, Pill, type PillTone } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { createRequestId } from "@/lib/requestId";
import { fmtTime } from "@/lib/format";
import type { Candidate } from "@/features/skills/api/client";
import ResearchFindings, { safeLink } from "@/features/skills/dashboard/ResearchFindings";
import ResearchCandidate from "./ResearchCandidate";
import HistoricalExperienceSources from "@/features/skills/HistoricalExperienceSources";

const endpoint = "/api/skill-evolution/research";
type Report = {
  job_id: string; created_at: string; skill_name: string; session_ids: string[];
  goal?: string; model_id?: string; ma_session_id?: string; tool_names?: string[]; phase?: string;
  version?: number; root_job_id?: string; can_continue?: boolean;
  stopping?: boolean; active_review?: string; diagnosis?: string; decision?: string; turns?: number;
  questions?: Array<{ question: string; alternative: string; acceptance: string; rounds: number; accepted: number; selected?: number; deferred?: string; assessment?: string; review_sessions?: string[]; gap?: string }>;
  can_stage?: boolean; candidate_id?: string;
  status: string; reason?: string; findings: Candidate["external_research"];
};
const statuses: Record<string, [string, PillTone]> = {
  queued: ["排队中", "amber"], running: ["研究中", "blue"], retry_wait: ["等待重试", "amber"],
  stopped: ["已停止", "gray"], cancelled: ["已取消", "gray"], completed: ["已完成", "green"], empty: ["暂无建议", "gray"], skipped: ["已跳过", "gray"], failed: ["失败", "red"],
};
const pending = new Set(["queued", "running", "retry_wait"]);

function sessionLink(id: string) {
  const params = new URLSearchParams({ view: "dashboard", session_ref: id });
  const tenant = new URLSearchParams(window.location.search).get("tenant");
  if (tenant) params.set("tenant", tenant);
  return "?" + params;
}

function useResearchSubmission(onCreated: (job: string) => void) {
  const retry = useRef<{ body: string; id: string }>();
  const submitting = useRef(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  async function submit(payload: object) {
    if (submitting.current) return false;
    submitting.current = true;
    setSending(true);
    setError("");
    try {
      const body = JSON.stringify(payload);
      if (retry.current?.body !== body) retry.current = { body, id: createRequestId() };
      const result = await api<{ job_id: string }>(endpoint, {
        method: "POST", headers: { "Content-Type": "application/json", "Idempotency-Key": retry.current.id }, body,
      });
      retry.current = undefined;
      onCreated(result.job_id);
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "提交失败，请重试。");
      return false;
    } finally {
      submitting.current = false;
      setSending(false);
    }
  }

  return { submit, sending, error };
}

function exportReport(row: Report) {
  const lines = [
    row.skill_name || "未绑定 Skill", fmtTime(row.created_at), "任务 ID　" + row.job_id,
    row.ma_session_id ? "方舟 MA Session　" + row.ma_session_id : "",
    row.version ? "版本　V" + row.version : "",
    row.model_id ? "模型　" + row.model_id : "", row.goal ? "目标与验收标准　" + row.goal : "",
    row.tool_names?.length ? "工具　" + row.tool_names.join("、") : "",
    row.decision ? "研究结论　" + row.decision : "",
    row.diagnosis ? "问题诊断　" + row.diagnosis : "",
    ...(row.questions ?? []).flatMap(q => [
      q.question, "验收　" + q.acceptance, "另一种解释　" + q.alternative,
      ...(q.review_sessions ?? []).map(id => "复核 Session　" + id),
      q.assessment ? "补查判断　" + q.assessment : "",
      q.rounds + " 轮 · " + q.accepted + " 条通过复核" + (q.selected != null ? " · 选用 " + q.selected + " 条" : ""),
      q.deferred ? "暂缓理由　" + q.deferred : "", q.gap ? "待核实　" + q.gap : "",
    ]),
    row.reason, "", "报告中的来源和建议需独立核实。",
  ];
  for (const item of row.findings ?? []) {
    lines.push("", item.title, safeLink(item.url)?.href ?? "", item.quote ? "报告引文或观察　" + item.quote : "",
      item.comparison ? "差异分析　" + item.comparison : "", "建议步骤　" + item.procedure,
      "适用限制　" + item.limit, "对照检查　" + item.test);
    if (item.rationale) lines.push("采用理由　" + item.rationale);
    if (item.review) lines.push("独立复核　" + item.review, "反例　" + item.counterexample);
    if (item.corroboration) lines.push("佐证　" + item.corroboration.title,
      safeLink(item.corroboration.url)?.href ?? "", item.corroboration.quote);
  }
  const url = URL.createObjectURL(new Blob([lines.join("\n")], { type: "text/plain;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = "TE-research-" + row.job_id.replace(/[^a-z0-9_-]/gi, "-").slice(-56)
    + (Number.isInteger(row.version) ? "-v" + row.version : "") + ".txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

type SubmitProps = { revision: number; disabled: boolean; onCreated: (job: string) => void };

function ContinueResearch({ row, revision, disabled, onCreated }: SubmitProps & { row: Report }) {
  const [instruction, setInstruction] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const { submit, sending, error } = useResearchSubmission(onCreated);
  const clean = instruction.trim();
  const valid = clean.length > 0 && Array.from(clean).length <= 1000;

  if (submitted) return <p role="status" className="text-muted-foreground">已提交新一轮研究。</p>;
  if (!expanded) return <Button type="button" size="sm" variant="outline" disabled={disabled}
    onClick={() => setExpanded(true)}>继续研究</Button>;
  return <form className="mt-2 w-full space-y-2 rounded-lg border bg-muted/25 p-3" onSubmit={async event => {
    event.preventDefault();
    if (disabled || !valid || sending) return;
    if (await submit({ previous_job_id: row.job_id, instruction: clean, revision })) {
      setInstruction(""); setSubmitted(true);
    }
  }}>
    <label className="block space-y-1">
      <strong>补充研究要求</strong>
      <Textarea aria-label="补充研究要求" value={instruction} disabled={disabled || sending}
        placeholder="例如补充独立来源，或直接贴新的公开参考链接。请勿输入敏感信息。"
        onChange={event => setInstruction(event.target.value)} />
    </label>
    <p className="text-xs leading-relaxed text-muted-foreground">
      方舟将在同一个 MA Session 中继续研究并保留原版本。补充要求会发送到云端，可能产生费用。
    </p>
    <div className="flex flex-wrap items-center gap-2">
      <Button type="submit" size="sm" disabled={!valid || sending || disabled}>{sending ? "提交中…" : "提交新一轮"}</Button>
      <Button type="button" size="sm" variant="ghost" disabled={sending} onClick={() => setExpanded(false)}>取消</Button>
      <span className={Array.from(clean).length > 1000 ? "text-destructive" : "text-muted-foreground"}>
        {Array.from(clean).length} / 1000
      </span>
    </div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </form>;
}

function ReportRow({ row, latest, enabled, ...props }: SubmitProps & { row: Report; latest: boolean; enabled: boolean }) {
  const stop = useResearchSubmission(props.onCreated);
  const [label, tone] = statuses[row.status] ?? [row.status, "gray"];
  const tools = [...new Set(row.tool_names || [])];
  const complete = row.status === "completed" || row.status === "empty";
  const resume = latest && enabled && row.can_continue === true && !!row.ma_session_id && complete;
  return <details className="min-w-0 py-3 text-[13px]">
    <summary className="cursor-pointer">
      <span className="inline-flex max-w-[94%] flex-wrap items-center gap-x-3 gap-y-1 align-middle">
        <Pill tone={tone}>{label}</Pill>
        <strong className="break-all">{row.skill_name || "未绑定 Skill"}</strong>
        {row.version && <Pill tone="gray">V{row.version}</Pill>}
        {pending.has(row.status) && row.phase && <span className="text-xs text-accent">{row.phase}</span>}
        <span className="text-xs text-muted-foreground">
          {fmtTime(row.created_at)} · {row.session_ids.length} 个会话 · {row.findings?.length ?? 0} 条建议
        </span>
      </span>
    </summary>
    <div className="mt-2 space-y-2 px-1">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 break-all text-xs text-muted-foreground">
        {row.ma_session_id && <span>MA Session　<code className="select-all">{row.ma_session_id}</code></span>}
        {row.active_review && <span>复核 Session　<code className="select-all">{row.active_review}</code></span>}
        <span>任务 ID　<code className="select-all">{row.job_id}</code></span>
      </div>
      {row.model_id && <p className="break-all text-xs text-muted-foreground">研究模型　{row.model_id}</p>}
      {row.goal && <p className="whitespace-pre-wrap break-words"><strong>目标与验收标准</strong>　{row.goal}</p>}
      {pending.has(row.status) && <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="outline" size="sm" disabled={stop.sending || row.stopping}
          onClick={() => void stop.submit({ stop_job_id: row.job_id })}>
          {stop.sending || row.stopping ? "正在停止…" : "停止研究"}
        </Button>
        {stop.error && <span role="alert" className="text-destructive">{stop.error}</span>}
      </div>}
      {row.decision && <p className="break-words"><strong>研究结论</strong>　{row.decision}</p>}
      {row.diagnosis && <p className="break-words"><strong>问题诊断</strong>　{row.diagnosis}</p>}
      {!!row.questions?.length && <div className="space-y-2">
        {row.questions.map((q, i) => <div key={i} className="space-y-1 rounded-md bg-muted/40 p-3">
          <p><strong>{i + 1}. {q.question}</strong>　<span className="text-xs text-muted-foreground">
            {q.rounds} 轮 · {q.accepted} 条通过复核{q.selected != null && <> · 选用 {q.selected} 条</>}</span></p>
          {q.deferred && <p>暂缓理由　{q.deferred}</p>}
          <p>验收　{q.acceptance}</p>
          <p>另一种解释　{q.alternative}</p>
          {!!q.review_sessions?.length && <details className="break-all text-xs text-muted-foreground">
            <summary className="cursor-pointer">复核记录 · {q.review_sessions.length} 个 Session</summary>
            {q.review_sessions.map(id => <code key={id} className="mt-1 block select-all">{id}</code>)}
          </details>}
          {q.assessment && <p>补查判断　{q.assessment}</p>}
          {q.gap && <p className="text-muted-foreground">待核实　{q.gap}</p>}
        </div>)}
      </div>}
      {row.reason && <p className="break-words">{row.reason}</p>}
      {!!tools.length && <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>云端工具</span>
        {tools.map(tool => <code key={tool} className="max-w-full break-all rounded-md bg-muted px-2 py-1">{tool}</code>)}
      </div>}
      <div className="flex flex-wrap gap-2 text-xs">
        {row.session_ids.map((id, index) => <a key={id} href={sessionLink(id)} target="_blank" rel="noopener noreferrer"
          className="text-accent underline underline-offset-2" title={id}>原会话 {index + 1}</a>)}
      </div>
      <ResearchFindings rows={row.findings} inline cloud={!!row.ma_session_id} />
      {complete && <div className="flex flex-wrap items-start gap-2 pt-2">
        {(!!row.findings?.length || !!row.questions?.length) && <Button type="button" size="sm" variant="outline"
          onClick={() => exportReport(row)}>导出本版 TXT</Button>}
        {(row.candidate_id || (latest && row.can_stage)) && <ResearchCandidate key={props.revision}
          job={row.job_id} revision={props.revision} candidate={row.candidate_id}
          enabled={enabled && !props.disabled} refresh={props.onCreated} />}
        {resume && <ContinueResearch row={row} {...props} />}
      </div>}
    </div>
  </details>;
}

function ManualResearch({ revision, disabled, onCreated, deep }: SubmitProps & { deep: boolean }) {
  const { submit, sending, error } = useResearchSubmission(onCreated);
  const [sessions, setSessions] = useState("");
  const [target, setTarget] = useState("");
  const [browse, setBrowse] = useState(false);
  const ids = [...new Set(sessions.split(/[\s,，]+/).filter(Boolean))];
  const valid = ids.length > 0 && (deep || ids.length <= 10);

  async function start() {
    if (disabled || !valid || sending) return;
    if (await submit({ revision, session_ids: ids, ...(target.trim() ? { target_skill: target.trim() } : {}) })) {
      setSessions(""); setBrowse(false);
    }
  }

  return <form onSubmit={event => { event.preventDefault(); void start(); }} className="space-y-2 text-sm">
    <p className="text-xs leading-relaxed text-muted-foreground">
      选择同一连接下的{deep ? "" : " 1–10 个"}历史会话，提交至方舟 MA。研究可能计费。指定目标 Skill 后，可从报告预览修改并生成候选。
    </p>
    <fieldset disabled={sending || disabled} className="min-w-0 space-y-3">
      <div className="grid items-end gap-3 md:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_auto]">
        <label className="block space-y-1">
          <span>会话归档 ID</span>
          <Textarea rows={2} aria-label="研究会话归档 ID" className="min-h-12 font-mono text-xs" value={sessions}
            onChange={event => setSessions(event.target.value)} placeholder="每行一个 ID，也可用逗号分隔" />
        </label>
        <label className="block space-y-1">
          <span>目标 Skill（可选）</span>
          <Input value={target} onChange={event => setTarget(event.target.value)} placeholder="输入 Skill 名称" />
        </label>
        <Button disabled={!valid} type="submit">{sending ? "提交中…" : "开始研究"}</Button>
      </div>
      <div className="flex items-center gap-3">
        <Button type="button" size="sm" variant="outline" aria-expanded={browse} onClick={() => setBrowse(value => !value)}>
          {browse ? "收起归档" : "浏览历史归档"}
        </Button>
        {!deep && ids.length > 10 && <p role="alert" className="text-xs text-destructive">一次最多研究 10 个独立会话。</p>}
      </div>
      {browse && <HistoricalExperienceSources selected={ids} onToggle={id => {
        const next = ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id];
        setSessions(next.join("\n"));
      }} />}
    </fieldset>
    {disabled && <p role="status" className="text-xs text-muted-foreground">请先保存研究设置。</p>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </form>;
}

export default function ResearchReports({ revision, enabled, dirty, deep = false }: {
  revision: number; enabled: boolean; dirty: boolean; deep?: boolean;
}) {
  const [viewHistory, setViewHistory] = useState(false);
  const [reports, setReports] = useState<Report[]>();
  const [request, setRequest] = useState(0);
  const [error, setError] = useState("");
  const [job, setJob] = useState("");
  const active = enabled || viewHistory;

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let waiting = 0;
    async function refresh() {
      try {
        const data = await api<{ reports: Report[] }>(endpoint + "?limit=20", { signal: controller.signal });
        if (controller.signal.aborted) return;
        setError("");
        setReports(data.reports);
        const awaitingReport = job && !data.reports.some(row => row.job_id === job) && waiting++ < 4;
        if (awaitingReport || data.reports.some(row => pending.has(row.status))) timer = setTimeout(refresh, 5000);
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : "读取研究报告失败。");
      }
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [active, job, request, revision]);

  const current = reports?.find(row => row.job_id === job);
  const onCreated = (id: string) => { setJob(id); setRequest(n => n + 1); };
  return <Panel title="研究报告" extra={<div className="flex gap-1">
    {active && <Button type="button" variant="ghost" size="sm" onClick={() => setRequest(n => n + 1)}>刷新报告</Button>}
    {!enabled && <Button type="button" variant="outline" size="sm" aria-expanded={viewHistory}
      onClick={() => setViewHistory(value => !value)}>{viewHistory ? "收起记录" : "查看历史记录"}</Button>}
  </div>}>
    {active && <div className="space-y-3 px-4 py-3">
      {enabled && <ManualResearch deep={deep} revision={revision} disabled={dirty} onCreated={onCreated} />}
      {job && <p role="status" className="break-all text-xs">
        本次研究{current ? statuses[current.status]?.[0] ?? current.status : "已提交"} · {job}
      </p>}
      {error ? <p role="alert" className="text-sm text-destructive">{error}</p>
        : reports === undefined ? <p role="status" className="text-xs text-muted-foreground">正在读取报告…</p>
        : reports.length === 0 ? <p className="text-xs text-muted-foreground">暂无研究记录。</p>
        : <section aria-label="最近研究记录" className="divide-y border-t">
          {reports.map(row => {
            const latest = !reports.some(other => other.job_id !== row.job_id &&
              ((row.root_job_id && row.root_job_id === other.root_job_id) ||
                (row.ma_session_id && row.ma_session_id === other.ma_session_id)) &&
              ((other.version ?? 0) > (row.version ?? 0) || pending.has(other.status)));
            return <ReportRow key={row.job_id} row={row} latest={latest}
              enabled={enabled} revision={revision} disabled={dirty} onCreated={onCreated} />;
          })}
        </section>}
    </div>}
  </Panel>;
}
