import { useLayoutEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, FileText, MessageSquareText } from "lucide-react";
import UnifiedDiffView from "@/components/UnifiedDiffView";
import { maSessionUrl } from "@/components/maSessionLink";
import type { Candidate, CandidateChangeGroup, PointSource, ReviewFragment } from "../api/client";
import { readableExperienceLinks } from "../experiencePaths";
import SessionModal from "./SessionModal";
import "./candidateReview.css";

type Mode = "candidate" | "baseline" | "diff" | "index";
type Range = [number, number];

function lineLabel([start, end]: Range) {
  return start === end ? `第 ${start} 行` : `第 ${start}–${end} 行`;
}

function LocatedText({ text, range, removed, draft }: {
  text: string; range: Range; removed: boolean; draft?: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const target = useRef<HTMLDivElement>(null);
  const [start, end] = range;
  const lines = readableExperienceLinks(text).split(/\r\n|\r|\n/);
  useLayoutEffect(() => {
    const el = box.current;
    const point = target.current;
    if (!el || !point) return;
    const reveal = () => {
      const offset = point.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop;
      el.scrollTop = Math.max(0, offset - Math.min(72, el.clientHeight * 0.2));
    };
    reveal();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(reveal);
      observer.observe(el);
      return () => observer.disconnect();
    }
  }, [text, start, end]);

  const rows = (values: string[], from: number) => values.map((line, i) =>
    <div key={from + i} className="review-line">
      <span aria-hidden="true">{from + i}</span><span>{line || "\u00a0"}</span>
    </div>);
  return <div className="point-text" ref={box} tabIndex={0} aria-label="文件原文">
    {rows(lines.slice(0, start - 1), 1)}
    <div ref={target} className={`point-focus${removed ? " is-removed" : ""}`}
      data-highlight={`${start}-${end}`} aria-label={`当前要点 · ${lineLabel(range)}`}>
      {draft !== undefined
        ? <div className="review-line"><span>编辑</span><span>{draft || "（内容为空）"}</span></div>
        : rows(lines.slice(start - 1, end), start)}
    </div>
    {rows(lines.slice(end), end + 1)}
  </div>;
}

function PointSources({ fragment, reviewSessions, fallback }: {
  fragment?: ReviewFragment;
  reviewSessions?: Candidate["review_sessions"];
  fallback: string[];
}) {
  const [open, setOpen] = useState<PointSource | null>(null);
  const hasSources = Boolean(fragment?.sources?.length);
  const refs: PointSource[] = fragment?.sources?.length ? fragment.sources : fallback.map(session_id => ({ session_id }));
  const scope = hasSources ? fragment?.source_scope : undefined;
  const label = scope === "revision" ? `关联修订 r${fragment?.source_revision} · 未单独标注此项`
    : scope === "experience" ? "经验文件来源" : scope === "point" ? "本项直接来源"
    : "候选参考 · 未单独标注此项";
  return <section className="point-sources" aria-label="当前要点的会话">
    <div className="point-sources-heading">
      <MessageSquareText size={14} aria-hidden="true" />
      <strong>来源会话 · {refs.length}</strong>
      {refs.length > 0 && <span>{label}</span>}
    </div>
    {refs.length ? <div className="point-source-list">
      {refs.map(ref => {
        const meta = reviewSessions?.[ref.session_id];
        const ma = maSessionUrl(meta?.native_session_id ?? ref.session_id);
        const title = meta?.title?.trim() || meta?.native_session_id || ref.session_id;
        const turn = ref.turn ? `第 ${ref.turn} 轮` : "";
        return <div className="point-source" key={ref.session_id + ":" + ref.turn}>
          <button type="button" onClick={() => setOpen(ref)}
            title={`${title}\n${ref.session_id}`} aria-label={`查看会话 ${title} ${turn}`.trim()}>
            <span className="truncate">{title}</span>
            {meta?.title && <code title={ref.session_id}>{ref.session_id.slice(-8)}</code>}
            {turn && <span className="shrink-0">{turn}</span>}
            <ChevronRight size={14} aria-hidden="true" />
          </button>
          {ma && <a target="_blank" rel="noopener noreferrer" href={ma}
            title="在 MA 打开原会话" aria-label={`在 MA 打开原会话 ${title}`}><ExternalLink size={13} /></a>}
        </div>;
      })}
    </div> : <p className="text-xs text-muted-foreground">未记录可回看的来源会话。</p>}
    {open && <SessionModal key={open.session_id} sid={open.session_id} initialTab="detail"
      initialTurn={open.turn} fromReview open onClose={() => setOpen(null)} />}
  </section>;
}

function initialMode(part?: ReviewFragment): Mode {
  if (part?.status === "deleted") return part.baseline_lines || part.text ? "baseline" : "diff";
  return part?.candidate_lines || part?.text ? "candidate" : "diff";
}

function fileLabel(f: ReviewFragment) {
  const pos = f.candidate_lines || f.baseline_lines;
  return pos ? `${f.path} · ${lineLabel(pos)}` : f.path;
}

export default function CandidatePointReader({ group, index, candidate, fallback, edits, onMove, first, last }: {
  group: CandidateChangeGroup;
  index: number;
  candidate?: Candidate;
  fallback: string[];
  edits: Record<string, string>;
  onMove: (delta: number) => void;
  first: boolean;
  last: boolean;
}) {
  const fragments = group.fragments ?? [];
  const [which, setWhich] = useState(0);
  const fragment: ReviewFragment | undefined = fragments[which];
  const [mode, setMode] = useState<Mode>(() => initialMode(fragment));
  const isEntry = fragment?.path === "SKILL.md";
  const deleted = fragment?.status === "deleted";
  const baseline = mode === "baseline";
  const indexMode = mode === "index";
  const path = indexMode ? "SKILL.md" : fragment?.path ?? group.paths[0];
  const text = indexMode ? candidate?.candidate_skill_md
    : isEntry ? (baseline ? candidate?.current_skill_md : candidate?.candidate_skill_md) : fragment?.text;
  const range: Range | undefined = indexMode && fragment?.index_line ? [fragment.index_line, fragment.index_line]
    : isEntry ? (baseline ? fragment?.baseline_lines : fragment?.candidate_lines)
    : text ? [1, text.split(/\r\n|\r|\n/).length] : undefined;
  const file = group.diff.files?.find(f => f.path === path && f.status !== "unchanged");
  const showText = mode !== "diff" && text && range;
  const draft = fragment && mode === "candidate" ? edits[fragment.id] : undefined;
  return <div className="point-reader" role="region" aria-label="要点定位">
    <div className="point-reader-bar">
      <span className="point-number">{String(index + 1).padStart(2, "0")}</span>
      <FileText size={15} aria-hidden="true" />
      {fragments.length > 1 ?
        <select aria-label="关联片段" value={which} onChange={e => {
          const i = Number(e.target.value);
          setWhich(i); setMode(initialMode(fragments[i]));
        }}>
          {fragments.map((f,i) => <option key={f.id} value={i}>{i + 1} / {fragments.length} · {fileLabel(f)}</option>)}
        </select>
        : <strong className="min-w-0 flex-1 truncate" title={path}>{path}</strong>}
      <button type="button" aria-label="上一项" disabled={first} onClick={() => onMove(-1)}><ChevronLeft size={17} /></button>
      <button type="button" aria-label="下一项" disabled={last} onClick={() => onMove(1)}><ChevronRight size={17} /></button>
    </div>
    <div className="point-views">
      {!deleted && (fragment?.candidate_lines || fragment?.text) &&
        <button type="button" aria-pressed={mode === "candidate"} onClick={() => setMode("candidate")}>
          {fragment && edits[fragment.id] !== undefined ? "编辑预览" : "候选原文"}
        </button>}
      {(fragment?.baseline_lines || (deleted && fragment?.text)) &&
        <button type="button" aria-pressed={baseline} onClick={() => setMode("baseline")}>基线原文</button>}
      {!!fragment?.index_line && <button type="button" aria-pressed={indexMode} onClick={() => setMode("index")}>
        经验索引</button>}
      <button type="button" aria-pressed={mode === "diff"} onClick={() => setMode("diff")}>差异</button>
      <span aria-live="polite">{showText ? lineLabel(range) : "本项改动"}</span>
    </div>
    {showText ? <LocatedText key={mode + which} text={text} range={range} removed={baseline} draft={draft} />
      : <div className="point-text" tabIndex={0} key={"diff" + which}>
        {file?.diff ? <UnifiedDiffView diff={readableExperienceLinks(file.diff)} className="max-h-none" />
          : <p className="p-4 text-xs text-muted-foreground">该文件没有可展示的文本差异。</p>}
      </div>}
    <PointSources fragment={fragment} reviewSessions={candidate?.review_sessions} fallback={fallback} />
  </div>;
}
