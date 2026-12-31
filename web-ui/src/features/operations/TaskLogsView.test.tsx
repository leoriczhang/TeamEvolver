// @vitest-environment jsdom
import { api } from "@/api/client";
import TaskLogsView from "@/features/operations/TaskLogsView";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

vi.mock("@/api/client", () => ({ api: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.mocked(api).mockReset();
  window.history.replaceState(null, "", "/");
});

it("distinguishes a local MA wait, an MA 429, model output, and legacy timeout uncertainty", async () => {
  const entry = { occurred_at: "2026-12-13T08:00:00Z", attempt: 1, level: "warning" };
  vi.mocked(api).mockResolvedValueOnce({ items: [
    { ...entry, id: "1", task_id: "local-ma", task_kind: "ma.collect", event: "worker.task_transition",
      details: { status: "retry_wait", reason: "defer", error_code: "ma_connection_busy" } },
    { ...entry, id: "2", task_id: "remote-ma", task_kind: "skill.validate", event: "ma.request_failed",
      details: { failure_origin: "ma_service", http_status: 429, reason: "rate_limited" } },
    { ...entry, id: "3", task_id: "model-output", task_kind: "skill.evolve", event: "model.output_invalid",
      details: { reason: "invalid_json" } },
    { ...entry, id: "4", task_id: "unknown-timeout", task_kind: "skill.evolve", event: "model.request_failed",
      details: { error_type: "TimeoutError" } },
    { ...entry, id: "5", task_id: "model-429", task_kind: "skill.validate", event: "model.request_failed",
      details: { failure_origin: "model_service", http_status: 429, reason: "rate_limited" } },
  ], next_cursor: null });
  render(<TaskLogsView />);
  await screen.findByText("local-ma");
  const row = (id: string) => within(screen.getByText(id).closest("summary")!);
  expect(row("local-ma").getByText("工程 · 本地等待")).toBeTruthy();
  expect(row("local-ma").getByText("等待同一 MA 连接上的其他任务（未发起 MA 请求）")).toBeTruthy();
  expect(row("local-ma").queryByText("警告")).toBeNull();
  expect(row("remote-ma").getByText("MA 服务")).toBeTruthy();
  expect(row("remote-ma").getByText("上游返回 HTTP 429（限流）")).toBeTruthy();
  expect(row("model-output").getByText("模型输出")).toBeTruthy();
  expect(row("unknown-timeout").getByText("来源待确认")).toBeTruthy();
  expect(row("model-429").getByText("模型服务")).toBeTruthy();
});

const started = {
  id: "1", occurred_at: "2026-12-13T08:00:00Z", attempt: 1, level: "info",
  task_id: "skill:delivery:abcdef123456789", task_kind: "skill.evolve",
  event: "worker.task_started", details: { ready_to_claim_ms: 1560 },
};
const lastRequest = () => new URL(vi.mocked(api).mock.calls.slice(-1)[0][0], window.location.href).searchParams;
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));

it("sorts this page by event time, suggests a next step and keeps raw IDs out of summaries", async () => {
  vi.mocked(api).mockResolvedValueOnce({ items: [
    started,
    { ...started, id: "2", occurred_at: "2026-12-13T08:03:00Z", level: "error",
      event: "model.output_invalid", details: { reason: "output_truncated", max_output_tokens: 4000 } },
  ] });
  render(<TaskLogsView />);
  await screen.findByText("本页 2 条");
  const summaries = document.querySelectorAll(".task-log-row > summary");
  expect(summaries[0].textContent).toContain("模型输出达到长度上限");
  expect(summaries[0].textContent).not.toContain(started.task_id);
  expect(summaries[1].textContent).toContain("领取前等待 1.6 秒");
  fireEvent.click(summaries[0]);
  const detail = within(summaries[0].parentElement!);
  expect(detail.getByText(/检查是否需要缩小单批输入/)).toBeTruthy();
  expect(detail.getByText(started.task_id)).toBeTruthy();
  fireEvent.click(detail.getByText("原始字段"));
  expect(detail.getByText(/"max_output_tokens": 4000/)).toBeTruthy();
});

it("links to retry history, restores the original filtered page and clears the deep link", async () => {
  const retry = "retry:#second";
  window.history.replaceState(null, "", "/?view=task-logs&tenant=team&task_log_id=initial");
  vi.mocked(api)
    .mockResolvedValueOnce({ items: [{ ...started, task_id: "initial" }], next_cursor: "9223372036854701232" })
    .mockResolvedValueOnce({ items: [{ ...started, task_id: "initial", level: "warning",
      event: "skill.evolution_partial", details: { retry_task_id: retry, group_count: 8, failed_group_count: 2 } }] })
    .mockResolvedValueOnce({ items: [{ ...started, task_id: retry }] })
    .mockResolvedValueOnce({ items: [] })
    .mockResolvedValueOnce({ items: [] });
  render(<TaskLogsView initialTaskId="initial" />);
  await screen.findByText("开始执行");
  click("下一页");
  fireEvent.click(await screen.findByText("8 组中有 2 组未完成"));
  expect(lastRequest().get("before_id")).toBe("9223372036854701232");
  click("查看重试");
  await screen.findByText("开始执行");
  expect(lastRequest().get("task_id")).toBe(retry);
  expect(lastRequest().get("days")).toBe("14");
  expect(lastRequest().has("before_id")).toBe(false);
  expect(new URLSearchParams(window.location.search).get("task_log_id")).toBe(retry);
  click("返回查询");
  await screen.findByText("本页 0 条");
  expect(lastRequest().get("before_id")).toBe("9223372036854701232");
  expect(lastRequest().get("task_id")).toBe("initial");
  click("清空筛选");
  await screen.findByText("查看最近 14 天");
  expect(lastRequest().toString()).toBe("days=1");
  expect(window.location.search).toBe("?view=task-logs&tenant=team");
});

it("shows a retry action on failure and never treats an old result as current", async () => {
  vi.mocked(api).mockResolvedValueOnce({ items: [started] }).mockRejectedValueOnce(new Error("暂时不可用"))
    .mockResolvedValueOnce({ items: [] });
  render(<TaskLogsView />);
  await screen.findByText("开始执行");
  fireEvent.change(screen.getByLabelText("级别"), { target: { value: "error" } });
  expect((await screen.findByRole("alert")).textContent).toContain("暂时不可用");
  expect(screen.queryByText("开始执行")).toBeNull();
  click("重新读取");
  await screen.findByText("本页 0 条");
  expect(lastRequest().get("level")).toBe("error");
});

it("keeps scheduled research deferral separate from failure, even with a new reason code", async () => {
  vi.mocked(api).mockResolvedValueOnce({ items: [
    { ...started, event: "worker.task_transition", details: { status: "retry_wait", reason: "defer",
      error_code: "ma_research_pending" } },
    { ...started, id: "2", event: "worker.task_transition", details: { status: "retry_wait", reason: "defer",
      error_code: "new_defer_reason" } },
    { ...started, id: "3", level: "error", event: "worker.task_transition",
      details: { status: "failed", reason: "retry", error_code: "retries_exhausted" } },
  ] });
  render(<TaskLogsView />);
  await screen.findByText("等待 MA 研究任务推进", { selector: "summary span" });
  expect(screen.getByText("自动延期，不消耗执行重试次数", { selector: "summary span" })).toBeTruthy();
  expect(screen.getByText("错误 1")).toBeTruthy();
  expect(screen.getByText("已用尽重试次数", { selector: "summary span" })).toBeTruthy();
});

it("keeps the selected task when opening its full history from an error-only search", async () => {
  const job = "routing:auto:123";
  const result = { items: [{ ...started, task_id: job }] };
  vi.mocked(api).mockResolvedValueOnce(result).mockResolvedValueOnce(result).mockResolvedValueOnce(result);
  render(<TaskLogsView initialTaskId={job} />);
  await screen.findByText("开始执行");
  fireEvent.change(screen.getByLabelText("级别"), { target: { value: "error" } });
  await screen.findByText("开始执行");
  click("查看该任务全部日志");
  await screen.findByText("开始执行");
  expect(screen.getByText("自动归并")).toBeTruthy();
  expect(lastRequest().get("task_id")).toBe(job);
  expect(lastRequest().get("days")).toBe("14");
  expect(lastRequest().has("level")).toBe(false);
});
