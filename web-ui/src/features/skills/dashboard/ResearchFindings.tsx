import type { Candidate } from "../api/client";

const kinds: Record<string, string> = {
  web: "网页", project: "开源项目", paper: "论文", reference: "参考链接", attachment: "归档附件", visual: "画面分析",
};

export function safeLink(raw: string) {
  if (!raw) return;
  try {
    const url = new URL(raw);
    if (["http:", "https:"].includes(url.protocol) && !url.username && !url.password && !url.port
      && url.hostname.includes(".") && !/(^|\.)((localhost|local|internal|corp|intranet|lan)(\.|$))|^\[|^\d+\./i.test(url.hostname)) return url;
  } catch { /* Keep malformed sources readable without linking to them. */ }
}

export default function ResearchFindings({ rows, inline = false, cloud = false }: {
  rows: Candidate["external_research"]; inline?: boolean; cloud?: boolean;
}) {
  if (!rows?.length) return null;
  const evidence = <>
    <p className="mt-2 text-xs text-muted-foreground">
      {cloud ? "来源、摘录和分析由方舟 MA 返回。" : ""}请核对原始来源，并用真实会话回放验证建议。
    </p>
    {rows.map((source, index) => {
      const link = safeLink(source.url);
      const second = source.corroboration && safeLink(source.corroboration.url);
      const title = source.title || link?.hostname || "参考材料";
      return <article key={index} className="mt-3 space-y-2 break-words border-t pt-3 text-[13px] leading-relaxed [overflow-wrap:anywhere]">
        <div className="flex flex-wrap items-baseline gap-2">
          {link ? <a className="font-semibold text-accent underline underline-offset-2"
            href={link.href} target="_blank" rel="noopener noreferrer">{title}</a> : <strong>{title}</strong>}
          <span className="text-xs text-muted-foreground">
            {[kinds[source.kind ?? ""], link?.hostname, source.topic, source.methodology_id,
              source.retrieved_at?.slice(0, 10)].filter(Boolean).join(" · ")}
          </span>
        </div>
        {source.quote && <blockquote className="border-l-2 pl-3 text-xs text-muted-foreground">
          {source.kind === "visual" ? "模型观察" : "报告引文"} · {source.quote}
        </blockquote>}
        {source.comparison && <p><strong>差异分析</strong>　{source.comparison}</p>}
        <p><strong>建议步骤</strong>　{source.procedure}</p>
        <p><strong>适用限制</strong>　{source.limit}</p>
        <p><strong>对照检查</strong>　{source.test}</p>
        {source.rationale && <p><strong>采用理由</strong>　{source.rationale}</p>}
        {source.review && <p><strong>独立复核</strong>　{source.review}</p>}
        {source.counterexample && <p><strong>反例</strong>　{source.counterexample}</p>}
        {source.corroboration && second ? <div>
          <strong>交叉佐证</strong>　<a className="text-accent underline underline-offset-2"
            href={second.href} target="_blank" rel="noopener noreferrer">{source.corroboration.title}</a>
          <blockquote className="mt-1 border-l-2 pl-3 text-xs text-muted-foreground">{source.corroboration.quote}</blockquote>
        </div> : source.review && <p className="text-xs text-muted-foreground">仅基于指定资料，尚无独立来源佐证。</p>}
        {source.trial && <details className="rounded-md border bg-muted/25 p-3">
          <summary className="cursor-pointer font-semibold">合成小样对照 · 仅检查文字内容与顺序</summary>
          <p className="mt-2">{source.trial.task}</p>
          <div className="my-2 grid gap-3 sm:grid-cols-2">
            <div><strong>无建议</strong><p className="whitespace-pre-wrap">{source.trial.baseline}</p></div>
            <div><strong>采用建议</strong><p className="whitespace-pre-wrap">{source.trial.variant}</p></div>
          </div>
          <ul>{source.trial.checks.map((check, i) => <li key={i}>
            {check.op === "before" ? "「" + check.a + "」先于「" + check.b + "」"
              : (check.op === "absent" ? "未出现" : "包含") + "「" + check.a + "」"}
            {" · "}{check.baseline ? "通过" : "未通过"} → {check.variant ? "通过" : "未通过"}
          </li>)}</ul>
          <p className="mt-2 text-xs text-muted-foreground">模型生成的试验题与小样，不能代替独立会话回放。</p>
        </details>}
      </article>;
    })}
  </>;
  if (inline) return evidence;
  return <details className="rounded-lg border p-3 text-sm">
    <summary className="cursor-pointer font-semibold">深度研究 · {rows.length} 条待核实建议</summary>
    {evidence}
  </details>;
}
