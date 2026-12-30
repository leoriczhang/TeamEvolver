import { useState } from "react";
import { api } from "@/api/client";
import { Button } from "@/components/ui/button";

type Edit = { ids: number[]; title: string; text: string; before: string };
type Preview = {
  status: "preview" | "staged"; preview: string; candidate_id?: string; candidate_revision?: number;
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
        body: JSON.stringify({ job_id: job, revision, ...(apply ? { preview: value?.preview } : {}) }),
      });
      setValue(response);
      if (response.status === "staged") refresh(job);
    } catch (reason) {
      setValue(undefined);
      setError(reason instanceof Error ? reason.message : "无法生成候选，请刷新后重试。");
    } finally {
      setBusy(false);
    }
  }

  return <div className={value ? "w-full space-y-3 rounded-md border p-3" : "space-y-2"}>
    {value && <>
      <div className="font-semibold">{value.skill_name} · SKILL.md</div>
      <p>{value.findings} 条建议将写成 {value.changes} 项修改。{value.candidate_id
        ? "合入已有候选并保留其他改动，原评估结果会重置。" : "将创建待审候选。"}不会发布。</p>
      {value.pinned && <p>将基于候选保存的 MA 版本 v{value.base_version} 编辑，发布前需核对云端版本。</p>}
      <ol className="max-h-80 space-y-3 overflow-auto rounded bg-muted/40 p-3">
        {value.edits?.map(edit => <li key={edit.ids.join("-")}>
          <strong>{edit.title}</strong> <span className="text-xs text-muted-foreground">建议 {edit.ids.join("、")}</span>
          <p className="break-words">{edit.text}</p>
        </li>)}
      </ol>
    </>}
    <div className="flex gap-2">
      <Button size="sm" type="button" disabled={busy || !enabled} variant={value ? "default" : "outline"}
        onClick={() => void submit(!!value)}>
        {busy ? "处理中…" : !value ? "预览 Skill 修改" : value.candidate_id ? "合入待审候选" : "生成进化候选"}
      </Button>
      {value && <Button size="sm" type="button" variant="ghost" disabled={busy}
        onClick={() => setValue(undefined)}>取消</Button>}
    </div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </div>;
}
