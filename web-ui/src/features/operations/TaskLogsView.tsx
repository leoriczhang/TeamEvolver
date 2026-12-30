import { api } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { fmtTime } from "@/lib/format";
import { ArrowLeft, ChevronDown, Search } from "lucide-react";
import { useEffect, useState } from "react";
import { displayValue, fields, levels, presentLog, type Entry, type LogLevel } from "./taskLogPresentation";
import "./taskLogs.css";

type Filters = { taskId: string; level: LogLevel | ""; days: number };
type Page = { items: Entry[]; next_cursor: string | null };
const defaults = (taskId = ""): Filters => ({ taskId, level: "", days: taskId ? 14 : 1 });

function LogRow({ row, view, focused, onFocus }: {
  view: ReturnType<typeof presentLog>;
  row: Entry; focused: boolean; onFocus: (id: string) => void;
}) {
  const { task, title, origin, summary, level, advice } = view;
  const detail = row.details;
  const id = row.task_id;
  const retry = typeof detail.retry_task_id === "string" && detail.retry_task_id;
  const description = Object.entries(detail).filter(([key]) => key !== "retry_task_id");
  return <details className="task-log-row">
    <summary className="task-log-grid">
      <time dateTime={row.occurred_at}>{fmtTime(row.occurred_at)}</time>
      <span className={`task-log-level level-${level}`}>{levels[level]}</span>
      <span className="task-log-identity">
        <strong>{task}</strong>
        {focused ? <small>第 {row.attempt} 次执行</small> :
          <code title={id}>{id.length > 18 ? "…" + id.slice(-14) : id}</code>}
      </span>
      <span className="task-log-message">
        <strong>{title}</strong>
        {summary && <span>{summary}</span>}
      </span>
      <span className="task-log-origin">{origin || "—"}</span>
      <ChevronDown size={15} aria-hidden="true" />
    </summary>
    <div className="task-log-detail">
      {advice && <p><strong>建议</strong>{advice}</p>}
      <div className="task-log-actions">
        {(focused || id.length > 18) && <><span>任务 ID</span><code>{id}</code></>}
        <span>第 {row.attempt} 次执行</span>
        {!focused && <Button variant="link" size="sm" onClick={() => onFocus(id)}>只看此任务</Button>}
        {retry && <Button variant="link" size="sm" title={retry} onClick={() => onFocus(retry)}>查看重试</Button>}
      </div>
      {!!description.length && <dl>
        {description.map(([key, value]) => <div key={key}>
          <dt>{fields[key] ?? key}</dt>
          <dd>{key === "failure_origin" ? origin || value : displayValue(value)}</dd>
        </div>)}
      </dl>}
      <details className="task-log-raw">
        <summary>原始字段</summary>
        <pre>{JSON.stringify(row, null, 2)}</pre>
      </details>
    </div>
  </details>;
}

export default function TaskLogsView({ initialTaskId = "" }: { initialTaskId?: string }) {
  const [filters, setFilters] = useState(() => defaults(initialTaskId));
  const [query, setQuery] = useState(filters);
  const [cursors, setCursors] = useState<string[]>([]);
  const [previous, setPrevious] = useState<{ query: Filters; cursors: string[] }>();
  const [page, setPage] = useState<Page>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);

  function search(next: Filters, stack: string[] = []) {
    const updated = { ...next, taskId: next.taskId.trim() };
    setFilters(updated);
    setQuery(updated);
    setCursors(stack);
    setPrevious(undefined);
    const url = new URL(window.location.href);
    if (url.searchParams.get("view") === "task-logs" && updated.taskId !== query.taskId) {
      if (updated.taskId) url.searchParams.set("task_log_id", updated.taskId);
      else url.searchParams.delete("task_log_id");
      window.history.replaceState(window.history.state, "", url);
    }
  }

  function focusTask(taskId: string) {
    search(defaults(taskId));
    setPrevious({ query, cursors });
  }

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ days: String(query.days) });
    if (query.taskId) params.set("task_id", query.taskId);
    if (query.level) params.set("level", query.level);
    const cursor = cursors[cursors.length - 1];
    if (cursor) params.set("before_id", cursor);
    setBusy(true);
    setError("");
    setPage(undefined);
    api<Page>(`/api/operations/task-logs?${params}`, { signal: controller.signal })
      .then(data => { if (!controller.signal.aborted) setPage(data); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [query, cursors]);

  // Pagination follows backend insertion IDs. Sort only the current page by the time of the event.
  const rows = [...(page?.items ?? [])]
    .sort((a, b) => Date.parse(b.occurred_at) - Date.parse(a.occurred_at))
    .map(row => ({ row, view: presentLog(row) }));
  const errors = rows.filter(({ view }) => view.level === "error").length;
  const warnings = rows.filter(({ view }) => view.level === "warning").length;

  return <section aria-label="执行日志结果" className="task-logs">
    <form onSubmit={e => { e.preventDefault(); search(filters); }}>
      <Input type="search" aria-label="任务 ID" value={filters.taskId} placeholder="输入完整任务 ID" maxLength={512}
        onChange={e => setFilters({ ...filters, taskId: e.target.value })} />
      <select aria-label="级别" value={filters.level}
        onChange={e => search({ ...filters, level: e.target.value as Filters["level"] })}>
        <option value="">全部级别</option>
        {Object.entries(levels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select>
      <select aria-label="时间范围" value={filters.days}
        onChange={e => search({ ...filters, days: Number(e.target.value) })}>
        <option value={1}>最近 24 小时</option><option value={7}>最近 7 天</option><option value={14}>最近 14 天</option>
      </select>
      <Button type="submit" disabled={busy}><Search size={15} />查询日志</Button>
      <Button type="button" variant="ghost" onClick={() => search(defaults())}>清空筛选</Button>
    </form>
    <div className="task-log-meta">
      {previous && <Button size="sm" variant="link" onClick={() => search(previous.query, previous.cursors)}>
        <ArrowLeft size={14} />返回查询
      </Button>}
      {query.taskId && (query.level || query.days < 14) &&
        <Button size="sm" variant="link" onClick={() => focusTask(query.taskId)}>查看该任务全部日志</Button>}
      {page && <span aria-live="polite">本页 {rows.length} 条
        {!!errors && <b className="level-error">错误 {errors}</b>}
        {!!warnings && <b className="level-warning">警告 {warnings}</b>}
      </span>}
      <span>本地时间 · 本页最新在前 · 日志保留 14 天</span>
    </div>
    <div aria-busy={busy}>
      {busy ? <p role="status" className="task-log-empty">正在读取日志…</p>
        : error ? <div role="alert" className="task-log-empty text-destructive">读取日志失败，{error}
          <Button variant="link" onClick={() => setQuery({ ...query })}>重新读取</Button>
        </div>
        : !rows.length ? <div className="task-log-empty">当前条件下没有执行日志。
          {query.days < 14 ? <Button variant="link" onClick={() => search({ ...query, days: 14 })}>查看最近 14 天</Button>
            : <span>请核对任务 ID 和级别，或确认该任务是否在保留期内运行。</span>}
        </div>
        : <>
          <div className="task-log-grid task-log-head" aria-hidden="true">
            <span>发生时间</span><span>级别</span><span>任务</span><span>执行情况</span><span>异常来源</span>
          </div>
          {rows.map(({ row, view }) => <LogRow key={row.id} row={row} view={view}
            focused={!!query.taskId} onFocus={focusTask} />)}
        </>}
    </div>
    <div className="task-log-footer">
      <span>第 {cursors.length + 1} 页 · 仅当前租户，不含模型输入输出正文</span>
      <Button size="sm" variant="outline" disabled={busy || !cursors.length}
        onClick={() => setCursors(previous => previous.slice(0, -1))}>上一页</Button>
      <Button size="sm" variant="outline" disabled={busy || !!error || !page?.next_cursor}
        onClick={() => { if (page?.next_cursor) setCursors(previous => [...previous, page.next_cursor!]); }}>下一页</Button>
    </div>
  </section>;
}
