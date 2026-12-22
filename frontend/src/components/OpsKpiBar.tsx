import {
  AlertTriangle,
  Ban,
  CheckCircle2,
  Clock,
  IndianRupee,
  MessageSquare,
  TrendingUp,
} from "lucide-react";
import type { OpsMetrics } from "../types";
import { formatCurrencyINR } from "../utils/format";

export default function OpsKpiBar({ metrics }: { metrics: OpsMetrics | null }) {
  const m = metrics;

  const cards = [
    {
      label: "Contacted",
      value: m ? String(m.total_contacted) : "—",
      sub: m ? `${m.total_shipments} total NDRs` : "Loading…",
      icon: MessageSquare,
      accent: "text-sky-600 bg-sky-50",
    },
    {
      label: "Resolved",
      value: m ? String(m.resolved) : "—",
      sub: m ? `${m.rescued} rescued` : "—",
      icon: CheckCircle2,
      accent: "text-emerald-600 bg-emerald-50",
    },
    {
      label: "Rescued %",
      value: m ? `${m.rescued_pct.toFixed(1)}%` : "—",
      sub: "Target: >70% re-attempt",
      icon: TrendingUp,
      accent: "text-emerald-700 bg-emerald-50",
    },
    {
      label: "Escalated",
      value: m ? String(m.escalated) : "—",
      sub:
        m && m.escalated_writes > 0
          ? `${m.escalated_writes} write(s) need retry`
          : m
          ? `${m.human_takeover_active} active takeover`
          : "—",
      icon: AlertTriangle,
      accent:
        m && (m.escalated > 0 || m.escalated_writes > 0)
          ? "text-rose-600 bg-rose-50"
          : "text-slate-600 bg-slate-100",
    },
    {
      label: "Opted Out",
      value: m ? String(m.opted_out) : "—",
      sub: "Permanent STOP",
      icon: Ban,
      accent: "text-amber-700 bg-amber-50",
    },
    {
      label: "Median TTR",
      value:
        m && m.median_time_to_resolve_minutes !== null
          ? `${m.median_time_to_resolve_minutes.toFixed(1)}m`
          : "—",
      sub: "Target: <120m (2h)",
      icon: Clock,
      accent: "text-indigo-600 bg-indigo-50",
    },
    {
      label: "Actual Pilot ₹",
      value:
        m && m.actual_cost_per_rescued_inr !== null
          ? `${formatCurrencyINR(m.actual_cost_per_rescued_inr, 3)}`
          : m
          ? formatCurrencyINR(m.actual_pilot_total_cost_inr, 3)
          : "—",
      sub: m
        ? `per rescued • LLM ${formatCurrencyINR(m.actual_pilot_llm_cost_inr, 2)} + infra ${formatCurrencyINR(m.actual_pilot_infra_cost_inr, 2)} + voice ${formatCurrencyINR(m.actual_pilot_voice_cost_inr, 2)}`
        : "web-chat pilot spend only",
      tooltip: m?.cost_scope_note,
      icon: IndianRupee,
      accent: "text-teal-700 bg-teal-50",
    },
    {
      label: "Projected WA ₹",
      value:
        m &&
        m.projected_whatsapp_cost_per_rescued_inr_low !== null &&
        m.projected_whatsapp_cost_per_rescued_inr_high !== null
          ? m.projected_whatsapp_cost_per_rescued_inr_low ===
            m.projected_whatsapp_cost_per_rescued_inr_high
            ? formatCurrencyINR(m.projected_whatsapp_cost_per_rescued_inr_low, 2)
            : `${formatCurrencyINR(m.projected_whatsapp_cost_per_rescued_inr_low, 2)}–${formatCurrencyINR(m.projected_whatsapp_cost_per_rescued_inr_high, 2)}`
          : "—",
      sub: m
        ? `Hypothetical WA • vs ₹${m.rescue_cost_ceiling_inr.toFixed(0)} ceiling`
        : "hypothetical projection",
      tooltip: m?.cost_scope_note,
      icon: MessageSquare,
      accent:
        m && m.projected_whatsapp_within_ceiling === false
          ? "text-rose-700 bg-rose-50"
          : "text-violet-700 bg-violet-50",
    },
  ];

  return (
    <section className="no-scrollbar -mx-3 flex snap-x snap-mandatory gap-2.5 overflow-x-auto px-3 pb-1 sm:mx-0 sm:grid sm:grid-cols-4 sm:overflow-visible sm:px-0 sm:pb-0 xl:grid-cols-8">
      {cards.map((c) => {
        const Icon = c.icon;
        return (
          <div
            key={c.label}
            title={c.tooltip}
            className="flex w-[47vw] max-w-[190px] shrink-0 snap-start flex-col justify-between rounded-xl border border-slate-200 bg-white px-3 py-2.5 shadow-sm sm:w-auto sm:max-w-none sm:px-3.5"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="truncate text-[11px] font-medium text-slate-500">
                {c.label}
              </span>
              <span className={`shrink-0 rounded-md p-1 ${c.accent}`}>
                <Icon className="h-3.5 w-3.5" />
              </span>
            </div>
            <div className="mt-1.5 text-lg font-bold tracking-tight text-slate-900 sm:text-xl">
              {c.value}
            </div>
            <div className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-slate-500 sm:truncate sm:text-[10px]">
              {c.sub}
            </div>
          </div>
        );
      })}
    </section>
  );
}
