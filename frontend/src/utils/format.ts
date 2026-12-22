const IST = "Asia/Kolkata";

function parseDate(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  // Treat naive UTC timestamps from SQLite/Postgres as UTC.
  const hasTz = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso);
  const d = new Date(hasTz ? iso : `${iso}Z`);
  return Number.isNaN(d.getTime()) ? null : d;
}

export function formatTimeIST(iso: string | null | undefined): string {
  const d = parseDate(iso);
  if (!d) return "";
  return d.toLocaleTimeString("en-IN", {
    timeZone: IST,
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
  });
}

export function formatDateTimeIST(iso: string | null | undefined): string {
  const d = parseDate(iso);
  if (!d) return "—";
  return d.toLocaleString("en-IN", {
    timeZone: IST,
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
  });
}

export function formatRelativeSeconds(fromDate: Date | null, nowMs: number): string {
  if (!fromDate) return "never";
  const sec = Math.max(0, Math.floor((nowMs - fromDate.getTime()) / 1000));
  if (sec < 3) return "just now";
  if (sec < 60) return `${sec}s ago`;
  const min = Math.floor(sec / 60);
  return `${min}m ago`;
}

export function formatCurrencyINR(amount: number | null | undefined, digits = 0): string {
  if (amount === null || amount === undefined) return "—";
  return `₹${amount.toLocaleString("en-IN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

export function humanizeCode(code: string | null | undefined): string {
  if (!code) return "—";
  return code
    .replace(/_/g, " ")
    .toLowerCase()
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function languageLabel(lang: string | null | undefined): string {
  switch (lang) {
    case "en":
      return "EN";
    case "hinglish":
      return "Hinglish";
    case "hi":
      return "हिन्दी";
    case "ta":
      return "தமிழ்";
    default:
      return lang ? lang.toUpperCase() : "EN";
  }
}

export function formatEventLabel(eventType: string): string {
  const map: Record<string, string> = {
    ndr_ingested_poll: "NDR Ingested (Poll)",
    ndr_ingested_webhook: "NDR Ingested (Webhook)",
    ndr_ingested_eval: "NDR Ingested (Eval)",
    ndr_suppressed_opt_out: "Suppressed (Opt-out)",
    opener_sent: "Opener Sent",
    customer_reply_received: "Customer Reply",
    address_extracted: "Local Address Extracted",
    validation_failed: "Validation Rejected",
    reminder_sent: "Reminder Sent (1/1)",
    conversation_escalated: "Escalated to Ops",
    human_takeover_started: "Human Takeover Started",
    human_takeover_ended: "Human Takeover Ended",
    ops_message_sent: "Ops Message Sent",
    ops_resolved: "Resolved by Ops",
    tms_write_attempted: "TMS Write Attempted",
    tms_write_succeeded: "TMS Write Succeeded",
    tms_write_reconciled: "TMS Write Reconciled",
    tms_write_escalated: "TMS Write Escalated",
    tms_write_failed: "TMS Write Failed",
    opt_out_executed: "Permanent STOP Executed",
    abuse_closed: "Closed Politely (Abuse)",
    pincode_serviceability_checked: "Pincode Serviceability Checked",
    pincode_city_mismatch: "Pincode / City Mismatch Warning",
    action_blocked_by_brand_config: "Action Blocked (Brand Config)",
    voice_call_triggered: "Voice Fallback Triggered",
    voice_call_status_updated: "Voice Call Status Updated",
    voice_call_failed: "Voice Call Failed",
    voice_confirmed_action_executed: "Voice Outcome Write Executed",
    voice_confirmed_action_skipped: "Voice Outcome Write Skipped",
    voice_stop_calling_opt_out: "Voice STOP → Permanent Opt-out",
    voice_outcome_validation_failed: "Voice Outcome Rejected",
  };
  return map[eventType] ?? humanizeCode(eventType);
}
