// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import IdentityAuditView from "./IdentityAuditView";

const api = vi.hoisted(() => vi.fn());
vi.mock("@/api/client", () => ({ api }));
afterEach(() => { cleanup(); api.mockReset(); });

const events = [
  { id: "audit-1", created_at: 1735689600, actor: "admin", tenant_id: "pdsa", action: "membership.update",
    details: { user_id: "member-1", role: "tenant_admin", status: "disabled" } },
  { id: "audit-2", created_at: 1735689599, actor: "assistant", tenant_id: "demo", action: "support.start",
    details: { reason: "排查同步异常", expires_at: 1735691400 } },
  { id: "audit-3", created_at: 1735689000, actor: "importer", tenant_id: "", action: "user.import",
    details: { changes: [{ id: "member-3", platform_role: "user", status: "active" }], removed: ["retired"] } },
];

it("summarizes permissions and exposes raw fields only inside an expanded event", async () => {
  api.mockResolvedValue({ events });
  render(<IdentityAuditView active />);
  expect(await screen.findByText("member-1 · 租户管理员 · 已停用")).toBeVisible();
  expect(screen.getByText("原因 · 排查同步异常")).toBeVisible();
  expect(screen.getByText("原定结束 · 2025-01-01 08:30:00")).toBeVisible();
  expect(screen.queryByText("原始字段")).toBeNull();
  fireEvent.click(screen.getByText("member-3 · 普通账号 · 正常"));
  expect(await screen.findByText("已删除账号 retired")).toBeVisible();
  expect(screen.getByText("audit-3")).toBeVisible();
  fireEvent.click(screen.getByText("原始字段"));
  expect(screen.getByText(/"platform_role"/)).toBeVisible();
});

it("filters the last 200 events, including affected accounts, and reloads on demand", async () => {
  api.mockResolvedValueOnce({ events }).mockResolvedValueOnce({ events: [] });
  render(<IdentityAuditView active />);
  await screen.findByText("匹配 3 条 · 最近 3 条记录");
  fireEvent.change(screen.getByLabelText("权限范围"), { target: { value: "pdsa" } });
  expect(screen.queryByText(/排查同步异常/)).toBeNull();
  fireEvent.click(screen.getByText("清除筛选"));
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "retired" } });
  expect(screen.getByText("匹配 1 条 · 最近 3 条记录")).toBeVisible();
  expect(screen.getByText(/member-3/)).toBeVisible();
  fireEvent.click(screen.getByText("刷新"));
  await waitFor(() => expect(api).toHaveBeenCalledTimes(2));
  expect(api).toHaveBeenCalledWith("/api/identity/audit?limit=200");
  expect(await screen.findByText("暂无权限变更记录")).toBeVisible();
});

it("does not request events while inactive and explains platform access", async () => {
  api.mockRejectedValue(new Error("PLATFORM_ADMIN_REQUIRED"));
  const { rerender } = render(<IdentityAuditView active={false} />);
  expect(api).not.toHaveBeenCalled();
  rerender(<IdentityAuditView active />);
  expect(await screen.findByRole("alert")).toHaveTextContent("仅平台超级管理员可查看权限审计");
});
