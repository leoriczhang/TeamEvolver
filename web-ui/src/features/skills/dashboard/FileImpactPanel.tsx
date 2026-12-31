import { PaginationControls, Pill, usePagedItems } from "@/components/common";
import type { FileImpact, FileObservation } from "@/features/replay/api/client";

const origins = {
  source: "来源任务", historical: "历史任务", overlap: "历史任务与来源重合",
  reused_input: "重复输入或原会话", other_session: "其他会话", unknown: "来源待核对",
};
const states = {
  absent: "无此文件", unknown: "未见回执", read: "已读取", execute: "已执行", search: "搜索命中",
};
const signals = {
  combined: "多个变更，不能单独归因", uncontrolled: "没有可比结果", unobserved: "未见读取或执行",
  candidate: "候选侧更优", baseline: "基线侧更优", tie: "持平",
};

function Receipt({ row }: { row: FileObservation }) {
  return <div className="break-all">
    {states[row.state]}{row.turn && <span> · 第 {row.turn} 轮</span>}
    {row.event_id && <p className="font-mono text-[11px] text-muted-foreground">{row.event_id}</p>}
    {row.followup_path && <p className="mt-1 text-[11px]">随后执行 {row.followup_path} · {row.followup_event_id}</p>}
  </div>;
}

export default function FileImpactPanel({ report }: { report: FileImpact }) {
  const rows = report.cases.flatMap(c => c.files.map(f => ({ ...f, id: c.case_id, origin: c.origin })));
  const pager = usePagedItems(rows, 8);
  if (!rows.length) return null;
  return <details className="mb-3 min-w-0 rounded-lg border border-border bg-background text-xs">
    <summary className="cursor-pointer px-3 py-2.5 font-semibold">
      文件级回放证据 · {report.changed_count} 个变更文件 · {report.cases.length} 道用例
    </summary>
    <p className="px-3 pb-3 text-muted-foreground">
      对照方向仅反映当前用例。其他会话仍可能含有重复任务。未见回执时，无法断定文件未被访问。
      {report.reported_count < report.changed_count && <> 显示其中 {report.reported_count} 个可追踪文件。</>}
    </p>
    {report.other_inputs && <div className="mx-3 mb-3 rounded-md bg-surface-subtle px-3 py-2">
      <span className="font-medium">其他输入的单文件对照</span>
      <p className="mt-1">候选更优 {report.other_inputs.candidate} · 基线更优 {report.other_inputs.baseline}
        {" "}· 持平 {report.other_inputs.tie} · 未判定 {report.other_inputs.undetermined}</p>
      <p className="mt-1 text-muted-foreground">按已知原会话及输入去重，仍需复核适用边界。</p>
    </div>}
    <div className="overflow-x-auto">
      <table className="w-full text-left">
        <thead className="border-y border-border bg-surface-subtle text-muted-foreground">
          <tr>{["用例与文件", "基线", "候选", "单文件对照"].map(t =>
            <th className="px-3 py-2 font-medium" key={t}>{t}</th>)}</tr>
        </thead>
        <tbody>{pager.items.map(item => <tr key={item.id + "/" + item.path} className="border-b border-border align-top">
          <td className="min-w-40 max-w-[300px] break-all px-3 py-2">
            <p className="mb-1 text-[11px] text-muted-foreground">{origins[item.origin]} · {item.id}</p>
            <code>{item.path}</code>
          </td>
          <td className="min-w-24 max-w-48 px-3 py-2"><Receipt row={item.baseline} /></td>
          <td className="min-w-24 max-w-48 px-3 py-2"><Receipt row={item.candidate} /></td>
          <td className="px-3 py-2"><Pill tone={item.signal === "baseline" ? "amber" : item.signal === "candidate" ? "blue" : "gray"}>
            {signals[item.signal]}</Pill></td>
        </tr>)}</tbody>
      </table>
    </div>
    <PaginationControls {...pager} onPageChange={pager.setPage} />
  </details>;
}
