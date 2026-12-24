import React from "react";
import { humanizeCode, languageLabel } from "../utils/format";

export function StatusBadge({ value }: { value: string | null | undefined }) {
  const v = (value ?? "unknown").toLowerCase();
  let cls = "bg-slate-100 text-slate-700 border-slate-200";
  if (
    v === "resolved" ||
    v === "succeeded" ||
    v === "reconciled" ||
    v === "reattempt_scheduled" ||
    v === "address_updated" ||
    v === "prepaid"
  ) {
    cls = "bg-emerald-50 text-emerald-700 border-emerald-200";
  } else if (v === "escalated" || v === "failed" || v === "failed_retryable") {
    cls = "bg-rose-50 text-rose-700 border-rose-200";
  } else if (v === "opted_out" || v === "opt_out" || v === "rto" || v === "rto_initiated") {
    cls = "bg-amber-50 text-amber-800 border-amber-200";
  } else if (
    v === "confirming" ||
    v === "executing" ||
    v === "pending" ||
    v === "open" ||
    v === "awaiting_reply" ||
    v === "active"
  ) {
    cls = "bg-sky-50 text-sky-700 border-sky-200";
  }

  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium whitespace-nowrap ${cls}`}
    >
      {v === "closed_politely" ? "Close Politely" : humanizeCode(v)}
    </span>
  );
}

export function LanguageBadge({ lang }: { lang: string | null | undefined }) {
  return (
    <span className="inline-flex items-center rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
      {languageLabel(lang)}
    </span>
  );
}

export function TakeoverPill({ compact = false }: { compact?: boolean }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full border border-indigo-200 bg-indigo-50 font-medium text-indigo-700 ${
        compact ? "px-1.5 py-0.5 text-[10px]" : "px-2 py-0.5 text-[11px]"
      }`}
    >
      <span className="h-1.5 w-1.5 rounded-full bg-indigo-500" />
      Human
    </span>
  );
}

export function OutcomeTag({ outcome }: { outcome: string | null | undefined }) {
  if (!outcome) return null;
  const labels: Record<string, string> = {
    reattempt: "Re-attempt",
    address_update: "Address Updated",
    prepaid: "Switched Prepaid",
    rto: "RTO",
    opt_out: "Opted Out",
    abuse_closed: "Closed (Abuse)",
    ops_resolved: "Ops Resolved",
  };
  return (
    <span className="inline-flex items-center rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-700">
      {labels[outcome] ?? humanizeCode(outcome)}
    </span>
  );
}

export function SectionCard({
  title,
  action,
  children,
  className = "",
}: {
  title: string;
  action?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <div className={`rounded-xl border border-slate-200 bg-white shadow-sm ${className}`}>
      <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">
          {title}
        </h3>
        {action}
      </div>
      <div className="p-4">{children}</div>
    </div>
  );
}
