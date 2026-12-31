// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "@/api/client";
import ResearchCandidate from "./ResearchCandidate";

vi.mock("@/api/client", () => ({ api: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("requires a preview before merging into the existing draft and links to its revision", async () => {
  const refresh = vi.fn();
  const preview = { status: "preview", skill_name: "demo", candidate_id: "draft", changes: 1,
    findings: 2, preview: "hash", edits: [{ ids: [1, 2], title: "先演结果", text: "保持同一视角" }] };
  vi.mocked(api).mockResolvedValueOnce(preview).mockResolvedValueOnce({ ...preview, status: "staged" });
  render(<ResearchCandidate enabled refresh={refresh} job="research:example" revision={4} />);
  expect(api).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText("预览 Skill 修改"));
  expect(await screen.findByText("保持同一视角")).toBeTruthy();
  expect(api).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText("合入待审候选"));
  await waitFor(() => expect(refresh).toHaveBeenCalledWith("research:example"));
  expect(JSON.parse(String(vi.mocked(api).mock.calls[1][1]?.body))).toEqual({
    job_id: "research:example", revision: 4, preview: "hash",
  });
  expect(screen.getByText("查看进化候选").getAttribute("href")).toContain("candidate=draft");
});

it("forces a fresh preview for a selected section before creating a revision", async () => {
  const edit = { ids: [1], title: "准确对照", text: "保持同一视角" };
  const base = { skill_name: "demo", changes: 1, findings: 1 };
  const selected = { ...edit, section: "## 分镜" };
  vi.mocked(api).mockResolvedValueOnce({ ...base, status: "placement", edits: [edit], sections: ["## 分镜", "## 交付"] })
    .mockResolvedValueOnce({ ...base, status: "preview", preview: "placed", edits: [selected] })
    .mockResolvedValueOnce({ ...base, status: "staged", candidate_id: "new" });
  render(<ResearchCandidate enabled refresh={vi.fn()} job="research:example" revision={4} />);
  fireEvent.click(screen.getByText("预览 Skill 修改"));
  const section = await screen.findByLabelText("准确对照写入章节");
  expect((screen.getByText("预览 Skill 修改") as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(section, { target: { value: "## 分镜" } });
  fireEvent.click(screen.getByText("预览 Skill 修改"));
  fireEvent.click(await screen.findByText("生成进化候选"));
  await screen.findByText("查看进化候选");
  expect(JSON.parse(String(vi.mocked(api).mock.calls[2][1]?.body))).toEqual({
    job_id: "research:example", revision: 4, preview: "placed", edits: [selected],
  });
});
