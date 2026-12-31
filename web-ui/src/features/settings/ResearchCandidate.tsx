import { useState } from "react";
import { api } from "@/api/client";
import { Button } from "@/components/ui/button";

type Edit = { ids: number[]; title: string; text: string; before?: string; section?: string };
type Preview = {
  status: "placement" | "preview" | "staged"; preview?: string; sections?: string[]; candidate_id?: string; candidate_revision?: number;
  overlaps?: Array<{ edit: number; line: number }>;
  changes: number; findings: number; skill_name: string; pinned: boolean; base_version: number; edits?: Edit[];
};

function candidateLink(id: string) {
  const params = new URLSearchParams({ view: "candidates", candidate: id });
  const tenant = new URLSearchParams(location.search).get("tenant");
  if (tenant) params.set("tenant", tenant);
  return "?" + params;
}

export default function ResearchCandidate({ job, revision, candidate, enabled, refresh }: {
  job: string; revision: number; candidate?: string; enabled: boolean; refresh: (job: string) => void;
}) {
  const [value, setValue] = useState<Preview>();
  const [manual, setManual] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const id = candidate || (value?.status === "staged" && value.candidate_id);
  if (id) return <a className="inline-flex min-h-8 items-center font-semibold text-accent underline underline-offset-2"
    href={candidateLink(id)}>查看进化候选</a>;

  async function submit(apply: boolean) {
    if (busy || !enabled) return;
    setBusy(true);
    setError("");
    try {
      const response = await api<Preview>("/api/skill-evolution/research/candidate", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: job, revision, ...(manual ? { edits: value?.edits } : {}), ...(apply ? { preview: value?.preview } : {}) }),
      });
      setValue({ ...response, sections: response.sections?.length ? response.sections : value?.sections });
      if (response.status === "staged") refresh(job);
    } catch (reason) {
      if (!manual) setValue(undefined);
      setError(reason instanceof Error ? reason.message : "无法生成候选，请刷新后重试。");
    } finally {
      setBusy(false);
    }
  }

  const placing = value?.status === "placement";
  function revise(index: number, patch: Partial<Edit>) {
    if (!value) return;
    setError("");
    setValue({ ...value, status: "placement", preview: undefined,
      edits: value.edits?.map((row, i) => i === index ? { ...row, ...patch } : row) });
    setManual(true);
  }

  return <div className={value ? "w-full space-y-3 rounded-md border p-3" : "space-y-2"}>
    {value && <>
      <div className="font-semibold">{value.skill_name} · SKILL.md</div>
      {placing ? <p>核对写入位置和新增做法后重新预览。</p> : <p>{value.findings} 条建议将写成 {value.changes} 项修改。{value.candidate_id
        ? "合入已有候选并保留其他改动，原评估结果会重置。" : "将创建待审候选。"}不会发布。</p>}
      {value.pinned && <p>将基于候选保存的 MA 版本 v{value.base_version} 编辑，发布前需核对云端版本。</p>}
      <ol className="max-h-80 space-y-3 overflow-auto rounded bg-muted/40 p-3">
        {value.edits?.map((edit, i) => <li key={edit.ids.join("-")}>
          <strong>{edit.title}</strong> <span className="text-xs text-muted-foreground">建议 {edit.ids.join("、")}</span>
          {value.overlaps?.filter(hit => hit.edit === i).map(hit => <p key={hit.line} className="my-1 text-amber-700">
            第 {hit.line} 行有相似操作。请改写为可独立核验的新增做法，或取消此次写入。
          </p>)}
          {placing ? <textarea aria-label={edit.title + "操作正文"} className="my-1 w-full rounded border bg-background p-1.5"
            value={edit.text} disabled={busy} onChange={e => revise(i, { text: e.target.value })} />
            : <p className="break-words">{edit.text}</p>}
          {!!value.sections?.length && <label className="mt-1 flex items-center gap-2 text-xs">
            写入章节
            <select value={edit.section || ""} disabled={busy} aria-label={edit.title + "写入章节"}
              className="min-w-0 max-w-full rounded border bg-background p-1"
              onChange={e => revise(i, { section: e.target.value })}>
              <option value="">选择章节</option>
              {value.sections.map(label => <option key={label} value={label}>{label}</option>)}
            </select>
          </label>}
        </li>)}
      </ol>
    </>}
    <div className="flex gap-2">
      <Button size="sm" type="button" disabled={busy || !enabled || (placing &&
        (!manual || value.edits?.some(edit => !edit.text.trim() || (!!value.sections?.length && !edit.section))))}
        variant={value ? "default" : "outline"}
        onClick={() => void submit(value?.status === "preview")}>
        {busy ? "处理中…" : (!value || placing) ? "预览 Skill 修改" : value.candidate_id ? "合入待审候选" : "生成进化候选"}
      </Button>
      {value && <Button size="sm" type="button" variant="ghost" disabled={busy}
        onClick={() => { setManual(false); setValue(undefined); }}>取消</Button>}
    </div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </div>;
}
