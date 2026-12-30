import { api } from "@/api/client";
import UnifiedDiffView, { expandUnifiedDiff } from "@/components/UnifiedDiffView";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Check, MessageSquareText, PencilLine, RotateCcw, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import ReviewDocument from "./ReviewDocument";
import ResearchFindings from "./ResearchFindings";
import CandidatePointReader from "./CandidatePointReader";
import type { BundleDiff, Candidate, CandidateChangeGroup } from "../api/client";
import { isExperiencePath, readableExperienceLinks } from "../experiencePaths";

function ChangeDiff({ diff, baseline }: { diff: BundleDiff; baseline?: string }) {
  return <div className="space-y-2">
    {(diff.files ?? []).filter(file => file.status !== "unchanged").map(file =>
      <div key={file.path} className="text-xs">
        <p className="mb-1 font-mono break-all">{file.path} · {
          file.status === "added" ? "新增" : file.status === "deleted" ? "删除" : "修改"
        }</p>
        {file.diff && file.path === "SKILL.md" && (baseline !== undefined || file.status === "added")
          ? <div className="point-preview"><ReviewDocument rows={expandUnifiedDiff(file.diff, baseline ?? "", "old")} /></div>
          : file.diff ? <UnifiedDiffView
          diff={/\.m(?:d|arkdown|dx)$/i.test(file.path) ? readableExperienceLinks(file.diff) : file.diff}
          className="max-h-[280px]"
        /> : <p className="text-muted-foreground">文件内容有变化，无可显示的文本差异。</p>}
      </div>
    )}
  </div>;
}

type Vote = "accept" | "reject" | "edit";
type Draft = { vote: Vote; reason?: string; texts?: Record<string, string> };
type Changes = Record<string, Draft>;

function hasEdits(group: CandidateChangeGroup, draft: Draft) {
  return group.fragments?.some(part =>
    draft.texts?.[part.id] !== undefined && draft.texts[part.id] !== part.text);
}

function PointCard({ group, index, draft, onChange, activePoint, onSelect, disabled, readOnly }: {
  activePoint: boolean;
  onSelect: (which?: number) => void;
  disabled: boolean;
  readOnly: boolean;
  group: CandidateChangeGroup;
  index: number;
  draft: Draft;
  onChange: (draft: Draft) => void;
}) {
  const fragments = group.fragments ?? [];
  const editable = fragments.filter(f => f.text !== undefined);
  const notes = fragments.filter(f => isExperiencePath(f.path));
  const type = fragments.length && notes.length === fragments.length ? "参考经验"
    : group.paths.length > 1 ? "关联改动" : group.paths[0] === "SKILL.md" ? "技能正文" : "配套文件";
  const { vote } = draft;
  const modified = hasEdits(group, draft);
  const status = (editable[0] ?? fragments[0])?.status;
  const action = status === "added" ? "新增" : status === "deleted" ? "删除" : "调整";
  const tone = vote === "reject" ? "border-destructive/30 bg-destructive/[0.025]"
    : vote === "edit" || modified ? "border-blue-300 bg-blue-50/30" : "border-border bg-white";
  const option = "inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-md px-2 text-xs font-medium " +
    "focus-within:ring-2 focus-within:ring-blue-400 hover:bg-white disabled:cursor-not-allowed";
  const active = "bg-white shadow-sm ring-1 ring-border";
  const sources = new Set(fragments.flatMap(f => (f.sources ?? []).map(r => r.session_id)));
  const direct = fragments.some(f => f.source_scope === "point" || f.source_scope === "experience");
  return <article className={`review-point ${tone}`} aria-label={group.title} data-active={activePoint}
    onClick={() => { if (!activePoint) onSelect(); }}>
    <button type="button" className="point-jump" aria-current={activePoint ? "true" : undefined}
      aria-label={`定位第 ${index + 1} 项 · ${group.title}`} onClick={e => { e.stopPropagation(); onSelect(); }}>
      <span className="flex min-w-0 flex-1 items-start gap-2">
        <span className="point-number">
          {String(index + 1).padStart(2, "0")}
        </span>
        <span className="min-w-0">
          <strong className="block text-[13px] leading-5 [overflow-wrap:anywhere]">{group.title}</strong>
          <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            <span>{action}{type}</span>
            {!!group.research?.length && <span className="font-semibold text-accent">深度研究</span>}
            {modified && vote !== "reject" && <span className="text-blue-700">已修改</span>}
            {sources.size > 0 && <span className="inline-flex items-center gap-1">
              <MessageSquareText size={12} />{sources.size} {direct ? "条来源" : "条修订参考"}
            </span>}
          </span>
          {group.reason && <span className="mt-1 block text-xs text-muted-foreground [overflow-wrap:anywhere]">
            {group.reason}
          </span>}
        </span>
      </span>
    </button>
    {!!group.research?.length && <details className="mx-3 mb-2 min-w-0 text-xs">
      <summary className="cursor-pointer text-accent">查看这项修改的研究依据</summary>
      {group.research.map((item, index) => <div key={index}>
        <p className="mt-2">建议 {item.ids.join("、")} · {item.title}</p>
        <ResearchFindings rows={item.sources} inline cloud />
      </div>)}
    </details>}
    {!readOnly && <fieldset className="min-w-0" disabled={disabled}>
      <div className="inline-flex shrink-0 gap-1 rounded-lg bg-surface-subtle p-1 text-muted-foreground"
        role="group" aria-label={`处理第 ${index + 1} 项`}>
        <button type="button" aria-pressed={vote === "accept"}
          className={`${option} ${vote === "accept" ? active + " text-emerald-700" : ""}`}
          onClick={() => onChange(modified ? { ...draft, vote: "accept" } : { vote: "accept" })}>
          <Check size={14} />采纳
        </button>
        <button type="button" aria-pressed={vote === "reject"}
          className={`${option} ${vote === "reject" ? active + " text-destructive" : ""}`}
          onClick={() => onChange({ ...draft, vote: "reject" })}><X size={14} />驳回</button>
        {editable.length > 0 && <button type="button" aria-pressed={vote === "edit"}
          className={`${option} ${vote === "edit" ? active + " text-blue-700" : ""}`}
          onClick={e => {
            e.stopPropagation();
            onSelect(fragments.indexOf(editable[0]));
            onChange({ ...draft, vote: "edit" });
          }}><PencilLine size={13} />修改</button>}
      </div>
    {modified && vote !== "reject" && <button type="button" className="ml-2 text-xs underline"
      onClick={() => onChange({ vote: "accept" })}>恢复原文</button>}
    {vote === "reject" && <label className="mt-2 block text-xs text-muted-foreground">
      <span>驳回原因（选填）</span>
      <Textarea className="mt-1.5 min-h-14" value={draft.reason ?? ""} maxLength={2000}
        aria-label={`驳回原因 · ${group.title}`} placeholder="说明这条为什么不适用，供下一轮进化参考"
        onChange={e => onChange({ ...draft, reason: e.target.value })} />
    </label>}
    </fieldset>}
  </article>;
}

export default function CandidateChangeSelection({
  jobId, revision, groups, disabled, onDirtyChange, onApplied, onRejectAll, candidate, readOnly = false,
}: {
  jobId: string;
  candidate?: Candidate;
  readOnly?: boolean;
  revision: number;
  groups: CandidateChangeGroup[];
  disabled: boolean;
  onDirtyChange: (dirty: boolean) => void;
  onApplied: (detail: Candidate) => void;
  onRejectAll?: (reason?: string) => Promise<void>;
}) {
  const [drafts, setDrafts] = useState<Changes>({});
  const [preview, setPreview] = useState<BundleDiff | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [cursor, setCursor] = useState({ id: groups[0]?.id, visit: 0, which: 0, indexMode: false });
  const list = useRef<HTMLDivElement>(null);
  const visible = groups.filter(group => !onlyChanged || drafts[group.id]);
  const activeIndex = Math.max(0, visible.findIndex(group => group.id === cursor.id));
  const current = visible[activeIndex];
  const fallback = [...new Set([...(candidate?.session_ids ?? []),
    ...(candidate?.execution_provenance ?? []).flatMap(row => row.session_id ? [row.session_id] : [])])];
  function select(id: string, which = 0, indexMode = false) {
    setCursor(prev => ({ id, visit: prev.visit + 1, which, indexMode }));
  }
  useLayoutEffect(() => {
    const box = list.current;
    const item = box?.querySelector<HTMLElement>('[data-active="true"]');
    if (!item || !box) return;
    const reveal = () => {
      const parent = box.getBoundingClientRect();
      const child = item.getBoundingClientRect();
      if (child.top < parent.top || child.bottom > parent.bottom) {
        box.scrollTop += child.top - parent.top - 6;
      }
    };
    reveal();
    if (typeof ResizeObserver !== "undefined") {
      const observer = new ResizeObserver(reveal);
      observer.observe(box);
      return () => observer.disconnect();
    }
  }, [current?.id, onlyChanged]);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const dirty = Object.keys(drafts).length > 0;
  const url = `/api/skill-candidates/${encodeURIComponent(jobId)}/changes`;
  const selected: string[] = [];
  const edits: Record<string, string> = {};
  const reasons: Record<string, string> = {};
  const edited = new Set<string>();
  const allReasons: string[] = [];
  for (const group of groups) {
    const draft = drafts[group.id];
    if (draft?.vote === "reject") {
      if (draft.reason?.trim()) {
        reasons[group.id] = draft.reason.trim();
        allReasons.push(group.title + " — " + draft.reason.trim());
      }
      continue;
    }
    selected.push(group.id);
    if (draft?.texts) {
      for (const part of group.fragments ?? []) {
        const text = draft.texts?.[part.id];
        if (text !== undefined && text !== part.text) {
          edits[part.id] = text;
          edited.add(group.id);
        }
      }
    }
  }
  const emptyEdit = Object.values(edits).some(value => !value.trim());
  const rejected = groups.length - selected.length;
  const valid = Boolean(selected.length && !emptyEdit && (edited.size || rejected));

  function update(changes: Changes) {
    const next: Changes = {};
    for (const group of groups) {
      const draft = changes[group.id];
      if (draft && (draft.vote !== "accept" || hasEdits(group, draft))) next[group.id] = draft;
    }
    setDrafts(next);
    setPreview(null);
    setError("");
    if (!Object.keys(next).length) setOnlyChanged(false);
    onDirtyChange(Boolean(Object.keys(next).length));
  }

  async function submit(apply: boolean) {
    if (working || disabled || !valid || (apply && !preview?.after_tree_sha256)) return;
    setWorking(true);
    setError("");
    try {
      const body = {
        candidate_revision: revision, selected_change_ids: selected,
        ...(edited.size ? { edits } : {}),
        ...(Object.keys(reasons).length ? { rejection_reasons: reasons } : {}),
      };
      const headers = { "Content-Type": "application/json" };
      if (apply) {
        const detail = await api<Candidate>(url, {
          method: "PUT", headers, body: JSON.stringify({ ...body, preview_tree_sha256: preview?.after_tree_sha256 }),
        });
        if (mounted.current) onApplied(detail);
      } else {
        const result = await api<{ bundle_diff: BundleDiff }>(url + "/preview", {
          method: "POST", headers, body: JSON.stringify(body),
        });
        if (mounted.current) setPreview(result.bundle_diff);
      }
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : "处理所选改动失败");
    } finally {
      if (mounted.current) setWorking(false);
    }
  }

  if (!current) return null;
  const draft = drafts[current.id] ?? { vote: "accept" };
  return <div className="review-workspace">
    <div className="point-workspace-bar">
      <strong>改动要点 · {groups.length}</strong>
      <span className="hidden text-xs text-muted-foreground lg:inline">↑ ↓ 切换要点</span>
      {!readOnly && <span className="text-xs text-muted-foreground">默认保留全部要点，关联文件一起处理。</span>}
      <fieldset disabled={disabled || working} className="ml-auto flex flex-wrap items-center gap-3 text-xs">
      {!readOnly && groups.length > 1 && selected.length > 0 && <button type="button" className="text-muted-foreground hover:text-foreground"
        onClick={() => update(Object.fromEntries(groups.map(g => [g.id, { ...drafts[g.id], vote: "reject" }])))}>
        全部标为驳回
      </button>}
      {dirty && groups.length > 3 && <label className="inline-flex cursor-pointer items-center gap-1">
        <input type="checkbox" checked={onlyChanged} onChange={e => setOnlyChanged(e.target.checked)} />
        只看已调整
      </label>}
      </fieldset>
    </div>
    <div className="point-columns">
      <div ref={list} className="point-list" role="region" aria-label="改动要点"
        onKeyDown={event => {
          if (!(event.target instanceof Element) || !event.target.closest(".point-jump")) return;
          const delta = event.key === "ArrowDown" ? 1 : event.key === "ArrowUp" ? -1 : 0;
          if (!delta || !visible[activeIndex + delta]) return;
          event.preventDefault();
          select(visible[activeIndex + delta].id);
          list.current?.querySelectorAll<HTMLButtonElement>(".point-jump")[activeIndex + delta]?.focus({ preventScroll: true });
        }}>
        {groups.map((group, index) => onlyChanged && !drafts[group.id] ? null :
          <PointCard key={group.id} group={group} index={index} draft={drafts[group.id] ?? { vote: "accept" }}
            activePoint={group.id === current.id} onSelect={which => select(group.id, which)}
            disabled={disabled || working} readOnly={readOnly}
            onChange={value => update({ ...drafts, [group.id]: value })} />)}
      </div>
      <CandidatePointReader candidate={candidate} groups={groups} cursor={cursor}
        onLocate={(i, indexMode) => select(current.id, i, indexMode)}
        disabled={disabled || working} editing={draft.vote === "edit"}
        onEdit={readOnly ? undefined : editing => update({ ...drafts, [current.id]: {
          ...draft, vote: editing ? "edit" : "accept",
        } })}
        onText={(id, value) => update({ ...drafts, [current.id]: {
          ...draft, texts: { ...draft.texts, [id]: value },
        } })}
        fallback={fallback} edits={edits} index={groups.indexOf(current)}
        first={activeIndex === 0} last={activeIndex === visible.length - 1}
        onMove={delta => select(visible[activeIndex + delta].id)} />
    </div>
    {!readOnly && <fieldset disabled={disabled || working} className="min-w-0 space-y-2">
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface-subtle px-3 py-2.5">
      <p aria-live="polite" className="flex flex-wrap gap-3 text-xs font-medium tabular-nums">
        <span className="text-emerald-700">采纳 {selected.length - edited.size}</span>
        <span className="text-blue-700">修改后采纳 {edited.size}</span>
        <span className="text-destructive">驳回 {rejected}</span>
      </p>
      {dirty && <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="ghost" onClick={() => update({})}><RotateCcw size={13} />取消选择</Button>
        {!selected.length && onRejectAll ?
          <Button size="sm" variant="destructive" onClick={() => void onRejectAll(allReasons.join("\n").slice(0, 2000))}>
            驳回整个候选
          </Button>
          : <Button size="sm" variant="outline" disabled={disabled || working || !valid}
              onClick={() => void submit(false)}>预览所选改动</Button>}
      </div>}
    </div>
    {dirty && !valid && <p className="text-xs text-muted-foreground">{!selected.length
      ? "已选全部驳回，确认前候选保持不变。"
      : emptyEdit ? "修改后的正文不能为空。要移除该项，请选择驳回。" : "在右侧原文中修改后即可预览。"}</p>}
    {preview && <div className="space-y-2 rounded-xl border border-border p-3">
      <p className="text-sm font-semibold">合并预览 · 保留 {selected.length} 项</p>
      {!!rejected && <div className="text-xs leading-5 text-destructive">
        {groups.filter(g => drafts[g.id]?.vote === "reject").map(g =>
          <p key={g.id} className="[overflow-wrap:anywhere]">驳回 · {g.title}{reasons[g.id] && " — " + reasons[g.id]}</p>)}
      </div>}
      <ChangeDiff diff={preview} baseline={candidate?.current_skill_md} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">仅保存候选新修订。旧验证结果失效，正式 Skill 保持不变。</p>
        <Button size="sm" disabled={disabled || working} onClick={() => void submit(true)}>应用所选改动</Button>
      </div>
    </div>}
    {working && <p role="status" className="text-xs text-muted-foreground">正在处理所选改动…</p>}
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
    </fieldset>}
  </div>;
}
