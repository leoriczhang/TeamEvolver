import { useLayoutEffect, useMemo, useRef, type ReactNode } from "react";
import type { InlineDiffRow } from "@/components/UnifiedDiffView";
import type { ReviewFragment } from "../api/client";
import { readableExperienceLinks } from "../experiencePaths";

export type LineRange = [number, number];

export function lineLabel([start, end]: LineRange) {
  return start === end ? `第 ${start} 行` : `第 ${start}–${end} 行`;
}

type Target = {
  range: LineRange;
  removed: boolean;
  visit: number;
  editor?: { id: string; label: string; text: string; disabled: boolean; onChange: (text: string) => void };
};

function line(row: InlineDiffRow, key: string | number) {
  return <div key={key} className={`review-line is-${row.kind}`}>
    <span aria-hidden="true">{row.newNumber ?? row.oldNumber}</span>
    <span aria-hidden="true">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : ""}</span>
    <span>{readableExperienceLinks(row.text) || "\u00a0"}</span>
  </div>;
}

// Keep the revision's line numbers as anchors even when a draft adds or removes lines.
export default function ReviewDocument({ rows, target, fragments = [], edits = {} }: {
  rows: InlineDiffRow[];
  target?: Target;
  fragments?: ReviewFragment[];
  edits?: Record<string, string>;
}) {
  const box = useRef<HTMLDivElement>(null);
  const focus = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const [start, end] = target?.range ?? [];
  const editing = !!target?.editor;
  useLayoutEffect(() => {
    const el = box.current;
    const point = input.current ?? focus.current;
    if (!el || !point) return;
    const reveal = () => {
      const offset = point.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop;
      el.scrollTop = Math.max(0, offset - Math.min(72, el.clientHeight * 0.2));
    };
    input.current?.focus({ preventScroll: true });
    reveal();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(reveal);
      observer.observe(el);
      return () => observer.disconnect();
    }
  }, [start, end, target?.visit, target?.removed, editing]);

  const lines = useMemo(() => rows.map(line), [rows]);
  const changes = new Map<number, ReactNode>();
  const replaced = new Set<number>();
  function replace(range: LineRange, removed: boolean, content: ReactNode) {
    const [from, to] = range;
    const index = rows.findIndex(row => (removed ? row.oldNumber === to : row.newNumber === from));
    if (index < 0) return;
    changes.set(index, content);
    if (!removed) {
      for (let i = from; i <= to; i++) replaced.add(i);
    }
  }
  for (const part of fragments) {
    const draft = edits[part.id];
    if (draft === undefined || target?.editor?.id === part.id) continue;
    const removed = part.status === "deleted";
    const range = removed ? part.baseline_lines : part.candidate_lines;
    if (range) replace(range, removed, draft.split(/\r?\n/).map((text, i) =>
      line({ kind: "add", text, newNumber: i ? undefined : range[0] }, part.id + i)));
  }
  const editor = target?.editor;
  if (editor) {
    replace(target.range, target.removed, <textarea key="edit" ref={input} className="point-editor" rows={1}
      aria-label={editor.label} value={editor.text} disabled={editor.disabled}
      onChange={event => editor.onChange(event.target.value)} />);
  }

  const before: ReactNode[] = [], active: ReactNode[] = [], after: ReactNode[] = [];
  let block = before;
  rows.forEach((row, i) => {
    const number = target?.removed ? row.oldNumber : row.newNumber;
    if (target && number === start) block = active;
    if (row.newNumber === undefined || !replaced.has(row.newNumber)) block.push(lines[i]);
    if (changes.has(i)) block.push(changes.get(i));
    if (target && number === end) block = after;
  });
  return <div className="point-text" ref={box} tabIndex={0} aria-label="文件原文">
    {before}
    {target && <div ref={focus} key={target.visit} className={`point-focus${target.removed ? " is-removed" : ""}`}
      data-highlight={`${start}-${end}`} aria-label={`当前要点 · ${lineLabel(target.range)}`}>
      {active}
    </div>}
    {after}
  </div>;
}
