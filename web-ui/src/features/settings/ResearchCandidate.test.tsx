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
