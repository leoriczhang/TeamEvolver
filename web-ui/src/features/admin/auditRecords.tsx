import { Button } from "@/components/ui/button";
import { ChevronDown, RefreshCw, Search } from "lucide-react";
import { type ReactNode, useState } from "react";
import "./auditRecords.css";

const clock = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "medium", hour12: false,
});

export function auditTime(value?: string | number) {
  if (value == null || value === "") return "未记录";
  const time = new Date(typeof value === "number" ? value * 1000 : value);
  return Number.isNaN(time.valueOf()) ? "未记录" : clock.format(time);
}

export function AuditTime({ value }: { value?: string | number }) {
  const [date, time] = auditTime(value).split(" ");
  return <span className="audit-record-time" title="北京时间">{date} <span>{time}</span></span>;
}

export function AuditSearch({ label, value, onChange }: {
  label: string; value: string; onChange: (text: string) => void;
}) {
  return <label className="audit-record-search">
    <Search size={14} aria-hidden />
    <input aria-label={label} type="search" value={value} placeholder={label} onChange={e => onChange(e.target.value)} />
  </label>;
}

export function AuditRefresh({ onClick, loading }: { onClick: () => void; loading: boolean }) {
  return <Button size="sm" type="button" variant="outline" disabled={loading} onClick={onClick}>
    <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> 刷新
  </Button>;
}

export function AuditRecord({ summary, children }: { summary: ReactNode; children: ReactNode }) {
  const [expanded, setExpanded] = useState(false);
  return <details className="audit-record" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary className="audit-record-grid">
      {summary}
      <ChevronDown size={15} className="audit-record-arrow" aria-hidden />
    </summary>
    {expanded && <div className="audit-record-body">{children}</div>}
  </details>;
}
