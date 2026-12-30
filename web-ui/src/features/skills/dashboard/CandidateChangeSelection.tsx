import { api } from "@/api/client";
import UnifiedDiffView from "@/components/UnifiedDiffView";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Check, ChevronDown, PencilLine, RotateCcw, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { BundleDiff, Candidate, CandidateChangeGroup } from "../api/client";
import { readableExperienceLinks } from "../experiencePaths";

function ChangeDiff({ diff }: { diff: BundleDiff }) {
  return <div className="space-y-2">
    {(diff.files ?? []).filter(file => file.status !== "unchanged").map(file =>
      <div key={file.path} className="text-xs">
        <p className="mb-1 font-mono break-all">{file.path} · {
          file.status === "added" ? "新增" : file.status === "deleted" ? "删除" : "修改"
        }</p>
        {file.diff ? <UnifiedDiffView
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

function PointCard({ group, index, draft, onChange }: {
  group: CandidateChangeGroup;
  index: number;
  draft: Draft;
  onChange: (draft: Draft) => void;
}) {
  const fragments = group.fragments ?? [];
  const editable = fragments.filter(f => f.text !== undefined);
  const notes = fragments.filter(f => f.path.startsWith("references/experience/"));
  const type = fragments.length && notes.length === fragments.length ? "参考经验"
    : group.paths.length > 1 ? "关联改动" : group.paths[0] === "SKILL.md" ? "技能正文" : "配套文件";
  const { vote } = draft;
  const modified = editable.some(f => draft.texts?.[f.id] !== undefined && draft.texts[f.id] !== f.text);
  const status = (editable[0] ?? fragments[0])?.status;
  const action = status === "added" ? "新增" : status === "deleted" ? "删除" : "调整";
  const tone = vote === "reject" ? "border-destructive/30 bg-destructive/[0.025]"
    : vote === "edit" || modified ? "border-blue-300 bg-blue-50/30" : "border-border bg-white";
  const option = "inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-md px-2 text-xs font-medium " +
    "focus-within:ring-2 focus-within:ring-blue-400 hover:bg-white disabled:cursor-not-allowed";
  const active = "bg-white shadow-sm ring-1 ring-border";
  return <article className={`min-w-0 rounded-xl border p-3 ${tone}`} aria-label={group.title}>
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="flex min-w-0 flex-[1_1_240px] items-start gap-2">
        <span className="mt-0.5 font-mono text-xs tabular-nums text-muted-foreground">
          {String(index + 1).padStart(2, "0")}
        </span>
        <div className="min-w-0">
          <h4 className="text-sm font-semibold leading-5 [overflow-wrap:anywhere]">{group.title}</h4>
          <p className="mt-1 text-xs text-muted-foreground">
            {action}{type}{modified && vote !== "reject" && <span className="ml-2 text-blue-700">已修改</span>}
            {group.reason && <span className="ml-2 [overflow-wrap:anywhere]">{group.reason}</span>}
          </p>
        </div>
      </div>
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
          onClick={() => onChange({ ...draft, vote: "edit" })}><PencilLine size={13} />修改</button>}
      </div>
    </div>
    {modified && vote === "accept" && <div className="mt-2 space-y-1">
      {editable.filter(f => draft.texts?.[f.id] !== undefined).map(f =>
        <p key={f.id} className="line-clamp-2 whitespace-pre-wrap text-xs leading-5 [overflow-wrap:anywhere]">
          {draft.texts?.[f.id]}
        </p>)}
      <button type="button" className="text-xs underline" onClick={() => onChange({ vote: "accept" })}>恢复候选原文</button>
    </div>}
    {vote === "edit" && <div className="mt-3 space-y-3">
      {editable.map(part => <label key={part.id} className="block text-xs text-muted-foreground">
        <span className="[overflow-wrap:anywhere]">{part.path}{editable.length > 1 ? " · " + part.id : ""}</span>
        {part.status === "deleted" && <span className="ml-2">基于原文修改，保存后将保留修改后的内容。</span>}
        <Textarea className="mt-1.5 max-h-96 min-h-32 resize-y font-mono leading-relaxed"
          aria-label={`修改 ${group.title} · ${part.id}`} value={draft.texts?.[part.id] ?? part.text}
          onChange={e => onChange({ ...draft, texts: { ...draft.texts, [part.id]: e.target.value } })} />
      </label>)}
      <div className="flex flex-wrap items-center justify-between gap-1 text-xs text-muted-foreground">
        <span>保留 Markdown 格式。修改后随本次选择一起保存。</span>
        <button type="button" className="text-foreground underline" onClick={() => onChange({ vote: "accept" })}>
          恢复候选原文
        </button>
      </div>
    </div>}
    {vote === "reject" && <label className="mt-2 block text-xs text-muted-foreground">
      <span>驳回原因（选填）</span>
      <Textarea className="mt-1.5 min-h-14" value={draft.reason ?? ""} maxLength={2000}
        aria-label={`驳回原因 · ${group.title}`} placeholder="说明这条为什么不适用，供下一轮进化参考"
        onChange={e => onChange({ ...draft, reason: e.target.value })} />
    </label>}
    <details className="group mt-2 text-xs">
      <summary className="flex cursor-pointer list-none items-center gap-1 text-muted-foreground hover:text-foreground">
        <ChevronDown size={14} className="-rotate-90 group-open:rotate-0" />
        查看原始差异 · {group.paths.length} 个文件
      </summary>
      <div className="mt-2"><ChangeDiff diff={group.diff} /></div>
    </details>
  </article>;
}

export default function CandidateChangeSelection({
  jobId, revision, groups, disabled, onDirtyChange, onApplied, onRejectAll,
}: {
  jobId: string;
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
    const next = Object.fromEntries(Object.entries(changes).filter(([, d]) => d.vote !== "accept" || d.texts));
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

  return <fieldset className="mb-4 min-w-0 space-y-3" disabled={disabled || working}>
    <legend className="text-sm font-semibold">逐项审阅 · {groups.length} 项</legend>
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
      <p>默认保留全部要点。驳回会还原对应的原文，关联文件一起处理。</p>
      {groups.length > 1 && selected.length > 0 && <button type="button" className="underline"
        onClick={() => update(Object.fromEntries(groups.map(g => [g.id, { ...drafts[g.id], vote: "reject" }])))}>
        全部标为驳回
      </button>}
      {dirty && groups.length > 3 && <label className="inline-flex cursor-pointer items-center gap-1">
        <input type="checkbox" checked={onlyChanged} onChange={e => setOnlyChanged(e.target.checked)} />
        只看已调整
      </label>}
    </div>
    <div className="max-h-[min(60vh,680px)] space-y-2 overflow-auto pr-1">
      {groups.map((group, index) => onlyChanged && !drafts[group.id] ? null :
        <PointCard key={group.id} group={group} index={index} draft={drafts[group.id] ?? { vote: "accept" }}
          onChange={value => update({ ...drafts, [group.id]: value })} />)}
    </div>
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
      : emptyEdit ? "修改后的正文不能为空。要移除该项，请选择驳回。" : "修改正文后即可预览，或点采纳恢复原文。"}</p>}
    {preview && <div className="space-y-2 rounded-xl border border-border p-3">
      <p className="text-sm font-semibold">合并预览 · 保留 {selected.length} 项</p>
      {!!rejected && <div className="text-xs leading-5 text-destructive">
        {groups.filter(g => drafts[g.id]?.vote === "reject").map(g =>
          <p key={g.id} className="[overflow-wrap:anywhere]">驳回 · {g.title}{reasons[g.id] && " — " + reasons[g.id]}</p>)}
      </div>}
      <ChangeDiff diff={preview} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs text-muted-foreground">仅保存候选新修订。旧验证结果失效，正式 Skill 保持不变。</p>
        <Button size="sm" disabled={disabled || working} onClick={() => void submit(true)}>应用所选改动</Button>
      </div>
    </div>}
    {working && <p role="status" className="text-xs text-muted-foreground">正在处理所选改动…</p>}
    {error && <p role="alert" className="text-xs text-destructive">{error}</p>}
  </fieldset>;
}
