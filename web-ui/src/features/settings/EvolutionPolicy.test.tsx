// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import EvolutionPolicy from "./EvolutionPolicy";
import { safeLink } from "@/features/skills/dashboard/ResearchFindings";
import { researchChanges, researchDefaults } from "./ResearchOptions";

vi.mock("@/api/client", () => ({ api: vi.fn() }));
vi.mock("@/features/skills/EvolutionBatch", () => ({ default: () => null }));
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.resetAllMocks(); });
const cloud = { research_api_key_configured: true, research_agent_id: "agent-lab", research_environment_id: "env-lab" };
const ark = { provider: "volcengine-managed-agents", display_name: "生产环境", ma_credential_configured: true,
  entry_agent_id: "agent-business", environment_id: "env-business", ma_base_url: "https://ark.cn-beijing.volces.com/api/v3" };

function mockServer(initial: Record<string, unknown> = {}) {
  const updates: unknown[] = [];
  const jobs: unknown[] = [];
  const current = { revision: 9, evolve: { ...initial }, validation: {} };
  vi.mocked(api).mockImplementation(async (path, options) => {
    if (path === "/api/ma/connections") return { connections: [
      { connection_id: "disabled", config: ark, enabled: false },
      { connection_id: "paused", config: ark, enabled: true, status: "paused" },
      { connection_id: "byteplus", config: { ...ark, provider: "byteplus-managed-agents" }, enabled: true },
      { connection_id: "gateway", config: { ...ark, ma_base_url: "https://example.org" }, enabled: true },
    ], next_after: "gateway" };
    if (path === "/api/ma/connections?after=gateway") return { connections: [
      { connection_id: "cn", config: ark, enabled: true },
    ] };
    if (path === "/api/skill-evolution/settings") {
      if (options?.method === "PUT") {
        const payload = JSON.parse(String(options.body));
        updates.push(payload);
        const { research_api_key: key, ...settings } = payload.evolve;
        if (key !== undefined) settings.research_api_key_configured = !!key;
        current.evolve = { ...current.evolve, ...settings };
        current.revision += 1;
      }
      return { ...current };
    }
    if (path === "/api/skill-evolution/research" && options?.method === "POST") {
      jobs.push(JSON.parse(String(options.body)));
      return { job_id: "study-1" };
    }
    if (path === "/api/skill-evolution/research?limit=20") {
      const finding = { title: "来源", procedure: "突出变化", limit: "限定演示场景", test: "比较首屏",
        methodology_id: "m1", retrieved_at: "2026-12-01", quote: "先呈现结果再解释", comparison: "参考页采用前后对照" };
      return { reports: [{
        job_id: "study-1", created_at: "2026-12-01", skill_name: "demo", session_ids: ["a"], status: "completed",
        ma_session_id: "sesn-mock", tool_names: ["web_search", "read"], version: 2,
        can_continue: true, root_job_id: "first",
        diagnosis: "展示次序不明确", decision: "先做对照",
        questions: [{ question: "怎样观察变化", acceptance: "用户复述差异", alternative: "字号太小",
          rounds: 2, accepted: 1, selected: 1, review_sessions: ["sesn-review"] }],
        findings: [{ ...finding, url: "https://example.org/slide", kind: "web",
          review: "有独立案例", counterexample: "没有对照输入", rationale: "便于复述变化",
          corroboration: { title: "第二个案例", url: "https://example.net/source", quote: "另一个案例的原文" } },
          { ...finding, url: "javascript:alert(1)", kind: "visual" }, { ...finding, url: "", kind: "attachment" }],
      }, {
        job_id: "first", created_at: "2026-11-30", skill_name: "demo", version: 1, session_ids: ["a"],
        status: "completed", root_job_id: "first", ma_session_id: "sesn-mock", can_continue: true, findings: [],
      }, {
        job_id: "more", created_at: "2026-11-30", skill_name: "other", session_ids: ["other"],
        status: "running", phase: "方舟正在检索", tool_names: ["fetch"], ma_session_id: "sesn-different", findings: [],
      }] };
    }
    if (path.startsWith("/api/sessions/page?")) {
      return { sessions: [{ session_id: "archive", title: "参考 Demo", ingested_at: "2026-12-01" }], has_more: false };
    }
    throw Error("Unexpected endpoint");
  });
  return { updates, jobs };
}

const check = (name: string) => screen.getByRole<HTMLInputElement>("checkbox", { name });
const saveButton = () => screen.getByRole<HTMLButtonElement>("button", { name: "保存运行策略" });
const input = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } });
async function save() {
  fireEvent.click(saveButton());
  await screen.findByText("已保存");
}

it("leaves research off until saved, then only submits the changed tenant flag", async () => {
  const { updates } = mockServer(cloud);
  render(<EvolutionPolicy />);
  const checkbox = await screen.findByRole<HTMLInputElement>("checkbox", { name: "深度研究" });
  expect(checkbox.checked).toBe(false);
  expect(screen.queryByText("研究方向")).toBeNull();
  expect(vi.mocked(api)).toHaveBeenCalledTimes(1);
  fireEvent.click(checkbox);
  expect(check("公开网页").checked).toBe(true);
  expect(check("会话参考链接").checked).toBe(false);
  expect(screen.queryByText("开始研究")).toBeNull();
  await save();
  expect(updates).toEqual([{ revision: 9, evolve: { research_enabled: true } }]);
  expect(screen.getByText("开始研究")).toBeTruthy();
  fireEvent.click(checkbox);
  await save();
  expect(updates[1]).toEqual({ revision: 10, evolve: { research_enabled: false } });
  expect(screen.queryByText("开始研究")).toBeNull();
  expect(screen.getByText("查看历史记录")).toBeTruthy();
});

it("supports goals and references without a separate visual setting", async () => {
  const { updates } = mockServer({ ...cloud, research_enabled: true });
  render(<EvolutionPolicy />);
  await screen.findByText("开始研究");
  for (const name of ["公开网页", "开源项目", "研究论文"]) fireEvent.click(check(name));
  expect(saveButton().disabled).toBe(true);
  fireEvent.click(check("会话参考链接"));
  expect(screen.queryByRole("checkbox", { name: "分析参考画面" })).toBeNull();
  expect(screen.queryByText(/TE 不上传归档附件原件/)).toBeNull();
  expect(screen.queryByText("研究方向")).toBeNull();
  fireEvent.click(screen.getByRole("radio", { name: /深入/ }));
  input("目标与验收标准", "https://example.org/demo");
  expect(saveButton().disabled).toBe(false);
  input("目标与验收标准", "  10 秒看懂价值，核对首屏。 ");
  input("研究模型", "ep-my-model");
  await save();
  expect(updates[0]).toEqual({ revision: 9, evolve: {
    research_sources: ["references"], research_goal: "10 秒看懂价值，核对首屏。", research_model_id: "ep-my-model",
    research_depth: "deep",
  } });
  fireEvent.click(check("会话参考链接"));
  fireEvent.click(check("研究论文"));
  input("目标与验收标准", "");
  await save();
  expect(updates[1]).toEqual({ revision: 10, evolve: {
    research_sources: ["papers"], research_goal: "",
  } });
});

it("keeps provider keys write-only and requires an explicit removal action", async () => {
  const { updates } = mockServer({ ...cloud, research_enabled: true, research_api_key_configured: true });
  render(<EvolutionPolicy />);
  const field = await screen.findByLabelText<HTMLInputElement>("ARK API Key");
  expect(field.type).toBe("password");
  expect(field.value).toBe("");
  input("ARK API Key", "replacement");
  input("ARK API Key", "");
  expect(saveButton().disabled).toBe(true);
  input("ARK API Key", "replacement");
  await save();
  expect(updates[0]).toEqual({ revision: 9, evolve: { research_api_key: "replacement" } });
  expect(field.value).toBe("");
  fireEvent.click(screen.getByText("移除专用 Key"));
  expect(saveButton().disabled).toBe(true);
  fireEvent.click(check("深度研究"));
  expect(screen.getByText("撤销移除")).toBeTruthy();
  await save();
  expect(updates[1]).toEqual({ revision: 10, evolve: { research_enabled: false, research_api_key: "" } });
});

it("submits deduplicated archived Sessions and renders safe links and visual evidence", async () => {
  const { jobs } = mockServer({ ...cloud, research_enabled: true });
  render(<EvolutionPolicy />);
  fireEvent.click(await screen.findByText("浏览历史归档"));
  fireEvent.click(await screen.findByText("参考 Demo"));
  expect(screen.getByLabelText<HTMLTextAreaElement>("研究会话归档 ID").value).toBe("archive");
  input("研究会话归档 ID", "a, b\na");
  input("目标 Skill（可选）", "demo");
  fireEvent.click(screen.getByText("开始研究"));
  await waitFor(() => expect(jobs).toEqual([{ revision: 9, session_ids: ["a", "b"], target_skill: "demo" }]));
  expect(await screen.findByText(/本次研究已完成/)).toBeTruthy();
  fireEvent.click(screen.getByText("V2"));
  expect(screen.getAllByRole("link", { name: "来源" })).toHaveLength(1);
  expect(screen.getByRole("link", { name: "来源" }).getAttribute("href")).toBe("https://example.org/slide");
  expect(screen.getAllByText(/参考页采用前后对照/)).toHaveLength(3);
  expect(screen.getByText(/模型观察/)).toBeTruthy();
});

it("allows key-only onboarding and keeps the model and outcome optional", async () => {
  const { updates } = mockServer();
  render(<EvolutionPolicy />);
  fireEvent.click(await screen.findByRole("checkbox", { name: "深度研究" }));
  expect(screen.getByRole<HTMLInputElement>("radio", { name: "自动创建或复用" }).checked).toBe(true);
  expect(screen.queryByLabelText("研究 Agent ID")).toBeNull();
  expect(screen.queryByLabelText("Environment ID")).toBeNull();
  expect(screen.getByLabelText("研究模型").getAttribute("placeholder")).toBe("doubao-seed-evolving");
  input("ARK API Key", "test-key");
  await save();
  expect(updates).toEqual([{ revision: 9, evolve: { research_enabled: true, research_api_key: "test-key" } }]);
  expect(screen.getByLabelText<HTMLInputElement>("ARK API Key").value).toBe("");
});

it("accepts goals in natural language and rejects private data or invalid model IDs", () => {
  const saved = researchDefaults({ ...cloud, research_enabled: true });
  for (const goal of ["参考 http://example.org/demo", "https://site.org", "客户能复述核心价值。", "Token 成本降低 20%，同时完成所有检查", ""]) {
    expect(researchChanges(saved, { research_goal: goal }).valid).toBe(true);
  }
  for (const goal of ["email@site.org", "Bearer secret", "a".repeat(1001)]) {
    expect(researchChanges(saved, { research_goal: goal }).valid).toBe(false);
  }
  expect(researchChanges(saved, { research_model_id: "abc/xyz" }).valid).toBe(false);
});

it("selects an enabled Beijing credential only and never auto-fills the business Agent", async () => {
  const { updates } = mockServer();
  render(<EvolutionPolicy />);
  fireEvent.click(await screen.findByRole("checkbox", { name: "深度研究" }));
  expect(saveButton().disabled).toBe(true);
  input("ARK API Key", "ignored-after-switch");
  await screen.findByRole("option", { name: "复用连接 · 生产环境" });
  expect(screen.getAllByRole("option", { name: /复用连接/ })).toHaveLength(1);
  input("调用凭证", "cn");
  fireEvent.click(screen.getByRole("radio", { name: "手动指定已有资源" }));
  expect(screen.queryByLabelText("ARK API Key")).toBeNull();
  expect(screen.getByLabelText<HTMLInputElement>("研究 Agent ID").value).toBe("");
  expect(screen.getByLabelText<HTMLInputElement>("Environment ID").value).toBe("");
  input("研究 Agent ID", "not valid");
  input("Environment ID", "env-cn");
  expect(saveButton().disabled).toBe(true);
  input("研究 Agent ID", " agent-cn ");
  await save();
  expect(updates).toEqual([{ revision: 9, evolve: {
    research_enabled: true, research_binding: "manual", research_connection_id: "cn", research_agent_id: "agent-cn",
    research_environment_id: "env-cn",
  } }]);
});

it("tracks cloud phases, supports only the latest follow-up and exports a local text file", async () => {
  const { jobs } = mockServer({ ...cloud, research_enabled: true });
  let downloaded = "";
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function(this: HTMLAnchorElement) {
    downloaded = this.download;
  });
  Object.defineProperty(URL, "createObjectURL", { value: vi.fn(() => "blob:preview"), configurable: true });
  Object.defineProperty(URL, "revokeObjectURL", { value: vi.fn(), configurable: true });
  render(<EvolutionPolicy />);
  expect(await screen.findByText("方舟正在检索")).toBeTruthy();
  fireEvent.click(screen.getByText("V1"));
  fireEvent.click(screen.getByText("V2"));
  expect(screen.getByText("web_search")).toBeTruthy();
  expect(screen.getByText("sesn-review")).toBeTruthy();
  expect(screen.getByText(/选用 1 条/)).toBeTruthy();
  expect(screen.getByText("第二个案例").getAttribute("href")).toBe("https://example.net/source");
  expect(screen.getByText("研究结论")).toBeTruthy();
  expect(screen.getByText("反例")).toBeTruthy();
  expect(screen.getAllByText("sesn-mock")).toHaveLength(2);
  expect(screen.getAllByText("继续研究")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "导出本版 TXT" }));
  expect(click).toHaveBeenCalledTimes(1);
  expect(downloaded).toMatch(/-v2\.txt$/);
  fireEvent.click(screen.getByRole("button", { name: "继续研究" }));
  input("补充研究要求", "   ");
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "提交新一轮" });
  expect(submit.disabled).toBe(true);
  input("补充研究要求", "X".repeat(1001));
  expect(submit.disabled).toBe(true);
  input("补充研究要求", "  补充两项独立的对照检查  ");
  fireEvent.click(submit);
  await waitFor(() => expect(jobs).toEqual([{
    previous_job_id: "study-1", instruction: "补充两项独立的对照检查", revision: 9,
  }]));
});

it("uses an existing connection without sending a retained dedicated credential", async () => {
  const { updates } = mockServer({ ...cloud, research_enabled: true, research_connection_id: "cn" });
  render(<EvolutionPolicy />);
  await screen.findByRole("option", { name: "复用连接 · 生产环境" });
  expect(screen.queryByLabelText("ARK API Key")).toBeNull();
  input("调用凭证", "");
  expect(screen.getByLabelText<HTMLInputElement>("ARK API Key").value).toBe("");
  await save();
  expect(updates).toEqual([{ revision: 9, evolve: { research_connection_id: "" } }]);
});

it("reuses the same request ID on ambiguous retry and changes it for a new study", async () => {
  mockServer({ ...cloud, research_enabled: true });
  const original = vi.mocked(api).getMockImplementation()!;
  const ids: string[] = [];
  vi.mocked(api).mockImplementation(async (path, options) => {
    if (path === "/api/skill-evolution/research" && options?.method === "POST") {
      ids.push(new Headers(options.headers).get("Idempotency-Key") || "");
      if (ids.length === 1) throw Error("提交超时");
    }
    return original(path, options);
  });
  render(<EvolutionPolicy />);
  const submit = await screen.findByRole<HTMLButtonElement>("button", { name: "开始研究" });
  input("研究会话归档 ID", "a");
  fireEvent.click(submit);
  await screen.findByText("提交超时");
  fireEvent.click(submit);
  await screen.findByText(/本次研究已完成/);
  input("研究会话归档 ID", "b");
  fireEvent.click(submit);
  await waitFor(() => expect(ids).toHaveLength(3));
  expect(ids[0]).toBeTruthy();
  expect(ids[0]).toBe(ids[1]);
  expect(ids[1]).not.toBe(ids[2]);
});

it("does not offer new runs or continuations when reading reports after disabling research", async () => {
  mockServer(cloud);
  render(<EvolutionPolicy />);
  fireEvent.click(await screen.findByText("查看历史记录"));
  fireEvent.click(await screen.findByText("V2"));
  expect(screen.queryByText("继续研究")).toBeNull();
  expect(screen.queryByText("开始研究")).toBeNull();
  expect(screen.getByText("导出本版 TXT")).toBeTruthy();
});

it("refreshes a queued setup and enables research only after the cloud pair is ready", async () => {
  mockServer({ research_enabled: true, research_binding: "auto", research_api_key_configured: true });
  const original = vi.mocked(api).getMockImplementation()!;
  let calls = 0;
  vi.mocked(api).mockImplementation(async (url, options) => {
    const result = await original(url, options);
    if (url !== "/api/skill-evolution/settings" || !result || typeof result !== "object") return result;
    return { ...result, research_setup: ++calls === 1
      ? { status: "pending", message: "等待 Worker" }
      : { status: "ready", job_id: "setup", message: "已复用", agent_id: "agent-x", environment_id: "env-y" } };
  });
  render(<EvolutionPolicy />);
  await screen.findByText("正在准备云端资源");
  expect(screen.queryByText("开始研究")).toBeNull();
  expect(await screen.findByText("云端资源已就绪", {}, { timeout: 4000 })).toBeTruthy();
  expect(screen.getByText("开始研究")).toBeTruthy();
  expect(screen.getByText(/agent-x/)).toBeTruthy();
});

it("renders public HTTP sources while rejecting unsafe schemes and credentials", () => {
  expect(safeLink("http://example.org/demo")?.protocol).toBe("http:");
  for (const url of ["http://127.0.0.1/foo", "http://company.internal/x", "javascript:x", "http://a:b@site.org"]) {
    expect(safeLink(url)).toBeUndefined();
  }
});

it("shows cost exposure in deep mode and stops only the selected MA research", async () => {
  const { jobs } = mockServer({ ...cloud, research_enabled: true, research_depth: "deep" });
  render(<EvolutionPolicy />);
  expect(await screen.findByText(/不限制研究时长/)).toBeTruthy();
  const stage = await screen.findByText("方舟正在检索");
  fireEvent.click(stage.closest("summary")!);
  fireEvent.click(screen.getByRole("button", { name: "停止研究" }));
  await waitFor(() => expect(jobs).toEqual([{ stop_job_id: "more" }]));
});
