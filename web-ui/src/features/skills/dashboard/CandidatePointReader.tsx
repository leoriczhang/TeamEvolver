import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, ExternalLink, FileText, MessageSquareText } from "lucide-react";
import UnifiedDiffView, { diffLines, expandUnifiedDiff } from "@/components/UnifiedDiffView";
import { maSessionUrl } from "@/components/maSessionLink";
import type { Candidate, CandidateChangeGroup, PointSource, ReviewFragment } from "../api/client";
import { readableExperienceLinks } from "../experiencePaths";
import SessionModal from "./SessionModal";
import ReviewDocument, { lineLabel, type LineRange } from "./ReviewDocument";
import "./candidateReview.css";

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

function fileLabel(f: ReviewFragment) {
  const pos = f.candidate_lines || f.baseline_lines;
  return pos ? `${f.path} · ${lineLabel(pos)}` : f.path;
}

export default function CandidatePointReader({
  groups, index, candidate, fallback, edits, onMove, first, last, cursor, onLocate,
  editing, disabled, onEdit, onText,
}: {
  groups: CandidateChangeGroup[];
  index: number;
  candidate?: Candidate;
  fallback: string[];
  edits: Record<string, string>;
  onMove: (delta: number) => void;
  first: boolean;
  last: boolean;
  cursor: { visit: number; which: number; indexMode: boolean; id: string };
  onLocate: (which: number, indexMode?: boolean) => void;
  editing: boolean;
  disabled: boolean;
  onEdit?: (editing: boolean) => void;
  onText: (id: string, value: string) => void;
}) {
  const group = groups[index];
  const { visit } = cursor;
  const which = cursor.id === group.id ? cursor.which : 0;
  const indexMode = cursor.id === group.id && cursor.indexMode;
  const fragments = group.fragments ?? [];
  const fragment: ReviewFragment | undefined = fragments[which];
  const path = indexMode ? "SKILL.md" : fragment?.path ?? group.paths[0];
  const entry = path === "SKILL.md";
  const removed = !indexMode && fragment?.status === "deleted";
  const file = candidate?.bundle_diff?.files?.find(f => f.path === path);
  // A group's patch is computed in isolation. Only the revision's full-file
  // diff shares the line numbers used by all the SKILL.md review points.
  const fileDiff = file?.diff || (entry ? candidate?.skill_diff : undefined);
  const fallbackDiff = fileDiff || group.diff.files?.find(f => f.path === path)?.diff;
  const diff = entry ? fileDiff : fallbackDiff;
  const fullEntry = entry && candidate?.candidate_skill_md !== undefined;
  const text = fullEntry ? candidate.candidate_skill_md : fragment?.text;
  const baseline = fullEntry ? candidate.current_skill_md : undefined;
  const oldSide = !fullEntry && removed;
  const added = fullEntry ? !baseline : fragment?.status === "added";
  const rows = useMemo(() => {
    if (text === undefined) return [];
    if (diff && (fullEntry || !entry)) return expandUnifiedDiff(diff, text, oldSide ? "old" : "new");
    if (baseline) return diffLines(baseline, text);
    const kind = oldSide ? "del" : added ? "add" : "context";
    return text.split(/\r\n?|\n/).map((value, i) => ({
      kind, text: value, oldNumber: oldSide ? i + 1 : undefined, newNumber: oldSide ? undefined : i + 1,
    } as const));
  }, [text, diff, fullEntry, entry, oldSide, baseline, added]);
  const range: LineRange | undefined = indexMode && fragment?.index_line ? [fragment.index_line, fragment.index_line]
    : fullEntry ? (removed ? fragment?.baseline_lines : fragment?.candidate_lines)
    : text ? [1, text.split(/\r\n?|\n/).length] : undefined;
  const parts = fullEntry
    ? groups.flatMap(g => g.fragments ?? []).filter(f => f.path === path)
    : fragment && range ? [{ ...fragment, candidate_lines: range, baseline_lines: range }] : [];
  const editable = !indexMode && fragment?.text !== undefined && range && onEdit;
  const editor = editable && editing ? {
    id: fragment.id, label: `修改 ${group.title} · ${fragment.id}`,
    text: edits[fragment.id] ?? fragment.text ?? "", disabled,
    onChange: (value: string) => onText(fragment.id, value),
  } : undefined;
  return <div className="point-reader" role="region" aria-label="要点定位">
    <div className="point-reader-bar">
      <span className="point-number">{String(index + 1).padStart(2, "0")}</span>
      <FileText size={15} aria-hidden="true" />
      {fragments.length > 1 ?
        <select aria-label="关联片段" value={which} onChange={e => onLocate(Number(e.target.value))}>
          {fragments.map((f,i) => <option key={f.id} value={i}>{i + 1} / {fragments.length} · {fileLabel(f)}</option>)}
        </select>
        : <strong className="min-w-0 flex-1 truncate" title={path}>{path}</strong>}
      {range && <span className="point-location" aria-live="polite">{lineLabel(range)}</span>}
      {!!fragment?.index_line && <button type="button" className="point-action" aria-pressed={indexMode}
        onClick={() => onLocate(which, !indexMode)}>{indexMode ? "返回经验" : "经验索引"}</button>}
      {editable && <button type="button" className="point-action" disabled={disabled}
        onClick={() => onEdit(!editing)}>{editing ? "完成修改" : "修改此处"}</button>}
      <button type="button" aria-label="上一项" disabled={first} onClick={() => onMove(-1)}><ChevronLeft size={17} /></button>
      <button type="button" aria-label="下一项" disabled={last} onClick={() => onMove(1)}><ChevronRight size={17} /></button>
    </div>
    {rows.length ? <ReviewDocument key={path} rows={rows} fragments={parts} edits={edits}
      target={range && { range, removed, visit, editor }} />
      : <div className="point-text" tabIndex={0}>
        {fallbackDiff ? <UnifiedDiffView diff={readableExperienceLinks(fallbackDiff)} className="max-h-none" />
          : <p className="p-4 text-xs text-muted-foreground">该文件没有可展示的文本差异。</p>}
      </div>}
    <PointSources fragment={fragment} reviewSessions={candidate?.review_sessions} fallback={fallback} />
  </div>;
}
