import { BookOpen, CodeXml, Globe, Link2, Telescope } from "lucide-react";
import { Pill } from "@/components/common";
import { Textarea } from "@/components/ui/textarea";
import ResearchAgent, { agentError, RemoveKey } from "./ResearchAgent";
import type { EvolveProcessSettings } from "@/features/skills/api/client";

const sources = [
  { id: "web", name: "公开网页", icon: Globe, detail: "官方文档、教程与案例" },
  { id: "projects", name: "开源项目", icon: CodeXml, detail: "项目说明与实现思路" },
  { id: "papers", name: "研究论文", icon: BookOpen, detail: "研究方法与适用条件" },
  { id: "references", name: "会话参考链接", icon: Link2, detail: "用户提供的公开 Demo 和资料" },
];

export type ResearchConfig = {
  research_enabled: boolean;
  research_sources: string[];
  research_binding: "auto" | "manual";
  research_goal: string;
  research_model_id: string;
  research_depth: "standard" | "deep";
  research_connection_id: string;
  research_agent_id: string;
  research_environment_id: string;
  research_api_key_configured: boolean;
  research_api_key?: string;
};

export function researchDefaults(evolve: EvolveProcessSettings["evolve"] = {}): ResearchConfig {
  return {
    research_enabled: evolve.research_enabled === true,
    research_connection_id: typeof evolve.research_connection_id === "string" ? evolve.research_connection_id : "",
    research_agent_id: typeof evolve.research_agent_id === "string" ? evolve.research_agent_id : "",
    research_environment_id: typeof evolve.research_environment_id === "string" ? evolve.research_environment_id : "",
    research_api_key_configured: evolve.research_api_key_configured === true,
    research_sources: Array.isArray(evolve.research_sources) ? evolve.research_sources : ["web", "projects", "papers"],
    research_binding: evolve.research_binding === "manual" ||
      (!evolve.research_binding && (evolve.research_agent_id || evolve.research_environment_id)) ? "manual" : "auto",
    research_goal: typeof evolve.research_goal === "string" ? evolve.research_goal : "",
    research_model_id: typeof evolve.research_model_id === "string" ? evolve.research_model_id : "",
    research_depth: evolve.research_depth === "deep" ? "deep" : "standard",
  };
}

export function researchChanges(saved: ResearchConfig, draft: Partial<ResearchConfig>) {
  const value = { ...saved, ...draft };
  const goal = value.research_goal.trim();
  const invalid = value.research_enabled && (Array.from(goal).length > 1000 ||
    /(?:api[_ -]?key|access[_ -]?token|password|密码|密钥|口令)\s*[:=：]|bearer\s+|\S+@\S+\.\S+/i.test(goal))
    ? "限 1000 字，请移除邮箱和凭证。" : "";
  const next = { ...value, research_goal: goal, research_model_id: value.research_model_id.trim(),
    research_agent_id: value.research_agent_id.trim(), research_environment_id: value.research_environment_id.trim() };
  const patch = Object.fromEntries(Object.entries(next).filter(([key, entry]) =>
    key !== "research_api_key_configured" && entry !== undefined && JSON.stringify(entry) !== JSON.stringify(saved[key as keyof ResearchConfig])));
  return { value, invalid, patch, valid: !invalid && !agentError(value) && (!value.research_enabled || !!value.research_sources.length) };
}

export default function ResearchOptions({ settings, saved, onRecheck, dirty, onChange }: {
  settings: ReturnType<typeof researchChanges>;
  saved: EvolveProcessSettings;
  onRecheck: () => void;
  dirty: boolean;
  onChange: (next: Partial<ResearchConfig>) => void;
}) {
  const { value, invalid } = settings;
  const selected = value.research_sources;

  function toggleSource(id: string) {
    const enabled = !selected.includes(id);
    onChange({
      research_sources: enabled ? [...selected, id] : selected.filter(source => source !== id),
    });
  }

  return <section aria-label="深度研究设置" className="min-w-0 rounded-xl border border-border sm:col-span-2">
    <label className="flex cursor-pointer items-center justify-between gap-4 p-4">
      <span className="space-y-1">
        <span className="flex items-center gap-2 font-semibold">
          <Telescope className="size-4 text-accent" aria-hidden />深度研究<Pill tone="purple">高级</Pill>
        </span>
        <span className="block text-xs leading-relaxed text-muted-foreground">
          由方舟 MA 在云端检索、分析和生成报告。新建或改进 Skill 仍需满足团队证据门槛。
        </span>
      </span>
      <input type="checkbox" aria-label="深度研究" checked={value.research_enabled}
        className="size-4 shrink-0 accent-accent" onChange={event => onChange({ research_enabled: event.target.checked })} />
    </label>
    {!value.research_enabled && value.research_api_key_configured && <div className="flex flex-wrap items-center gap-2 border-t px-4 py-2 text-xs text-muted-foreground">
      {value.research_api_key === "" ? "保存后移除专用 Key" : "关闭云端研究时，专用 Key 默认保留。"}
      <RemoveKey value={value} onChange={onChange} />
    </div>}
    {value.research_enabled && <div className="space-y-5 border-t p-4 text-sm">
      <ResearchAgent value={value} onChange={onChange} saved={saved} onRecheck={onRecheck} dirty={dirty} />
      <div className="min-w-0 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <label className="font-semibold" htmlFor="research-goal">目标与验收标准</label>
          <span className="text-xs tabular-nums text-muted-foreground">{Array.from(value.research_goal).length} / 1000</span>
        </div>
        <Textarea id="research-goal" rows={3} value={value.research_goal} aria-invalid={!!invalid}
          onChange={event => onChange({ research_goal: event.target.value })}
          placeholder="例如：让客户在 10 秒内看懂产品价值。先用前后对比展示变化，再介绍功能。换一组素材后，首屏仍应清楚传达变化。"/>
        {invalid && <p role="alert" className="text-xs text-destructive">{invalid}</p>}
        <p className="text-xs leading-relaxed text-muted-foreground">
          可以直接贴公开网页或 Demo 链接。留空时由 MA 根据会话反馈推导目标。内容会发送至方舟，请勿填写私密信息。
        </p>
      </div>
      <fieldset className="min-w-0 space-y-2">
        <legend className="mb-1 font-semibold">研究来源</legend>
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
          {sources.map(({ id, name, detail, icon: Icon }) => {
            const checked = selected.includes(id);
            return <label key={id} className={`flex cursor-pointer gap-2 rounded-lg border p-3 transition-colors ${checked
              ? "border-accent/50 bg-accent/5" : "border-border hover:bg-muted"}`}>
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-2 text-[13px] font-semibold">
                  <Icon className="size-4" aria-hidden />{name}
                </span>
                <span className="mt-1 block text-xs text-muted-foreground">{detail}</span>
              </span>
              <input type="checkbox" aria-label={name} checked={checked} className="size-4 shrink-0 accent-accent"
                onChange={() => toggleSource(id)} />
            </label>;
          })}
        </div>
        {!selected.length && <p role="alert" className="text-xs text-destructive">请至少选择一种研究来源，或关闭深度研究。</p>}
      </fieldset>

      <fieldset>
        <legend className="mb-2 font-semibold">研究深度</legend>
        <div className="flex flex-wrap gap-x-6 gap-y-2 text-[13px]">
          {(["standard", "deep"] as const).map(depth => <label key={depth} className="flex items-center gap-2">
            <input type="radio" name="research_depth" value={depth} checked={value.research_depth === depth}
              onChange={() => onChange({ research_depth: depth })} className="accent-accent" />
            {depth === "standard" ? "标准 · 快速提炼" : "深入 · 逐题取证、独立复核并按需补查"}
          </label>)}
        </div>
      </fieldset>
      <p className="text-xs leading-relaxed text-muted-foreground">
        {value.research_depth === "deep" && "TE 不限制研究时长、轮数和用量，方舟按实际使用计费。"}
        启用自动进化后，单条纠正也可触发云端研究。可在研究报告中停止任务。
      </p>
    </div>}
  </section>;
}
