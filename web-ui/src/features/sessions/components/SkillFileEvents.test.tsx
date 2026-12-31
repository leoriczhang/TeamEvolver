// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import SkillFileEvents from "./SkillFileEvents";

it("shows file-level evidence without inferring use and filters by action and path", () => {
  const base = { name: "video", skill_id: "vid", version: 1, basis: "install", turn: 2, kind: "experience" } as const;
  render(<SkillFileEvents events={[
    { ...base, event_id: "a", scope: "match", path: "experience/time.md", line: 2, action: "search" },
    { ...base, event_id: "b", scope: "full", path: "experience/song.md", action: "read" }
  ]} />);
  fireEvent.click(screen.getByText(/Skill 文件访问/));
  expect(screen.getByText("experience/time.md:2")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("访问类型"), { target: { value: "read" } });
  expect(screen.queryByText("experience/time.md:2")).not.toBeInTheDocument();
  expect(screen.getByText("experience/song.md")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("搜索文件访问"), { target: { value: "missing" } });
  expect(screen.getByText("没有匹配的访问记录")).toBeInTheDocument();
});
