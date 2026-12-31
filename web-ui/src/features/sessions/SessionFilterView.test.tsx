// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import SessionFilterView from "./SessionFilterView";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/api/client", () => ({ api }));
vi.mock("@/features/skills/dashboard/SessionModal", () => ({
  default: ({sid, initialTab}: {sid: string; initialTab: string}) => <p>{sid} / {initialTab}</p>,
}));
afterEach(() => { cleanup(); api.mockReset(); });

const rows = [
  { session_id: "summary-1", title: "检查汇总数据", status: "archived", decision: "valuable",
    timestamp: "2025-01-01T00:01:02Z", user_alias: "submitter", num_turns: 3 },
  { session_id: "summary-2", title: "修改封面", status: "archived", decision: "skipped", analysis_state: "ready",
    batches: [{session_id: "batch-1", title: "修改第 2 页"}], judge: { overall_score: 0.65, rationale: "质量评分说明" } },
];
beforeEach(() => {
  api.mockImplementation(async (path: string) => {
    if (path === "/api/sessions/analysis") return { stats: { total: 2, decisions: { valuable: 1, skipped: 1 } } };
    if (path === "/api/sessions/summary-2") return {
      filter_audit: { decision: "task_only", confidence: 0.84, mode: "merged", reason: "只适用于当前文件" },
    };
    if (path.startsWith("/api/sessions/page?")) {
      const sessions = path.includes("decision=skipped") ? rows.slice(1) : rows;
      return { sessions, total: sessions.length };
    }
    throw new Error("Unexpected " + path);
  });
});

it("shows real storage decisions and fetches the detailed classification only on expansion", async () => {
  render(<SessionFilterView active />);
  expect(await screen.findByText("检查汇总数据")).toBeVisible();
  expect(screen.getByText("08:01:02")).toBeVisible();
  expect(screen.getByText("已跳过", {selector:"strong"})).toBeVisible();
  expect(api).not.toHaveBeenCalledWith("/api/sessions/summary-2");
  fireEvent.click(screen.getByText("修改封面"));
  expect(await screen.findByText("只适用于当前文件")).toBeVisible();
  expect(screen.getByText("仅当前任务 · 联合分析 · 置信度 84%")).toBeVisible();
  fireEvent.click(screen.getByText("查看分析过程"));
  expect(screen.getByText("summary-2 / process")).toBeVisible();
  fireEvent.click(screen.getByText("归档批次 · 1"));
  fireEvent.click(screen.getByText(/第 1 批/));
  expect(screen.getByText("batch-1 / detail")).toBeVisible();
});

it("filters complete conversations using the archived skipped decision and inclusive Beijing dates", async () => {
  render(<SessionFilterView active />);
  await screen.findByText("检查汇总数据");
  fireEvent.change(screen.getByRole("searchbox"), {target:{value:"封面"}});
  fireEvent.change(screen.getByLabelText("过滤结果"), {target:{value:"skipped"}});
  await waitFor(() => expect(screen.queryByText("检查汇总数据")).toBeNull());
  fireEvent.change(screen.getByLabelText("会话发生时间"), {target:{value:"custom"}});
  fireEvent.change(screen.getByLabelText("结束日期"), {target:{value:"2025-01-02"}});
  await waitFor(() => expect(api).toHaveBeenCalledWith(expect.stringContaining("end=2025-01-02")));
  const params = new URL(api.mock.calls[api.mock.calls.length - 1][0], "http://local").searchParams;
  expect(Object.fromEntries(params)).toMatchObject({
    grouped: "true", decision: "skipped", search: "封面", end: "2025-01-02T23:59:59.999999+08:00", offset: "0",
  });
  fireEvent.click(screen.getByText("清除筛选"));
  expect(await screen.findByText("检查汇总数据")).toBeVisible();
});

it("returns an accurate access error for members without tenant management", async () => {
  api.mockRejectedValue(new Error("TENANT_ADMIN_REQUIRED"));
  render(<SessionFilterView active />);
  expect(await screen.findByRole("alert")).toHaveTextContent("需要当前租户的管理员权限");
  expect(screen.queryByText("暂无匹配的会话")).toBeNull();
});
