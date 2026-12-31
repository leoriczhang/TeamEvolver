// @vitest-environment jsdom

import { api } from "@/api/client";
import AuditView from "@/features/skills/AuditView";
import "@testing-library/jest-dom/vitest";
import { act,cleanup,fireEvent,render,screen } from "@testing-library/react";
import { afterEach,beforeEach,describe,expect,it,vi } from "vitest";

vi.mock("@/api/client", () => ({ api: vi.fn(), getActiveTenantId: () => "test" }));
const mockedApi = vi.mocked(api);

const completedCycle = {
  command_id: "evolve:audit-zero-candidates",
  created_at: "2026-10-22T09:01:51Z",
  finished_at: "2026-10-22T09:01:52Z",
  result: {
    status: "completed",
    sessions: 9,
    evolutions: [
      {
        skill_name: "knowledge-15001", action: "skip",
        rationale: "insufficient distinct users for team evidence", session_ids: ["session-one", "session-two"],
        evidence_counts: { sessions: 2, users: 1, min_sessions: 2, min_users: 2 },
      },
      {
        skill_name: "knowledge-15002", action: "skip",
        rationale: "insufficient distinct Sessions for team evidence", session_ids: ["session-three"],
      },
    ],
    candidates_queued: 0,
  },
};

function expectStat(label: string, value: number) {
  expect(screen.getByLabelText("进化记录统计")).toHaveTextContent(
    label === "任务" ? `${value} 条任务` : `${label} ${value}`,
  );
}

function expandTask() {
  fireEvent.click(screen.getByRole("button", {expanded: false}));
}

describe("AuditView", () => {
  beforeEach(() => { mockedApi.mockReset(); });
  afterEach(() => { cleanup(); vi.useRealTimers(); });

  it("shows completed zero-candidate results and the evidence gate that skipped each Skill group", async () => {
    mockedApi.mockResolvedValue({ reachable: true, cycles: [completedCycle] });
    render(<AuditView active />);

    expect(await screen.findByText(/knowledge-15001/)).toBeVisible();
    expect(screen.queryByText(completedCycle.command_id)).toBeNull();
    expandTask();
    expect(screen.getByText("knowledge-15002")).toBeVisible();
    expect(screen.getByText(completedCycle.command_id, { exact: false })).toBeVisible();
    expect(document.body).toHaveTextContent(new Date(completedCycle.created_at).toLocaleString("zh-CN", { hour12: false }));
    expect(document.body).toHaveTextContent(new Date(completedCycle.finished_at).toLocaleString("zh-CN", { hour12: false }));
    expectStat("任务", 1);
    expectStat("涉及会话", 9);
    expectStat("生成候选", 0);
    expect(screen.getByText(/9 会话 \/ 2 技能组/)).toBeVisible();
    expect(screen.getAllByText("跳过", { exact: true })).toHaveLength(2);
    expect(screen.getByText("不同用户数不足")).toBeVisible();
    expect(screen.getByText(/独立会话 2 \/ 最少 2.*不同用户 1 \/ 最少 2/)).toBeVisible();
    expect(screen.getByText("独立会话数不足")).toBeVisible();
    expect(screen.queryByText(/planner 判断当前 Skill 无需优化/)).not.toBeInTheDocument();
  });

  it("saves only the two edited thresholds with the current tenant revision", async () => {
    const settings = { revision: 7, evolve: { min_group_sessions: 2, min_group_users: 2 }, validation: {} };
    mockedApi.mockImplementation((path, options) => {
      if (path.startsWith("/history?")) return Promise.resolve({ cycles: [completedCycle] });
      if (options?.method === "PUT") {
        return Promise.resolve({ ...settings, revision: 8, evolve: { min_group_sessions: 3, min_group_users: 1 } });
      }
      return Promise.resolve(settings);
    });
    render(<AuditView active canManage />);
    expect(screen.queryByRole("spinbutton")).toBeNull();
    fireEvent.click(screen.getByRole("button", {name:"证据门槛"}));
    const sessions = await screen.findByRole("spinbutton", { name: "最少独立会话数" });
    const users = screen.getByRole("spinbutton", { name: "最少不同用户数" });
    const save = screen.getByRole("button", { name: "保存门槛" });
    fireEvent.change(sessions, { target: { value: "0" } });
    expect(save).toBeDisabled();
    fireEvent.change(sessions, { target: { value: "3" } });
    fireEvent.change(users, { target: { value: "1" } });
    fireEvent.click(save);
    expect(await screen.findByText(/门槛已保存/)).toBeVisible();
    const request = mockedApi.mock.calls.find(([, options]) => options?.method === "PUT");
    expect(request?.[0]).toBe("/api/skill-evolution/settings");
    expect(JSON.parse(String(request?.[1]?.body))).toEqual({
      revision: 7, evolve: { min_group_sessions: 3, min_group_users: 1 },
    });
    fireEvent.click(screen.getByText("已跳过"));
    expect(screen.getByText(/独立会话 2 \/ 最少 2.*不同用户 1 \/ 最少 2/)).toBeVisible();
  });

  it("shows the created candidate and its identifier from the nested execution result", async () => {
    mockedApi.mockResolvedValue({
      reachable: true,
      cycles: [{
        ...completedCycle,
        command_id: "evolve:audit-candidate-created",
        result: {
          status: "completed", sessions: 4, candidates_queued: 1,
          evolutions: [{
            skill_name: "knowledge-15001", action: "candidate_created", candidate_id: "candidate-15001-r2",
            candidate_revision: 2, rationale: "Clarify the brand positioning example.",
            session_ids: ["session-one", "session-two", "session-three", "session-four"],
          }],
        },
      }],
    });
    render(<AuditView active />);

    expect(await screen.findByText(/knowledge-15001/)).toBeVisible();
    expectStat("涉及会话", 4);
    expectStat("生成候选", 1);
    expect(screen.getByText(/4 会话 \/ 1 技能组/)).toBeVisible();
    expect(screen.getByRole("link", {name: "查看候选 r2"})).toHaveAttribute(
      "href", "?view=candidates&candidate=candidate-15001-r2&tenant=test");
    expandTask();
    expect(screen.getByText("Clarify the brand positioning example.")).toBeVisible();
    expect(screen.queryByText("无变更", { exact: true })).not.toBeInTheDocument();
  });

  it("keeps historical flat audit records readable", async () => {
    mockedApi.mockResolvedValue({
      cycles: [{
        timestamp: "2026-10-20T01:02:03Z", sessions: 3, skill_groups: 1, actions: 1,
        uploaded_skills: 1, candidates_queued: 0, session_ids: ["legacy-session"],
        evolutions: [{ skill_name: "legacy-skill", action: "update", uploaded: true, reason: "Legacy audit evidence." }],
      }],
    });
    render(<AuditView active />);

    expect(await screen.findByText(/legacy-skill/)).toBeVisible();
    expandTask();
    expectStat("任务", 1);
    expectStat("涉及会话", 3);
    expectStat("上传技能", 1);
    expectStat("生成候选", 0);
    fireEvent.click(screen.getByText("来源会话（1）"));
    expect(screen.getByText("legacy-session")).toBeVisible();
    expect(screen.getByText("Legacy audit evidence.")).toBeVisible();
  });

  it("does not count bootstrap or model-test command records as evolution cycles", async () => {
    mockedApi.mockResolvedValue({
      reachable: true,
      cycles: [
        { ...completedCycle, command_id: "ov-bootstrap:directory-check", result: { status: "completed", sessions: 500 } },
        { ...completedCycle, command_id: "model-test:connection-check", result: { status: "completed", candidates_queued: 500 } },
        completedCycle,
      ],
    });
    render(<AuditView active />);

    expect(await screen.findByText(/knowledge-15001/)).toBeVisible();
    expectStat("任务", 1);
    expectStat("涉及会话", 9);
    expectStat("生成候选", 0);
    expect(screen.queryByText(/ov-bootstrap:directory-check/)).not.toBeInTheDocument();
    expect(screen.queryByText(/model-test:connection-check/)).not.toBeInTheDocument();
  });

  it("distinguishes skipped merges, staged candidates and dependency checks and filters their reasons", async () => {
    const onLogs = vi.fn();
    mockedApi.mockResolvedValue({ cycles: [
      { command_id: "routing:auto:one", result: { status: "no_merge", target: "delivery",
        reason: "文档编辑仍需独立入口", sources: ["writing", "slides"] } },
      { command_id: "routing:new", result: { status: "candidate", candidate_id: "review-1" } },
      { command_id: "routing:peers:two", result: { status: "partial", peers: [
        { name: "first", status: "staged", candidate_id: "review-2", revision: 3 },
        { name: "second", status: "compatible_draft", candidate_id: "review-3", revision: 2 },
        { name: "docs", status: "blocked", reason: "与其他变更冲突" },
      ] } },
    ] });
    render(<AuditView active onOpenTaskLogs={onLogs} />);
    expect(await screen.findByText("自动归并")).toBeVisible();
    expect(screen.getByText("未归并")).toBeVisible();
    expect(screen.getByText("文档编辑仍需独立入口")).toBeVisible();
    expect(screen.getByText("生成 1 个归并候选")).toBeVisible();
    expect(screen.getByText("部分完成")).toBeVisible();
    expect(screen.getByText("检查 3 个技能 · 生成 1 个联动候选 · 1 个受阻")).toBeVisible();
    expectStat("生成候选", 2);
    expect(screen.queryByText(/未生成候选|0 会话/)).toBeNull();
    fireEvent.change(screen.getByLabelText("执行状态"), {target: {value: "attention"}});
    expect(screen.queryByText("自动归并")).toBeNull();
    fireEvent.click(screen.getByText("查执行日志"));
    expect(onLogs).toHaveBeenCalledWith("routing:peers:two");
    expandTask();
    expect(screen.getByText("已有兼容候选")).toBeVisible();
    expect(screen.getByRole("link", {name: "查看候选 r2"})).toHaveAttribute("href", "?view=candidates&candidate=review-3&tenant=test");
    fireEvent.click(screen.getByText("清空筛选"));
    fireEvent.change(screen.getByLabelText("任务类型"), {target: {value: "merge"}});
    expectStat("任务", 2);
    fireEvent.change(screen.getByRole("searchbox"), {target: {value: "独立入口"}});
    expectStat("任务", 1);
    expect(screen.getByText("自动归并")).toBeVisible();
    expect(mockedApi).toHaveBeenCalledTimes(1);
  });

  it("retains exact server session filtering and marks empty responses as pending", async () => {
    mockedApi.mockImplementation(path => path.startsWith("/history?")
      ? Promise.resolve({cycles: [{command_id:"evolve:retry:1", result:{}}]})
      : Promise.resolve({status:"running"}));
    render(<AuditView active />);
    expect(await screen.findByText("进化重试")).toBeVisible();
    expect(screen.getByText("运行中")).toBeVisible();
    expect(screen.queryByText("未生成候选")).toBeNull();
    fireEvent.change(screen.getByLabelText("搜索范围"), {target:{value:"session"}});
    fireEvent.change(screen.getByRole("searchbox"), {target:{value:" a/b "}});
    fireEvent.click(screen.getByRole("button", {name:"查询"}));
    expect(await screen.findByText("运行中")).toBeVisible();
    expect(mockedApi).toHaveBeenCalledWith("/history?limit=50&session_id=a%2Fb");
  });

  it("does not confuse a failed history request with empty results", async () => {
    mockedApi.mockRejectedValueOnce(new Error("服务不可用")).mockResolvedValue({cycles: []});
    render(<AuditView active />);
    expect(await screen.findByRole("alert")).toHaveTextContent("服务不可用");
    expect(screen.queryByText("暂无进化记录")).toBeNull();
    fireEvent.click(screen.getByText("刷新"));
    expect(await screen.findByText("暂无进化记录")).toBeVisible();
  });

  it("refreshes a running task until the persisted result arrives and then stops polling", async () => {
    vi.useFakeTimers();
    let historyReads = 0;
    mockedApi.mockImplementation(path => {
      if (path.startsWith("/history?")) {
        historyReads++;
        return Promise.resolve({
          reachable: true,
          cycles: [historyReads === 1 ? { ...completedCycle, result: null, finished_at: null } : completedCycle],
        });
      }
      return Promise.resolve({ status: "running" });
    });
    render(<AuditView active />);
    await act(async () => {});

    expect(screen.getByText("运行中", { exact: true })).toBeVisible();
    expect(screen.getByText(/结果尚未生成/)).toBeVisible();
    expect(screen.queryByText(/已完成 ·/)).not.toBeInTheDocument();
    expect(mockedApi).toHaveBeenCalledWith("/api/jobs/evolve%3Aaudit-zero-candidates");
    expect(historyReads).toBe(1);

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(screen.getByText("2 个分组全部跳过")).toBeVisible();
    expect(screen.getByText(/knowledge-15001/)).toBeVisible();
    expectStat("涉及会话", 9);
    expectStat("生成候选", 0);
    expect(historyReads).toBe(2);

    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(historyReads).toBe(2);
    expect(mockedApi.mock.calls.filter(([path]) => path.startsWith("/api/jobs/"))).toHaveLength(1);
  });

  it("waits for a slow poll without overlapping requests or discarding the completed result", async () => {
    vi.useFakeTimers();
    let historyReads = 0;
    let finishPoll!: (value: { cycles: typeof completedCycle[] }) => void;
    mockedApi.mockImplementation(path => {
      if (!path.startsWith("/history?")) return Promise.resolve({ status: "running" });
      historyReads++;
      if (historyReads === 1) {
        return Promise.resolve({ cycles: [{ ...completedCycle, result: null, finished_at: null }] });
      }
      return new Promise(resolve => { finishPoll = resolve; });
    });
    render(<AuditView active />);
    await act(async () => {});
    expect(screen.getByText("运行中", { exact: true })).toBeVisible();

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(historyReads).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(historyReads).toBe(2);

    await act(async () => { finishPoll({ cycles: [completedCycle] }); });
    expect(screen.getByText("2 个分组全部跳过")).toBeVisible();
    expectStat("涉及会话", 9);
    expandTask();
    expect(screen.getByText("不同用户数不足")).toBeVisible();
    expect(screen.getByText("独立会话数不足")).toBeVisible();

    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(historyReads).toBe(2);
  });

  it.each<[string, string, boolean]>([
    ["queued", "排队中", true],
    ["retry_wait", "等待重试", true],
    ["failed", "失败", false],
    ["cancelled", "已取消", false],
  ])("shows %s task status and errors without claiming the task completed", async (status, label, shouldPoll) => {
    vi.useFakeTimers();
    mockedApi.mockImplementation(path => path.startsWith("/history?")
      ? Promise.resolve({ cycles: [{ ...completedCycle, result: null, finished_at: null }] })
      : Promise.resolve({ status, error_code: "UPSTREAM_UNAVAILABLE" }));
    render(<AuditView active />);
    await act(async () => {});

    expect(screen.getByText(label, { exact: true })).toBeVisible();
    expect(screen.getByText(/任务错误 · UPSTREAM_UNAVAILABLE/)).toBeVisible();
    expect(screen.queryByText(/已完成 ·/)).not.toBeInTheDocument();
    expect(screen.queryByText(/0 会话 \/ 0 技能组/)).not.toBeInTheDocument();

    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(mockedApi.mock.calls.filter(([path]) => path.startsWith("/history?")))
      .toHaveLength(shouldPoll ? 2 : 1);
  });

  it("shows an unknown state when the job status cannot be loaded", async () => {
    mockedApi.mockImplementation(path => path.startsWith("/history?")
      ? Promise.resolve({ cycles: [{ ...completedCycle, result: null, finished_at: null }] })
      : Promise.reject(new Error("status endpoint unavailable")));
    render(<AuditView active />);

    expect(await screen.findByText("状态待确认", { exact: true })).toBeVisible();
    expandTask();
    expect(screen.getByText(completedCycle.command_id, { exact: false })).toBeVisible();
    expect(screen.queryByText("运行中", { exact: true })).not.toBeInTheDocument();
    expect(screen.queryByText(/已完成 ·/)).not.toBeInTheDocument();
  });

  it("does not load while inactive and refreshes when the audit tab is activated again", async () => {
    mockedApi.mockResolvedValue({ cycles: [completedCycle] });
    const view = render(<AuditView active={false} />);
    expect(mockedApi).not.toHaveBeenCalled();

    view.rerender(<AuditView active />);
    expect(await screen.findByText(/knowledge-15001/)).toBeVisible();
    expect(mockedApi).toHaveBeenCalledTimes(1);

    view.rerender(<AuditView active={false} />);
    expect(mockedApi).toHaveBeenCalledTimes(1);
    mockedApi.mockResolvedValue({ cycles: [{ ...completedCycle, result: { ...completedCycle.result, sessions: 12 } }] });
    view.rerender(<AuditView active />);
    expect(await screen.findByText(/12 会话 \/ 2 技能组/)).toBeVisible();
    expectStat("涉及会话", 12);
    expect(mockedApi).toHaveBeenCalledTimes(2);
  });
});
