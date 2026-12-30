import { useEffect, useState } from "react";
import { Cloud, ExternalLink } from "lucide-react";
import { arkBaseUrls } from "@/components/ArkPlatformSelect";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { maConnections } from "@/features/ma/api/client";
import type { EvolveProcessSettings } from "@/features/skills/api/client";
import type { ResearchConfig } from "./ResearchOptions";

const idPattern = /^[A-Za-z0-9][A-Za-z0-9_-]{0,199}$/;

export function agentError(value: ResearchConfig) {
  if (!value.research_enabled) return "";
  if (value.research_model_id.trim() && !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$/.test(value.research_model_id.trim()))
    return "请填写有效的模型 ID 或接入点 ID。";
  if (value.research_binding === "manual" && (!value.research_agent_id.trim() || !value.research_environment_id.trim()))
    return "请填写研究专用 Agent ID 和 Environment ID。";
  if (value.research_binding === "manual" && ![value.research_agent_id, value.research_environment_id].every(id => idPattern.test(id.trim())))
    return "ID 需以字母或数字开头，仅包含英文字母、数字、下划线和短横线，最长 200 个字符。";
  if (value.research_connection_id) return "";
  if (value.research_api_key && !/^[!-~]{1,8192}$/.test(value.research_api_key))
    return "请检查 ARK API Key，不能包含空格或非英文字符。";
  if (value.research_api_key === "") return "移除专用 Key 时请同时关闭研究，或改用 MA 连接。";
  if (!(value.research_api_key ?? value.research_api_key_configured))
    return "请填写 ARK API Key 或选择一个已启用的北京 MA 连接。";
  return "";
}

type Connection = { id: string; name: string };
type Controls = { value: ResearchConfig; onChange: (update: Partial<ResearchConfig>) => void };

export function RemoveKey({ value, onChange }: Controls) {
  const removing = value.research_api_key === "";
  if (!value.research_api_key_configured) return null;
  return <Button type="button" size="sm" variant="outline" className="shrink-0"
    onClick={() => onChange({ research_api_key: removing ? undefined : "" })}>
    {removing ? "撤销移除" : "移除专用 Key"}
  </Button>;
}

const models = ["doubao-seed-evolving", "doubao-seed-2-1-lite-260915", "doubao-seed-2-1-pro-260915", "doubao-seed-2-1-turbo-260628",
  "deepseek-v4-pro-ga-260813", "deepseek-v4-1-flash-261214", "glm-5-3-flash-260828"];

export default function ResearchAgent({ value, onChange, saved, dirty, onRecheck }: Controls & {
  saved: EvolveProcessSettings; dirty: boolean; onRecheck: () => void;
}) {
  const auto = value.research_binding === "auto";
  const setup = auto && saved.evolve.research_enabled && saved.research_setup;
  const defaultModel = auto ? saved.research_default_model || models[0] : "沿用已有 Agent 模型";
  const [connections, setConnections] = useState<Connection[]>();
  const [failed, setFailed] = useState(false);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    async function load() {
      setFailed(false);
      const rows: Connection[] = [];
      const pages = new Set<string>();
      let after = "";
      try {
        do {
          pages.add(after);
          const data = await maConnections(after, signal);
          if (signal.aborted) return;
          for (const { connection_id, config, enabled, status } of data.connections) {
            if (enabled && status !== "paused" && config?.ma_credential_configured && config.provider === "volcengine-managed-agents"
                && config.ma_base_url === arkBaseUrls.volcengine)
              rows.push({ id: connection_id, name: config.display_name || connection_id });
          }
          after = data.next_after ?? "";
        } while (after && !pages.has(after));
        setConnections(rows);
      } catch {
        if (!signal.aborted) setFailed(true);
      }
    }
    void load();
    return () => controller.abort();
  }, [reload]);

  const chosen = value.research_connection_id;
  const missing = !!chosen && !connections?.some(item => item.id === chosen);
  const issue = agentError(value);
  const removing = value.research_api_key === "";

  return <fieldset className="min-w-0 space-y-3 rounded-lg border border-border bg-muted/20 p-3.5">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="flex items-center gap-2 font-semibold">
        <Cloud className="size-4 text-accent" aria-hidden />火山方舟 Managed Agents · 北京
      </h4>
      <a href="https://ark.volcengine.com/region:cn-beijing/docs/build-research-workbench"
        target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-accent hover:underline">
        研究工作台指南<ExternalLink className="size-3" aria-hidden />
      </a>
    </div>
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-[13px]">
      <label className="flex items-center gap-2"><input type="radio" name="research_binding" checked={auto}
        className="accent-accent" onChange={() => onChange({ research_binding: "auto" })} />自动创建或复用</label>
      <label className="flex items-center gap-2"><input type="radio" name="research_binding" checked={!auto}
        className="accent-accent" onChange={() => onChange({ research_binding: "manual" })} />手动指定已有资源</label>
    </div>
    {auto && <p className="text-xs text-muted-foreground">
      只需提供 Ark Key。保存后 TE 会在北京区域复用本租户专用的研究 Agent 和云环境，缺少时自动创建。仅启用网页检索与读取。
    </p>}
    <div className="grid items-start gap-3 md:grid-cols-2">
      <label className="min-w-0 space-y-1.5"><span>调用凭证</span>
        <select className="block h-9 w-full truncate rounded-md border border-input bg-background px-2"
          value={chosen} onChange={event => onChange({
            research_connection_id: event.target.value, research_api_key: removing ? "" : undefined,
          })}>
          <option value="">专用 ARK API Key</option>
          {missing && <option disabled value={chosen}>{chosen}（{!connections && !failed ? "读取中" : "当前不可用"}）</option>}
          {connections?.map(connection => <option key={connection.id} value={connection.id}>
            复用连接 · {connection.name}
          </option>)}
        </select>
      </label>
      {chosen ? <div className="space-y-2 text-xs leading-relaxed text-muted-foreground md:pt-6">
        <p>仅复用连接凭证。云端任务使用上方指定的研究 Agent 和环境。</p>
        {value.research_api_key_configured && <div className="flex flex-wrap items-center gap-2">
          {removing ? "保存后移除专用 Key" : "专用 Key 已保留"}
          <RemoveKey value={value} onChange={onChange} />
        </div>}
      </div> : <div className="min-w-0 space-y-1.5">
        <label className="flex flex-wrap items-center gap-2" htmlFor="research-ark-key">
          <span>ARK API Key</span>
          <span className="text-xs text-muted-foreground">
            {removing ? "保存后移除" : value.research_api_key ? "保存后更新" : value.research_api_key_configured ? "已配置" : ""}
          </span>
        </label>
        <div className="flex items-center gap-2">
          <Input id="research-ark-key" className="min-w-0" type="password" autoComplete="new-password"
            aria-label="ARK API Key" value={value.research_api_key ?? ""} maxLength={8192} disabled={removing}
            placeholder={value.research_api_key_configured ? "留空保留已保存的凭证" : "由服务端加密保存"}
            onChange={e => onChange({ research_api_key: e.target.value.trim() || undefined })} />
          <RemoveKey value={value} onChange={onChange} />
        </div>
      </div>}
    </div>
    {!auto && <div className="grid items-start gap-3 md:grid-cols-2">
      <label className="min-w-0 space-y-1.5"><span>研究 Agent ID</span>
        <Input value={value.research_agent_id} onChange={e => onChange({ research_agent_id: e.target.value })}
          placeholder="填写研究专用 Agent ID" autoComplete="off" maxLength={200} />
      </label>
      <label className="min-w-0 space-y-1.5"><span>Environment ID</span>
        <Input value={value.research_environment_id} onChange={e => onChange({ research_environment_id: e.target.value })}
          placeholder="填写对应环境 ID" autoComplete="off" maxLength={200} />
      </label>
    </div>}
    <div className="space-y-1.5">
      <label htmlFor="research-model">研究模型</label>
      <Input id="research-model" list="research-model-list" autoComplete="off" maxLength={128}
        value={value.research_model_id} onChange={e => onChange({ research_model_id: e.target.value })}
        placeholder={defaultModel} />
      <datalist id="research-model-list">{models.map(m => <option value={m} key={m} />)}</datalist>
      <p className="text-xs leading-relaxed text-muted-foreground">留空使用{auto ? "默认模型 " + defaultModel : "已有 Agent 的模型"}。
        可选填 MA 支持的模型或接入点 ID，仅影响新研究会话。实际可用范围以方舟授权为准。</p>
    </div>
    {setup && <div className="space-y-2 rounded-md border bg-background p-3 text-xs" role="status">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className={setup.status === "failed" ? "text-destructive" : "font-semibold"}>
          {setup.status === "pending" ? "正在准备云端资源" : setup.status === "ready" ? "云端资源已就绪" : "需检查云端资源"}
        </span>
        {setup.status !== "pending" && <Button disabled={dirty} size="sm" type="button" variant="outline"
          onClick={onRecheck}>重新检查</Button>}
      </div>
      <p className="text-muted-foreground">{setup.message}</p>
      {setup.agent_id && <p className="break-all font-mono">{setup.agent_id} · {setup.environment_id}</p>}
    </div>}
    {failed && <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      暂时无法读取 MA 连接列表，可使用专用 Key。
      <Button type="button" variant="outline" size="sm" onClick={() => setReload(n => n + 1)}>重试读取连接</Button>
    </div>}
    {missing && !!connections && <p className="text-xs text-destructive" role="alert">已选的 MA 连接不可用，请重新选择凭证。</p>}
    {issue && <p className="text-xs text-muted-foreground">{issue}</p>}
    <p className="text-xs leading-relaxed text-muted-foreground">
      {!auto && "请使用研究专用 Agent 和环境，启用网页搜索与读取工具，移除业务凭证和写入权限。"}
      TE 会将必要的脱敏会话片段、Skill 结构、目标与补充要求发送至云端。方舟调用可能产生费用。
    </p>
  </fieldset>;
}
