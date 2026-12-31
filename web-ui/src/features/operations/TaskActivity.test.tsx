// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import TaskActivity from "./TaskActivity";

vi.mock("@/api/client", () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.mocked(api).mockReset(); });

const job = { category: "skill", kind: "skill.evolve", attempt: 1, created_at: "2026-12-30T11:00:00Z" };
it("keeps one row per task and separates business failures from normal skips and retries", async () => {
  const navigate = vi.fn(), open = vi.fn();
  const running = { ...job, job_id: "evolve:auto:active", status: "running" };
  vi.mocked(api).mockImplementation(async path => ({ has_more: false, jobs: path.includes("active?") ? [running] : [
    running, { ...job, job_id: "research:auto:2", status: "succeeded", outcome: "failed" },
    { ...job, job_id: "routing:auto:3", status: "succeeded", outcome: "no_merge" },
    { ...job, job_id: "evolve:4", status: "retry_wait" },
    { ...job, job_id: "evolve:5", status: "succeeded", outcome: "partial" },
  ] }));
  render(<TaskActivity activeView refresh={0} navigate={navigate} onOpenTaskLogs={open} />);
  expect(await screen.findByRole("button", { name: "全部 5" })).toBeVisible();
  expect(screen.getByText("未归并")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "需关注 2" }));
  expect(screen.queryByText("未归并")).toBeNull();
  expect(screen.getByText("处理失败")).toBeVisible();
  expect(screen.getByText("部分完成")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "查看外部研究执行日志" }));
  expect(open).toHaveBeenCalledWith("research:auto:2");
  fireEvent.click(screen.getByRole("button", { name: "活跃 2" }));
  expect(screen.getByText("运行中")).toBeVisible();
  expect(screen.getByText("等待重试")).toBeVisible();
});

it("reports an unavailable queue without claiming zero active tasks", async () => {
  vi.mocked(api).mockRejectedValue(new Error("temporary outage"));
  render(<TaskActivity activeView refresh={0} navigate={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("未能更新");
  expect(screen.queryByText("近 7 天没有任务记录。")).toBeNull();
  expect(screen.queryByRole("button", { name: "活跃 0" })).toBeNull();
});
