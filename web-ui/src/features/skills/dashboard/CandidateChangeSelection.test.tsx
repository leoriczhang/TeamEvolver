// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import CandidateChangeSelection from "./CandidateChangeSelection";
import type { CandidateChangeGroup } from "../api/client";

const mockApi = vi.hoisted(() => vi.fn());
vi.mock("@/api/client", () => ({ api: mockApi }));
const groups: CandidateChangeGroup[] = ["保留原始明细", "强制固定格式", "说明差异原因", "计算口径"].map((title, i) => ({
  id: `g${i}`, title, reason: "", paths: ["SKILL.md"], diff: {},
  fragments: [{ id: `f${i}`, path: "SKILL.md", status: "added", text: title + "。" }],
}));
const result = { bundle_diff: { after_tree_sha256: "a".repeat(64) } };
function mount(changes = groups) {
  const props = {
    jobId: "candidate", revision: 7, disabled: false, groups: changes,
    onDirtyChange: vi.fn(), onApplied: vi.fn(), onRejectAll: vi.fn(),
  };
  render(<CandidateChangeSelection {...props} />);
  return props;
}
function row(index: number) {
  return within(screen.getByRole("article", { name: groups[index].title }));
}
const button = (name: string) => screen.getByRole("button", { name }) as HTMLButtonElement;
afterEach(() => { cleanup(); mockApi.mockReset(); });

describe("Candidate point decisions", () => {
  it("sends edits with accepted points, rejects only excluded points and invalidates stale previews", async () => {
    const props = mount();
    mockApi.mockResolvedValueOnce(result).mockResolvedValueOnce(result).mockResolvedValueOnce({ candidate_revision: 8 });
    fireEvent.click(row(1).getByText("驳回"));
    fireEvent.change(row(1).getByRole("textbox"), { target: { value: "仅用于测试" } });
    fireEvent.click(row(2).getByText("修改"));
    expect(row(2).queryByRole("textbox")).toBeNull();
    fireEvent.change(screen.getByLabelText("修改 说明差异原因 · f2"), { target: { value: "给出对照依据。" } });
    fireEvent.click(row(2).getByText("采纳"));
    expect(row(2).getByText("已修改")).toBeTruthy();
    expect(screen.getByText("给出对照依据。")).toBeTruthy();
    expect(props.onDirtyChange).toHaveBeenLastCalledWith(true);
    fireEvent.click(button("预览所选改动"));
    await screen.findByText("应用所选改动");
    expect(JSON.parse(mockApi.mock.calls[0][1].body)).toEqual({
      candidate_revision: 7, selected_change_ids: ["g0", "g2", "g3"],
      rejection_reasons: { g1: "仅用于测试" }, edits: { f2: "给出对照依据。" },
    });
    fireEvent.change(row(1).getByRole("textbox"), { target: { value: "限于一次试跑" } });
    expect(screen.queryByText("应用所选改动")).toBeNull();
    fireEvent.click(button("预览所选改动"));
    fireEvent.click(await screen.findByText("应用所选改动"));
    await waitFor(() => expect(props.onApplied).toHaveBeenCalledWith({ candidate_revision: 8 }));
    expect(JSON.parse(mockApi.mock.calls[2][1].body)).toMatchObject({
      preview_tree_sha256: result.bundle_diff.after_tree_sha256,
      rejection_reasons: { g1: "限于一次试跑" }, edits: { f2: "给出对照依据。" },
    });
  });

  it("allows an edit to the only point, keeps the draft on failure and resets it explicitly", async () => {
    const { onDirtyChange } = mount(groups.slice(0, 1));
    fireEvent.click(row(0).getByText("修改"));
    const editor = screen.getByLabelText("修改 保留原始明细 · f0") as HTMLTextAreaElement;
    expect(button("预览所选改动").disabled).toBe(true);
    fireEvent.change(editor, { target: { value: "   " } });
    expect(button("预览所选改动").disabled).toBe(true);
    fireEvent.change(editor, { target: { value: "保留并检查原始明细。" } });
    mockApi.mockRejectedValueOnce(new Error("候选已更新"));
    fireEvent.click(button("预览所选改动"));
    expect((await screen.findByRole("alert")).textContent).toContain("候选已更新");
    expect(editor.value).toBe("保留并检查原始明细。");
    fireEvent.click(row(0).getByText("恢复原文"));
    expect(onDirtyChange).toHaveBeenLastCalledWith(false);
    expect(screen.queryByText("预览所选改动")).toBeNull();
  });

  it("keeps all-rejected review behind the whole-candidate confirmation", () => {
    const props = mount();
    fireEvent.click(button("全部标为驳回"));
    fireEvent.change(row(1).getByRole("textbox"), { target: { value: "一次性要求" } });
    fireEvent.click(button("驳回整个候选"));
    expect(props.onRejectAll).toHaveBeenCalledWith("强制固定格式 — 一次性要求");
    expect(mockApi).not.toHaveBeenCalled();
    fireEvent.click(row(0).getByText("采纳"));
    fireEvent.click(screen.getByText("只看已调整"));
    expect(screen.getAllByRole("article")).toHaveLength(3);
    fireEvent.click(button("取消选择"));
    expect(screen.getAllByRole("article")).toHaveLength(4);
    expect(props.onDirtyChange).toHaveBeenLastCalledWith(false);
  });
});
