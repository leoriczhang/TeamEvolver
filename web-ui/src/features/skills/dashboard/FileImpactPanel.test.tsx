// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import FileImpactPanel from "./FileImpactPanel";
import KnowledgeChanges from "./KnowledgeChanges";

afterEach(cleanup);

it("keeps file exposure and controlled comparisons separate", () => {
  render(<FileImpactPanel report={{ skill_name: "demo", changed_count: 1, reported_count: 1,
    other_inputs: { candidate: 1, baseline: 0, tie: 0, undetermined: 0 },
    cases: [{ case_id: "hist", origin: "reused_input", files: [{
      baseline: { state: "unknown" }, candidate: { state: "search", event_id: "search-1" },
      path: "experience/timing.md", signal: "unobserved" }] }] }} />);
  fireEvent.click(screen.getByText(/文件级回放证据/));
  expect(screen.getByText(/重复输入或原会话/)).toBeTruthy();
  expect(screen.getByText("未见读取或执行")).toBeTruthy();
  expect(screen.getByText("search-1")).toBeTruthy();
});

it("separates the proposed knowledge change from prior evidence and legacy rows", () => {
  render(<KnowledgeChanges evidence={{ team_skill: ["old claim", { knowledge_delta: {
    operation: "refine", before: "只看预览", after: "核对成片", check: "读回尺寸", boundary: "正式交付时",
    paths: ["references/output.md"],
  } }] }} />);
  expect(screen.getByText("references/output.md")).toBeTruthy();
  expect(screen.getByText("正式交付时")).toBeTruthy();
  expect(screen.getByText("核对成片")).toBeTruthy();
});
