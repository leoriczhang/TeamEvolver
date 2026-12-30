import { useEffect, useRef, useState } from "react";
import { ArrowRight, Beaker, ChevronLeft, ChevronRight, GitMerge, Layers, Microscope, Sparkles } from "lucide-react";
import { api } from "@/api/client";
import { auditReason } from "@/features/skills/evolutionAudit";
import type { Navigate } from "@/consoleNavigation";
import { addDays, beijingDay } from "@/features/skills/calendarEvents";
import { HistoricalTaskDrawer, jobState, taskTitle, type Job } from "@/features/skills/dashboard/RunningTasks";

type Jobs = { jobs: Job[]; has_more: boolean };
const filters = { all: "全部", active: "活跃", issue: "需关注" };
const stamp = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai", hour12: false,
});
function time(value?: string) {
  return value && Number.isFinite(Date.parse(value)) ? stamp.format(new Date(value)) : "时间未知";
}
const isActive = (job: Job) => ["running", "queued", "retry_wait", "waiting_external", "reconciling"].includes(job.status);
const needsAttention = (job: Job) => job.status === "failed" || (job.status === "succeeded" &&
  ["failed", "partial", "blocked", "baseline_unavailable", "skill_unavailable"].includes(job.outcome ?? ""));
const size = 7;

function TaskOutcome({ job }: { job: Job }) {
  const [reason, setReason] = useState<string>();
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api<{ result?: { reason?: string } }>(`/api/skill-evolution/jobs/${encodeURIComponent(job.job_id)}/result`, { signal })
      .then(data => {
        if (!signal.aborted) setReason(typeof data.result?.reason === "string" ? auditReason(data.result.reason) : "");
      })
      .catch(() => { if (!signal.aborted) setReason(""); });
    return () => controller.abort();
  }, [job.job_id]);
  if (!reason && !needsAttention(job)) return null;
  return <div className="running-notice [overflow-wrap:anywhere]">
    <strong className="text-foreground">{jobState(job)[0]}</strong>
    <p className="mt-1">{reason ?? "正在读取任务结果…"}</p>
    {reason === "" && <p>没有记录具体原因，可查看执行日志中的错误和重试记录。</p>}
  </div>;
}

export default function TaskActivity({ activeView, refresh, navigate, onOpenTaskLogs }: {
  activeView: boolean; refresh: number; navigate: Navigate; onOpenTaskLogs?: (id: string) => void;
}) {
  const [active, setActive] = useState<Jobs>();
  const [history, setHistory] = useState<Jobs>();
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<keyof typeof filters>("all");
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<Job | null>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (!activeView) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout>;
    async function update() {
      const end = beijingDay(new Date());
      const [current, recent] = await Promise.allSettled([
        api<Jobs>("/api/jobs/active?limit=50", { signal }),
        api<Jobs>(`/api/jobs/history?start=${addDays(end, -6)}&end=${end}&limit=100`, { signal }),
      ]);
      if (signal.aborted) return;
      const missing: string[] = [];
      if (current.status === "fulfilled" && Array.isArray(current.value?.jobs)) setActive(current.value);
      else missing.push("活跃任务");
      if (recent.status === "fulfilled" && Array.isArray(recent.value?.jobs)) setHistory(recent.value);
      else missing.push("最近记录");
      setError(missing.length ? missing.join("和") + "未能更新，30 秒后自动重试。" : "");
      timer = setTimeout(update, 30_000);
    }
    void update();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [refresh, activeView]);

  const byId = new Map((active?.jobs ?? []).map(job => [job.job_id, job]));
  for (const job of history?.jobs ?? []) {
    const live = byId.get(job.job_id);
    byId.set(job.job_id, live && isActive(job) ? { ...job, ...live } : job);
  }
  const jobs = [...byId.values()];
  const groups = { all: jobs, active: jobs.filter(isActive), issue: jobs.filter(needsAttention) };
  const list = groups[filter];
  const pages = Math.max(1, Math.ceil(list.length / size));
  const index = Math.min(page, pages - 1);
  const loading = !error && (!active || !history);
  return <section className="ops-panel ops-activity" aria-label="任务动态">
    <header><h2>任务动态</h2>
      <button className="ops-link" onClick={() => navigate("evolution-calendar")}>进化日历 <ArrowRight size={13}/></button>
    </header>
    <div className="ops-filters" role="group" aria-label="筛选任务">
      {(Object.keys(filters) as (keyof typeof filters)[]).map(key =>
        <button key={key} aria-pressed={filter === key} onClick={() => { setFilter(key); setPage(0); }}>
          {filters[key]} {!loading && !error && <b data-alert={key === "issue" && !!groups.issue.length}>
            {groups[key].length}{active?.has_more && key !== "issue" ? "+" : ""}
          </b>}
        </button>)}
    </div>
    {error && <p className="ops-warning" role="alert">{error}</p>}
    {list.length ? <ul className="ops-jobs">
      {list.slice(index * size, (index + 1) * size).map(job => {
        const [label, tone] = jobState(job);
        const Icon = job.category === "experience" ? Sparkles : job.category === "replay" ? Beaker
          : job.job_id.startsWith("routing:") ? GitMerge : job.job_id.startsWith("research:") ? Microscope : Layers;
        const title = taskTitle(job);
        return <li key={job.job_id}>
          <button type="button" className="ops-job" title="查看任务过程" onClick={e => {
            opener.current = e.currentTarget;
            setSelected(job);
          }}>
            <span className="ops-job-icon"><Icon size={16} aria-hidden /></span>
            <span className="ops-job-name"><strong>{title}</strong>
              {job.subject && <small>{job.subject}</small>}
            </span>
            <span className="ops-state" data-tone={tone}>{label}</span>
            <time dateTime={job.created_at}>{time(job.created_at)}</time>
            <ChevronRight size={14} aria-hidden />
          </button>
          <button type="button" className="ops-link" aria-label={`查看${title}执行日志`}
            onClick={() => onOpenTaskLogs ? onOpenTaskLogs(job.job_id) : navigate("task-logs", { taskLogId: job.job_id })}>查日志</button>
        </li>;
      })}
    </ul> : <p className="ops-empty" role="status">{loading ? "正在读取任务…" : error ? "暂无可展示的记录。"
      : filter === "issue" ? "最近记录中没有失败、受阻或部分完成的任务。"
      : filter === "active" ? "暂无排队、执行或等待中的任务。" : "近 7 天没有任务记录。"}</p>}
    <footer>
      <span>活跃任务及近 7 天的进化、提炼和验证记录{history?.has_more ? "（最近 100 条）" : ""} · 北京时间</span>
      {pages > 1 && <div>
        <button aria-label="上一页任务" disabled={!index} onClick={() => setPage(index - 1)}><ChevronLeft size={15}/></button>
        {index + 1} / {pages}
        <button aria-label="下一页任务" disabled={index + 1 >= pages} onClick={() => setPage(index + 1)}><ChevronRight size={15}/></button>
      </div>}
    </footer>
    <HistoricalTaskDrawer job={selected} onClose={() => setSelected(null)} restoreFocus={() => opener.current?.focus()}>
      {selected && !isActive(selected) && selected.kind.startsWith("skill.") &&
        <TaskOutcome key={selected.job_id} job={selected} />}
    </HistoricalTaskDrawer>
  </section>;
}
