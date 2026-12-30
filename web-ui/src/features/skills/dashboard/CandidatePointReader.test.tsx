// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import CandidateChangeSelection from "./CandidateChangeSelection";
import type { Candidate, CandidateChangeGroup, ReviewFragment } from "../api/client";

const mock = vi.hoisted(() => vi.fn());
vi.mock("@/api/client", () => ({ api: mock, getActiveTenantId: () => "test" }));
const candidate: Candidate = {
  job_id: "demo", candidate_skill_md: "Header\nSame passage.\nContext.\nSame passage.\nIndex link.",
  current_skill_md: "Header\nOriginal.\nContext.\nRemoved.",
  session_ids: ["general"], review_sessions: {
    general: { session_id: "general", title: "General research" },
    first: { session_id: "first", title: "Check figures", native_session_id: "sesn-20261124063555-wawcjh7oro" },
    second: { session_id: "second", title: "Check sources" },
  },
};

function point(i: number, fragments: ReviewFragment[]): CandidateChangeGroup {
  return { id: String(i), title: "Point " + i, reason: "", paths: fragments.map(f => f.path),
    diff: { files: [{ path: "SKILL.md", status: "modified", diff: "@@ -2 +2 @@\n-Original.\n+Edited." }] },
    fragments };
}
const groups = [
  point(1, [{ id: "a", path: "SKILL.md", status: "modified", text: "Same passage.",
    baseline_lines: [2, 2], candidate_lines: [2, 2], source_scope: "point", sources: [{ session_id: "first" }] }]),
  point(2, [{ id: "b", path: "SKILL.md", status: "added", text: "Same passage.",
    candidate_lines: [4, 4], source_scope: "revision", source_revision: 9, sources: [{ session_id: "second" }] }]),
  point(3, [{ id: "c", path: "SKILL.md", status: "deleted", text: "Removed.", baseline_lines: [4, 4] }]),
  point(4, [
    { id: "n", path: "experience/Source.md", status: "added", text: "# Source\nVerify.",
      index_line: 5, source_scope: "experience", sources: [{ session_id: "second", turn: 51 }] },
    { id: "d", path: "SKILL.md", status: "added", candidate_lines: [3, 3] },
  ]),
];

function mount(readOnly = false) {
  render(<CandidateChangeSelection groups={groups} jobId="demo" revision={7} candidate={candidate}
    readOnly={readOnly} disabled={readOnly} onDirtyChange={vi.fn()} onApplied={vi.fn()} />);
}
const jump = (i: number) => screen.getByRole("button", { name: "定位第 " + i + " 项 · Point " + i });
const reader = () => within(screen.getByRole("region", { name: "要点定位" }));
const focus = () => document.querySelector("[data-highlight]")!;
afterEach(() => { cleanup(); mock.mockReset(); });

describe("Linked point reader", () => {
  it("opens immediately and moves between exact occurrences and baseline deletions", () => {
    mount();
    expect(focus().getAttribute("data-highlight")).toBe("2-2");
    expect(reader().getByText("本项直接来源")).toBeTruthy();
    expect(reader().getByRole("link").getAttribute("href")).toContain("sesn-20261124063555");
    const file = reader().getByLabelText("文件原文");
    expect(reader().queryByText(/^(候选原文|基线原文|差异)$/)).toBeNull();
    expect(reader().getByText("Original.").closest(".is-del")).toBeTruthy();
    expect(reader().getByText("Index link.")).toBeTruthy();
    expect(reader().getAllByText("Same passage.")).toHaveLength(2);
    fireEvent.click(jump(2));
    expect(focus().getAttribute("data-highlight")).toBe("4-4");
    expect(focus().textContent).toContain("Same passage.");
    expect(reader().getByLabelText("文件原文")).toBe(file);
    expect(reader().getByText("Header")).toBeTruthy();
    expect(reader().getByText(/关联修订 r9/)).toBeTruthy();
    expect(reader().queryByText("Check figures")).toBeNull();
    fireEvent.click(reader().getByRole("button", { name: "下一项" }));
    expect(focus().textContent).toContain("Removed.");
    expect(reader().getByText("General research")).toBeTruthy();
    expect(reader().getByText(/候选参考/)).toBeTruthy();
    expect(mock).not.toHaveBeenCalled();
  });

  it("keeps notes, their generated index entry and coupled fragments independently reachable", () => {
    mount(true);
    expect(screen.queryByText("全部标为驳回")).toBeNull();
    expect(reader().queryByText("修改此处")).toBeNull();
    fireEvent.keyDown(jump(1), {key: "ArrowDown"});
    expect(jump(2).getAttribute("aria-current")).toBe("true");
    fireEvent.click(jump(4));
    expect(focus().textContent).toContain("Verify.");
    fireEvent.click(reader().getByText("经验索引"));
    expect(focus().getAttribute("data-highlight")).toBe("5-5");
    expect(focus().textContent).toContain("Index link.");
    fireEvent.change(reader().getByRole("combobox"), {target: {value: "1"}});
    expect(focus().textContent).toContain("Context.");
    expect(reader().queryByText("Check sources")).toBeNull();
  });

  it("keeps edits in the full file and uses the original anchors for later jumps", () => {
    mount();
    fireEvent.click(reader().getByText("修改此处"));
    const input = reader().getByRole("textbox");
    expect(focus().contains(input)).toBe(true);
    expect(document.activeElement).toBe(input);
    fireEvent.change(input, {target: {value: "Draft line 1\nDraft line 2"}});
    fireEvent.click(reader().getByText("完成修改"));
    fireEvent.click(jump(2));
    expect(reader().getByText("Draft line 2")).toBeTruthy();
    expect(focus().getAttribute("data-highlight")).toBe("4-4");
    expect(focus().textContent).toContain("Same passage.");
    fireEvent.click(jump(3));
    fireEvent.click(reader().getByText("修改此处"));
    expect((reader().getByRole("textbox") as HTMLTextAreaElement).value).toBe("Removed.");
    fireEvent.change(reader().getByRole("textbox"), {target: {value: "Restored text."}});
    fireEvent.click(jump(1));
    expect(reader().getByText("Removed.")).toBeTruthy();
    expect(reader().getByText("Restored text.")).toBeTruthy();
    expect(reader().getByText("Draft line 1")).toBeTruthy();
  });

  it("locates a later point in a new Skill even if its separate patch only contains the header", () => {
    const text = "---\nname: demo\n---\nIntro\nBody\nEnd";
    const next = point(7, [{ id: "body", path: "SKILL.md", status: "added", text: "Body", candidate_lines: [5, 5] }]);
    next.diff = { files: [{path: "SKILL.md", status: "added", diff: "@@ -0,0 +1 @@\n+---"}] };
    render(<CandidateChangeSelection groups={[next]} candidate={{job_id: "demo", candidate_skill_md: text,
      current_skill_md: "", skill_diff: "@@ -0,0 +1,6 @@\n+" + text.split("\n").join("\n+") }}
      jobId="demo" revision={7} disabled={false} onDirtyChange={vi.fn()} onApplied={vi.fn()} />);
    expect(focus().textContent).toContain("Body");
    expect(reader().getByText("Intro")).toBeTruthy();
    expect(reader().getByText("End")).toBeTruthy();
    expect(reader().queryByText(/@@/)).toBeNull();
  });

  it("previews an edited passage within the unchanged baseline context", async () => {
    mount();
    fireEvent.click(reader().getByText("修改此处"));
    fireEvent.change(reader().getByRole("textbox"), {target: {value: "Edited."}});
    mock.mockResolvedValueOnce({bundle_diff: {files: [{
      path: "SKILL.md", status: "modified", diff: "@@ -2 +2 @@\n-Original.\n+Edited.",
    }]}});
    fireEvent.click(screen.getByText("预览所选改动"));
    const preview = (await screen.findByText("SKILL.md · 修改")).parentElement!;
    expect(preview.textContent).toContain("Header");
    expect(preview.textContent).toContain("Original.");
    expect(preview.textContent).toContain("Edited.");
    expect(preview.textContent).toContain("Context.");
    expect(preview.textContent).not.toContain("@@");
  });

  it("opens the cited archive page at its turn without losing an edited point", async () => {
    mount();
    fireEvent.click(within(screen.getByRole("article", {name: "Point 1"})).getByText("修改"));
    const input = screen.getByLabelText("修改 Point 1 · a");
    fireEvent.change(input, {target: {value: "Draft preserved."}});
    expect(focus().textContent).toContain("Draft preserved.");
    fireEvent.click(jump(4));
    mock.mockResolvedValueOnce({
      summary: {title: "Archived example"}, turns_available: true, turns_source: "archive",
      turns: Array.from({length: 52}, (_, i) => ({turn_num: i + 1, prompt_text: "Original question " + (i + 1)})),
    });
    fireEvent.click(reader().getByRole("button", { name: "查看会话 Check sources 第 51 轮" }));
    expect(await screen.findByText("Original question 51")).toBeTruthy();
    expect(screen.getByText("要点引用").parentElement?.textContent).toContain("第 51 轮");
    expect(mock).toHaveBeenCalledWith("/api/sessions/second/content");
    fireEvent.click(screen.getByText("返回审阅"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(jump(4).getAttribute("aria-current")).toBe("true");
    fireEvent.click(jump(1));
    expect((reader().getByRole("textbox") as HTMLTextAreaElement).value).toBe("Draft preserved.");
  });
});
