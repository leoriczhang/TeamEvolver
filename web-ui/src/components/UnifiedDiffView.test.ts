import { describe, expect, it } from "vitest";
import { expandUnifiedDiff } from "./UnifiedDiffView";

describe("continuous review text", () => {
  it("restores unchanged lines around multiple hunks from either revision", () => {
    const baseline = "Title\r\n--original\r\nMiddle\r\nShared\r\nRemoved\r\nEnd\r\n";
    const revised = "Title\n++revised\nExtra\nMiddle\nShared\nEnd\n";
    const diff = [
      "--- current/SKILL.md", "+++ candidate/SKILL.md",
      "@@ -2 +2,2 @@", "---original", "+++revised", "+Extra",
      "@@ -5 +5,0 @@", "-Removed",
    ].join("\n");
    const rows = expandUnifiedDiff(diff, revised, "new");
    expect(rows).toEqual(expandUnifiedDiff(diff, baseline, "old"));
    expect(rows.map(r => [r.kind, r.oldNumber, r.newNumber, r.text])).toEqual([
      ["context", 1, 1, "Title"],
      ["del", 2, undefined, "--original"],
      ["add", undefined, 2, "++revised"],
      ["add", undefined, 3, "Extra"],
      ["context", 3, 4, "Middle"],
      ["context", 4, 5, "Shared"],
      ["del", 5, undefined, "Removed"],
      ["context", 6, 6, "End"],
    ]);
  });
});
