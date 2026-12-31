import { PaginationControls, Pill, usePagedItems } from "@/components/common";
import { useMemo, useState } from "react";
import type { SkillFileEvent } from "../api/client";

const actions = { search: "搜索命中", read: "读取", execute: "执行" };
const basis = { content: "正文匹配", install: "安装记录", snapshot: "挂载快照", unknown: "版本未核实" };
const kinds = { entry: "入口", experience: "经验", reference: "参考", script: "脚本", asset: "素材" };

export default function SkillFileEvents({ events }: { events?: SkillFileEvent[] }) {
  const [filter, setFilter] = useState("");
  const [action, setAction] = useState("");
  const rows = useMemo(() => (events || []).filter(row => (!action || row.action === action) &&
    [row.path, row.name, row.event_id, row.unit_id, row.thread].join(" ").toLowerCase().includes(filter.trim().toLowerCase())),
    [events, filter, action]);
  const pager = usePagedItems(rows, 10);
  if (!events?.length) return null;
  const paths = new Set(events.map(row => row.skill_id + "/" + row.path));
  return <details className="min-w-0 rounded-lg border border-border bg-background/70 text-xs">
    <summary className="cursor-pointer px-3 py-2.5 font-semibold">
      Skill 文件访问 <span className="ml-2 font-normal text-muted-foreground">{paths.size} 个文件 · {events.length} 条记录</span>
    </summary>
    <div className="flex flex-wrap gap-2 border-t border-border p-3">
      <input type="search" className="min-w-0 flex-1 rounded border bg-background px-2 py-1.5"
        placeholder="搜索 Skill、文件、单元或调用 ID" aria-label="搜索文件访问" value={filter}
        onChange={e => { setFilter(e.target.value); pager.setPage(1); }} />
      <select aria-label="访问类型" className="rounded border bg-background px-2"
        value={action} onChange={e => { setAction(e.target.value); pager.setPage(1); }}>
        <option value="">全部访问</option>
        {Object.entries(actions).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
      </select>
    </div>
    <p className="px-3 pb-2 text-muted-foreground">搜索只记录返回的命中。读取或执行不能单独证明采纳或收益。</p>
    {pager.items.map((r, i) => <details key={r.event_id + r.path + i} className="border-t border-border">
      <summary className="cursor-pointer break-all px-3 py-2">
        <span className="mr-2 text-muted-foreground">第 {r.turn} 轮{r.thread ? " · 子线程" : ""}</span>
        <Pill tone={r.action === "execute" ? "green" : r.action === "read" ? "blue" : "gray"}>{actions[r.action]}</Pill>
        <span className="mx-2 font-medium">{r.name} {r.version ? "v" + r.version : "版本未知"}</span>
        <code>{r.path}{r.line ? ":" + r.line : ""}</code>
      </summary>
      <div className="space-y-1 break-all bg-surface-subtle px-4 py-2 text-[11px] text-muted-foreground">
        <p>{kinds[r.kind]} · {basis[r.basis]}{r.scope === "excerpt" && " · 未确认全文"}</p>
        <p>调用 ID <code>{r.event_id}</code>{r.thread && <> · 线程 <code>{r.thread}</code></>}</p>
        {r.unit_id && <p>单元 ID <code>{r.unit_id}</code></p>}
        {r.file_sha256 && <p>文件 SHA-256 <code>{r.file_sha256}</code></p>}
      </div>
    </details>)}
    {!rows.length && <p className="p-3">没有匹配的访问记录</p>}
    <PaginationControls {...pager} onPageChange={pager.setPage} />
  </details>;
}
