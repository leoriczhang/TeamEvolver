import { useEffect, useState } from "react";
import { api } from "@/api/client";
import { Panel, Pill } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import EvolutionBatch from "@/features/skills/EvolutionBatch";
import type { EvolveProcessSettings } from "@/features/skills/api/client";
import ResearchOptions, { researchChanges, researchDefaults, type ResearchConfig } from "./ResearchOptions";
import ResearchReports from "./ResearchReports";

const path = "/api/skill-evolution/settings";
const limits = [
  { name: "evolution_interval_seconds", label: "自动进化间隔（秒）", fallback: 600, min: 60, max: 604800 },
  { name: "min_group_sessions", label: "最少独立会话数", fallback: 2, min: 1, max: 100 },
  { name: "min_group_users", label: "最少不同用户数", fallback: 2, min: 1, max: 100 },
  { name: "evolution_max_sessions", label: "每轮会话上限", fallback: 100, min: 1, max: 200 },
  { name: "experience_interval_seconds", label: "独立经验提炼间隔（秒）", fallback: 120, min: 30, max: 604800 },
] as const;

export default function EvolutionPolicy({ section = "run" }: { section?: "run" | "validation" | "onboarding" }) {
  const [saved, setSaved] = useState<EvolveProcessSettings>();
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [researchDraft, setResearchDraft] = useState<Partial<ResearchConfig>>({});
  const research = researchChanges(researchDefaults(saved?.evolve), researchDraft);
  const researchDirty = Object.keys(research.patch).length > 0 || !research.valid;
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const revision = saved?.revision;
  const automatic = saved?.evolve?.evolution_trigger_mode === "automatic";
  const field = (key: string, fallback: string | number, group: "evolve" | "validation" = "evolve") =>
    draft[key] ?? String(saved?.[group]?.[key] ?? fallback);
  const change = (key: string, value: string) => {
    setDraft(previous => ({ ...previous, [key]: value }));
    setNotice("");
  };

  function updateResearch(update: Partial<ResearchConfig>) {
    setNotice("");
    if (update.research_enabled === false) {
      setResearchDraft(previous => ({ research_enabled: false,
        ...(previous.research_api_key === "" ? { research_api_key: "" } : {}),
      }));
    } else {
      setResearchDraft(previous => ({ ...previous, ...update }));
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    api<EvolveProcessSettings>(path, { signal: controller.signal }).then(
      value => { if (!controller.signal.aborted) setSaved(value); },
      reason => { if (!controller.signal.aborted) setError(reason.message || "无法读取进化策略"); },
    );
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (section !== "run" || saved?.research_setup?.status !== "pending") return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    async function poll() {
      try {
        const result = await api<EvolveProcessSettings>(path, { signal: controller.signal });
        if (controller.signal.aborted) return;
        failures = 0;
        if (result.revision !== revision) {
          setError("研究设置已更新，请重新读取后再操作。");
          return;
        }
        if (result.research_setup?.status !== "pending") {
          setSaved(result);
          return;
        }
      } catch {
        if (controller.signal.aborted) return;
        if (++failures >= 3) {
          setError("暂时无法读取云端资源状态，请重新读取策略。");
          return;
        }
      }
      timer = setTimeout(poll, 4000);
    }
    timer = setTimeout(poll, 2000);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [revision, saved?.research_setup?.status, section]);

  async function save(enable = false, recheck = false) {
    if (typeof revision !== "number" || busy || (section === "run" && !research.valid)) return;
    const values = enable ? { evolution_trigger_mode: "automatic" } : draft;
    const base = Object.fromEntries(Object.entries(values).flatMap(([key, value]) => {
      const group = section === "validation" ? "validation" : "evolve";
      const next = key === "auto_evaluate" ? value === "true" :
        limits.some(item => item.name === key) ? Number(value) : value;
      return saved?.[group]?.[key] === next ? [] : [[key, next]];
    }));
    const patch = recheck ? { research_recheck: true } : section === "run" ? { ...base, ...research.patch } : base;
    if (!Object.keys(patch).length) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const value = await api<EvolveProcessSettings>(path, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ revision, [section === "validation" ? "validation" : "evolve"]: patch }),
      });
      setSaved(value);
      setDraft({});
      setResearchDraft({});
      setNotice("已保存");
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : "保存失败";
      const key = researchDraft.research_api_key;
      setError(key ? message.split(key).join("[已隐藏]") : message);
    } finally { setBusy(false); }
  }

  const retry = () => {
    setError(""); setNotice(""); setSaved(undefined); setDraft({}); setResearchDraft({}); setReload(value => value + 1);
  };
  const unavailable = typeof revision !== "number";
  const status = <>
    {error && <div className="flex flex-wrap items-center gap-2 text-sm text-destructive" role="alert">
      <span>{error}</span><Button size="sm" variant="outline" type="button" disabled={busy} onClick={retry}>重新读取策略</Button>
    </div>}
    {!saved && !error && <p role="status" className="text-sm text-muted-foreground">正在读取当前租户策略…</p>}
    {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
  </>;

  if (section === "onboarding") return <div className="space-y-2">
    <p className="text-sm text-muted-foreground">此开关作用于当前租户。开启后，符合现有策略的会话会进入进化；不会改动验证或发布策略。</p>
    {status}
    {saved && <div className="flex items-center gap-3">
      <Pill tone={automatic ? "green" : "gray"}>{automatic ? "自动进化已开启" : "当前仅手动触发"}</Pill>
      {!automatic && <Button size="sm" disabled={busy || unavailable} onClick={() => void save(true)}>
        {busy ? "开启中…" : "开启自动进化"}
      </Button>}
    </div>}
  </div>;

  const run = section === "run";
  return <div className={run ? "mx-auto max-w-[1100px] space-y-5 p-5" : ""}>
    <Panel title={run ? "自动进化与会话门槛" : "验证与发布策略"}>
      <form className="space-y-4 p-4" onSubmit={event => { event.preventDefault(); void save(); }}>
        {saved && <fieldset disabled={busy || unavailable} className="grid gap-4 sm:grid-cols-2">
          {run ? <>
            <label className="flex min-w-0 items-center justify-between gap-3 rounded-lg border border-accent p-4 sm:col-span-2">
              <span><strong className="block text-sm">自动 Skill 进化</strong>
                <span className="text-xs text-muted-foreground">有符合条件的会话时按设定间隔触发。</span></span>
              <input type="checkbox" aria-label="自动 Skill 进化" className="size-4 shrink-0 accent-accent"
                checked={field("evolution_trigger_mode", "manual") === "automatic"}
                onChange={event => change("evolution_trigger_mode", event.target.checked ? "automatic" : "manual")} />
            </label>
            <label className="text-sm">经验提炼触发方式
              <select className="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                value={field("experience_trigger_mode", "inherit")} onChange={event => change("experience_trigger_mode", event.target.value)}>
                <option value="inherit">跟随自动进化</option>
                <option value="manual">仅手动提炼</option>
                <option value="automatic">独立定时提炼</option>
              </select>
            </label>
            {limits.map(item => <label className="text-sm" key={item.name}>{item.label}
              <Input className="mt-1" type="number" min={item.min} max={item.max} required
                value={field(item.name, item.fallback)} onChange={event => change(item.name, event.target.value)} />
            </label>)}
            <ResearchOptions settings={research} saved={saved} onChange={updateResearch}
              dirty={researchDirty || !!Object.keys(draft).length} onRecheck={() => void save(false, true)} />
          </> : <>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={field("auto_evaluate", "false", "validation") === "true"}
                onChange={event => change("auto_evaluate", String(event.target.checked))} />自动提交验证
            </label>
            <label className="text-sm">验证通过后
              <select className="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                value={field("publish_mode", "manual", "validation")} onChange={event => change("publish_mode", event.target.value)}>
                <option value="manual">人工审核发布</option>
                <option value="automatic">自动发布</option>
              </select>
            </label>
          </>}
        </fieldset>}
        <div className="flex flex-wrap items-center gap-3">
          {saved && <Button type="submit"
            disabled={busy || unavailable || (run && !research.valid) || (!Object.keys(draft).length && !researchDirty)}>
            {busy ? "保存中…" : run ? "保存运行策略" : "保存验证与发布策略"}
          </Button>}
          {status}
          {run && researchDirty && !error && !busy && <p className="text-xs text-muted-foreground">
            研究设置将在保存后生效。
          </p>}
        </div>
      </form>
    </Panel>
    {run && saved && revision !== undefined && <ResearchReports revision={revision} deep={saved.evolve?.research_depth === "deep"}
      enabled={saved.evolve?.research_enabled === true && (!saved.research_setup || saved.research_setup.status === "ready")} dirty={busy || researchDirty} />}
    {run && saved && <EvolutionBatch active revision={revision ?? 0} pendingSettings={researchDirty || busy} />}
  </div>;
}
