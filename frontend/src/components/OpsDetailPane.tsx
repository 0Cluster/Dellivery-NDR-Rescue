import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Ban,
  Bot,
  CheckCircle2,
  ChevronLeft,
  ClipboardCheck,
  ExternalLink,
  Eye,
  EyeOff,
  Headset,
  History,
  KeyRound,
  MoreHorizontal,
  PhoneCall,
  PhoneOutgoing,
  RefreshCw,
  Send,
  ShieldAlert,
  User,
} from "lucide-react";
import type {
  OpsActionName,
  OpsActionPayload,
  OpsActionResponse,
  ShipmentDetailResponse,
} from "../types";
import {
  formatCurrencyINR,
  formatDateTimeIST,
  formatEventLabel,
  formatTimeIST,
  humanizeCode,
} from "../utils/format";
import { LanguageBadge, OutcomeTag, StatusBadge } from "./Badges";
import MobileSheet from "./MobileSheet";

type MobileTab = "chat" | "timeline" | "writes" | "voice";

interface OpsDetailPaneProps {
  detail: ShipmentDetailResponse | null;
  loading: boolean;
  onBackToQueue?: () => void;
  onToggleTakeover: (conversationId: string, enabled: boolean) => Promise<void>;
  onSendOpsMessage: (conversationId: string, text: string) => Promise<void>;
  onResolve: (conversationId: string, outcome: string) => Promise<void>;
  onExecuteAction: (
    conversationId: string,
    payload: OpsActionPayload,
  ) => Promise<OpsActionResponse>;
  onRetryWrite: (actionIntentId: string) => Promise<void>;
  onTriggerVoiceFallback: (awb: string) => Promise<void>;
  onInputFocusChange: (focused: boolean) => void;
  onScrollActivity: () => void;
}

interface PendingOpsAction {
  payload: OpsActionPayload;
  summary: Array<{ label: string; value: string }>;
}

function istDateString(offsetDays = 0): string {
  const d = new Date(Date.now() + offsetDays * 86_400_000);
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Kolkata",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(d);
  const part = (type: string) => parts.find((p) => p.type === type)?.value ?? "";
  return `${part("year")}-${part("month")}-${part("day")}`;
}

function isSundayIST(dateStr: string): boolean {
  const d = new Date(`${dateStr}T12:00:00+05:30`);
  if (Number.isNaN(d.getTime())) return false;
  return (
    d.toLocaleDateString("en-US", { timeZone: "Asia/Kolkata", weekday: "short" }) ===
    "Sun"
  );
}

export default function OpsDetailPane({
  detail,
  loading,
  onBackToQueue,
  onToggleTakeover,
  onSendOpsMessage,
  onResolve,
  onExecuteAction,
  onRetryWrite,
  onTriggerVoiceFallback,
  onInputFocusChange,
  onScrollActivity,
}: OpsDetailPaneProps) {
  const [showMasked, setShowMasked] = useState(false);
  const [opsDraft, setOpsDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [toggling, setToggling] = useState(false);
  const [resolving, setResolving] = useState(false);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [triggeringVoice, setTriggeringVoice] = useState(false);
  const [resolveOutcome, setResolveOutcome] = useState("ops_resolved");
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [rightTab, setRightTab] = useState<"timeline" | "writes" | "voice">("timeline");
  const [mobileTab, setMobileTab] = useState<MobileTab>("chat");
  const [showActionsSheet, setShowActionsSheet] = useState(false);

  const [showActionPanel, setShowActionPanel] = useState(false);
  const [actionType, setActionType] = useState<OpsActionName>("reattempt");
  const [actionDate, setActionDate] = useState("");
  const [actionSlot, setActionSlot] = useState("morning");
  const [actionNote, setActionNote] = useState("");
  const [actionLine1, setActionLine1] = useState("");
  const [actionLandmark, setActionLandmark] = useState("");
  const [actionCity, setActionCity] = useState("");
  const [actionPincode, setActionPincode] = useState("");
  const [actionReason, setActionReason] = useState("");
  const [pendingAction, setPendingAction] = useState<PendingOpsAction | null>(null);
  const [executingAction, setExecutingAction] = useState(false);

  const prevAwbRef = useRef<string | null>(null);

  useEffect(() => {
    const awb = detail?.shipment.awb ?? null;
    if (awb !== prevAwbRef.current) {
      prevAwbRef.current = awb;
      setOpsDraft("");
      setActionError(null);
      setActionNotice(null);
      setShowActionPanel(false);
      setPendingAction(null);
      setShowActionsSheet(false);
      setMobileTab("chat");
      setActionType("reattempt");
      setActionDate("");
      setActionSlot("morning");
      setActionNote("");
      setActionReason("");
      const addr = detail?.shipment.address;
      setActionLine1(String(addr?.line1 ?? ""));
      setActionLandmark(String(addr?.landmark ?? ""));
      setActionCity(String(addr?.city ?? ""));
      setActionPincode(String(addr?.pincode ?? ""));
      if (detail?.pending_writes.some((w) => w.status === "escalated" || w.status === "failed_retryable")) {
        setRightTab("writes");
      } else {
        setRightTab("timeline");
      }
    }
  }, [detail?.shipment.awb, detail?.pending_writes, detail?.shipment.address]);

  if (loading && !detail) {
    return (
      <div className="flex h-full items-center justify-center rounded-xl border border-slate-200 bg-white p-8">
        <div className="flex items-center gap-2 text-sm text-slate-500">
          <RefreshCw className="h-4 w-4 animate-spin" />
          Loading shipment details…
        </div>
      </div>
    );
  }

  if (!detail) {
    return (
      <div className="flex h-full flex-col items-center justify-center rounded-xl border border-dashed border-slate-300 bg-white p-8 text-center">
        <ShieldAlert className="mb-2 h-8 w-8 text-slate-300" />
        <p className="text-sm font-medium text-slate-700">Select a shipment from the queue</p>
        <p className="mt-1 text-xs text-slate-500">
          Inspect the transcript, toggle human takeover, verify masked-to-LLM text, and audit TMS write-back reconciliation.
        </p>
      </div>
    );
  }

  const { shipment, conversation, messages, timeline, pending_writes, voice_calls } = detail;
  const optedOut = shipment.opted_out || conversation?.state === "opted_out";
  const takeover = Boolean(conversation?.human_takeover);
  const escalatedWriteCount = pending_writes.filter(
    (w) => w.status === "escalated" || w.status === "failed_retryable",
  ).length;
  const latestPincodeEvent = [...timeline]
    .reverse()
    .find((ev) => ev.event_type === "pincode_serviceability_checked");
  const latestPincodeMeta = latestPincodeEvent?.metadata ?? {};
  const latestServiceable = latestPincodeMeta.serviceable;
  const latestPincodeLabel =
    latestServiceable === true
      ? "Serviceable"
      : latestServiceable === false
      ? "Unserviceable"
      : "Lookup failed";

  const handleTakeoverClick = async () => {
    if (!conversation || toggling) return;
    setToggling(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await onToggleTakeover(conversation.id, !takeover);
      setActionNotice(
        !takeover
          ? "Human takeover enabled — AI replies & reminders are suppressed."
          : "Human takeover ended — returned to automated handling.",
      );
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to update takeover.");
    } finally {
      setToggling(false);
    }
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!conversation || !opsDraft.trim() || sending) return;
    setSending(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await onSendOpsMessage(conversation.id, opsDraft.trim());
      setOpsDraft("");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to send message.");
    } finally {
      setSending(false);
    }
  };

  const handleResolveClick = async () => {
    if (!conversation || resolving) return;
    setResolving(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await onResolve(conversation.id, resolveOutcome);
      setActionNotice(`Conversation marked resolved (${humanizeCode(resolveOutcome)}).`);
      setShowActionsSheet(false);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Failed to resolve conversation.");
    } finally {
      setResolving(false);
    }
  };

  const handleRetryClick = async (actionIntentId: string) => {
    if (retryingId) return;
    setRetryingId(actionIntentId);
    setActionError(null);
    setActionNotice(null);
    try {
      await onRetryWrite(actionIntentId);
      setActionNotice("Retry executed using the original idempotency key.");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Retry failed.");
    } finally {
      setRetryingId(null);
    }
  };

  const handleVoiceFallbackClick = async () => {
    if (triggeringVoice) return;
    setTriggeringVoice(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await onTriggerVoiceFallback(shipment.awb);
      setActionNotice("Voice fallback triggered (idempotent action_intent_id recorded).");
      setShowActionsSheet(false);
      setRightTab("voice");
      setMobileTab("voice");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Voice fallback failed.");
    } finally {
      setTriggeringVoice(false);
    }
  };

  const handleReviewAction = () => {
    if (!conversation) return;
    setActionError(null);
    setActionNotice(null);
    if (!takeover) {
      setActionError("Enable Take Over Chat before preparing a manual TMS action.");
      return;
    }
    if (optedOut) {
      setActionError("Customer permanently opted out (STOP); manual TMS actions are disabled.");
      return;
    }

    let payload: OpsActionPayload;
    let summary: Array<{ label: string; value: string }>;

    if (actionType === "reattempt") {
      const date = actionDate.trim();
      const today = istDateString(0);
      const maxDate = istDateString(3);
      if (!date) {
        setActionError("Choose a re-attempt date.");
        return;
      }
      if (date < today || date > maxDate) {
        setActionError("Re-attempt date must be within today to +3 days IST.");
        return;
      }
      if (isSundayIST(date)) {
        setActionError("Re-attempt date cannot be a Sunday.");
        return;
      }
      if (!actionSlot) {
        setActionError("Choose a re-attempt slot.");
        return;
      }
      const note = actionNote.trim();
      payload = {
        action: "reattempt",
        date,
        slot: actionSlot,
        ...(note ? { note } : {}),
      };
      summary = [
        { label: "Action", value: "Re-attempt delivery" },
        { label: "Date", value: date },
        { label: "Slot", value: humanizeCode(actionSlot) },
        ...(note ? [{ label: "Note", value: note }] : []),
      ];
    } else if (actionType === "address") {
      const line1 = actionLine1.trim();
      const landmark = actionLandmark.trim();
      const city = actionCity.trim();
      const pincode = actionPincode.trim();
      if (!line1 || !landmark || !city) {
        setActionError("Address update requires house/street, landmark, and city.");
        return;
      }
      if (!/^\d{6}$/.test(pincode)) {
        setActionError("Address update requires a valid 6-digit pincode.");
        return;
      }
      payload = { action: "address", line1, landmark, city, pincode };
      summary = [
        { label: "Action", value: "Correct address update" },
        { label: "Line 1", value: line1 },
        { label: "Landmark", value: landmark },
        { label: "City", value: city },
        { label: "Pincode", value: pincode },
      ];
    } else if (actionType === "payment_mode") {
      if ((shipment.payment_mode ?? "").toLowerCase() === "prepaid") {
        setActionError("Shipment is already recorded as prepaid.");
        return;
      }
      payload = { action: "payment_mode" };
      summary = [
        { label: "Action", value: "Switch payment mode" },
        { label: "Change", value: "COD → Prepaid" },
      ];
    } else {
      const reason = actionReason.trim();
      if (!reason) {
        setActionError("Enter an RTO reason before preparing the action.");
        return;
      }
      payload = { action: "rto", reason };
      summary = [
        { label: "Action", value: "Mark RTO / return" },
        { label: "Reason", value: reason },
      ];
    }

    setPendingAction({ payload, summary });
  };

  const handleConfirmAction = async () => {
    if (!conversation || !pendingAction || executingAction) return;
    setExecutingAction(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const result = await onExecuteAction(conversation.id, {
        ...pendingAction.payload,
        confirmed: true,
      });
      if (result.confirmed) {
        setActionNotice(
          `TMS ${humanizeCode(result.action)} ${humanizeCode(result.outcome)} ` +
            `(Idempotency-Key ${result.idempotency_key}).`,
        );
      } else {
        setActionError(
          `TMS ${humanizeCode(result.action)} ${humanizeCode(result.outcome)}` +
            `${result.error ? `: ${result.error}` : ""}. ` +
            "Use TMS Writes to retry the original intent.",
        );
      }
      setPendingAction(null);
      setShowActionPanel(false);
      setRightTab("writes");
      setMobileTab("writes");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Manual TMS action failed.");
    } finally {
      setExecutingAction(false);
    }
  };

  const latestVoiceCall = voice_calls[0] ?? null;
  const canTriggerVoice =
    Boolean(conversation) &&
    conversation?.state === "escalated" &&
    conversation?.outcome === "no_reply" &&
    !optedOut;

  const addr = shipment.address;

  const renderPincodeBadge = () =>
    latestPincodeEvent ? (
      <span
        title={`Pincode ${String(latestPincodeMeta.pincode ?? "")} • ${
          latestPincodeMeta.cached === true ? "cached" : "live lookup"
        }`}
        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
          latestServiceable === true
            ? "border-emerald-200 bg-emerald-50 text-emerald-700"
            : latestServiceable === false
            ? "border-rose-200 bg-rose-50 text-rose-700"
            : "border-slate-200 bg-slate-50 text-slate-600"
        }`}
      >
        <span
          className={`h-1.5 w-1.5 rounded-full ${
            latestServiceable === true
              ? "bg-emerald-500"
              : latestServiceable === false
              ? "bg-rose-500"
              : "bg-slate-400"
          }`}
        />
        {String(latestPincodeMeta.pincode ?? "")} • {latestPincodeLabel}
        {latestPincodeMeta.cached === true ? " (cached)" : ""}
      </span>
    ) : null;

  const mobileTabs: Array<{
    id: MobileTab;
    label: string;
    count: number | null;
    alert?: number;
  }> = [
    { id: "chat", label: "Chat", count: null },
    { id: "timeline", label: "Timeline", count: timeline.length },
    { id: "writes", label: "Writes", count: pending_writes.length, alert: escalatedWriteCount },
    { id: "voice", label: "Voice", count: voice_calls.length },
  ];

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      {/* Header */}
      <div className="flex shrink-0 flex-col gap-2.5 border-b border-slate-200 px-3 py-2.5 sm:px-4 sm:py-3 lg:flex-row lg:flex-wrap lg:items-start lg:justify-between lg:gap-3">
        <div className="flex min-w-0 flex-1 items-start gap-1 sm:gap-2">
          {onBackToQueue && (
            <button
              type="button"
              onClick={onBackToQueue}
              aria-label="Back to NDR queue"
              className="-ml-1 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-slate-600 transition active:bg-slate-100 lg:hidden"
            >
              <ChevronLeft className="h-5 w-5" />
            </button>
          )}
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-1.5 sm:gap-2">
              <h2 className="font-mono text-sm font-bold text-slate-900">{shipment.awb}</h2>
              <span className="text-xs font-medium text-slate-600">{shipment.brand}</span>
              <StatusBadge value={conversation?.state ?? shipment.status} />
              {conversation && <LanguageBadge lang={conversation.language} />}
              {conversation?.outcome && <OutcomeTag outcome={conversation.outcome} />}
              {optedOut && (
                <span className="inline-flex items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-800">
                  <Ban className="h-3 w-3" />
                  Permanent STOP
                </span>
              )}
              {latestVoiceCall && (
                <span
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium ${
                    latestVoiceCall.status === "failed" || latestVoiceCall.status === "no_answer"
                      ? "border-rose-200 bg-rose-50 text-rose-700"
                      : latestVoiceCall.status === "answered"
                      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                      : "border-violet-200 bg-violet-50 text-violet-700"
                  }`}
                >
                  <PhoneCall className="h-3 w-3" />
                  Voice: {humanizeCode(latestVoiceCall.status)}
                </span>
              )}
            </div>
            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-slate-500">
              <span>NDR: <span className="font-mono">{shipment.ndr_id}</span></span>
              <span>Reason: <strong className="font-medium text-slate-700">{humanizeCode(shipment.reason_code)}</strong></span>
              <span>COD: <strong className="font-medium text-slate-700">{formatCurrencyINR(shipment.cod_amount)}</strong></span>
              <span>Attempt #{shipment.attempt_no ?? 1}</span>
              {conversation && shipment.status && (
                <span>TMS: <strong className="font-medium text-slate-700">{humanizeCode(shipment.status)}</strong></span>
              )}
            </div>
            {addr && (addr.line1 || addr.city || addr.pincode) && (
              <p className="mt-1 line-clamp-2 text-[11px] text-slate-500 sm:truncate">
                {[addr.line1, addr.landmark, addr.city, addr.pincode].filter(Boolean).join(", ")}
              </p>
            )}
            {latestPincodeEvent && (
              <div className="mt-1.5 flex flex-wrap items-center gap-1.5 lg:hidden">
                {renderPincodeBadge()}
              </div>
            )}
          </div>
        </div>

        {/* Mobile quick actions */}
        <div
          className={`flex shrink-0 items-center gap-2 lg:hidden ${
            onBackToQueue ? "pl-9" : ""
          }`}
        >
          {conversation && (
            <button
              type="button"
              onClick={() => void handleTakeoverClick()}
              disabled={toggling}
              className={`inline-flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-lg border px-3 text-xs font-semibold transition disabled:opacity-60 ${
                takeover
                  ? "border-indigo-600 bg-indigo-600 text-white active:bg-indigo-700"
                  : "border-indigo-200 bg-indigo-50 text-indigo-700 active:bg-indigo-100"
              }`}
            >
              <Headset className="h-4 w-4" />
              {takeover ? "Release Takeover" : "Take Over Chat"}
            </button>
          )}
          <button
            type="button"
            onClick={() => setShowActionsSheet(true)}
            className={`inline-flex min-h-11 items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-semibold text-slate-700 transition active:bg-slate-50 ${
              conversation ? "" : "flex-1"
            }`}
          >
            <MoreHorizontal className="h-4 w-4" />
            Actions
          </button>
        </div>

        {/* Desktop actions */}
        <div className="hidden shrink-0 flex-wrap items-center gap-2 lg:flex">
          <a
            href={`/chat/${encodeURIComponent(shipment.awb)}`}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            Customer Chat
          </a>

          {canTriggerVoice && (
            <button
              type="button"
              onClick={() => void handleVoiceFallbackClick()}
              disabled={triggeringVoice}
              title="Trigger one idempotent outbound voice fallback call (EN/Hinglish/HI/TA) for this escalated no_reply shipment"
              className="inline-flex items-center gap-1.5 rounded-lg border border-violet-300 bg-violet-50 px-2.5 py-1.5 text-xs font-semibold text-violet-800 transition hover:bg-violet-100 disabled:opacity-60"
            >
              <PhoneOutgoing className="h-3.5 w-3.5" />
              {triggeringVoice
                ? "Triggering Voice…"
                : latestVoiceCall
                ? "Voice Fallback Sent (Idempotent)"
                : "Trigger Voice Fallback"}
            </button>
          )}

          {conversation && (
            <button
              type="button"
              onClick={() => void handleTakeoverClick()}
              disabled={toggling}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition ${
                takeover
                  ? "border-indigo-600 bg-indigo-600 text-white hover:bg-indigo-700"
                  : "border-indigo-200 bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
              } disabled:opacity-60`}
            >
              <Headset className="h-3.5 w-3.5" />
              {takeover ? "Takeover ON (Release)" : "Take Over Chat"}
            </button>
          )}
        </div>
      </div>

      {/* Feedback alerts */}
      {(actionError || actionNotice) && (
        <div
          className={`flex shrink-0 items-start gap-2 border-b px-3 py-2 text-xs sm:px-4 sm:py-1.5 ${
            actionError
              ? "border-rose-200 bg-rose-50 text-rose-700"
              : "border-emerald-200 bg-emerald-50 text-emerald-700"
          }`}
        >
          {actionError ? (
            <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          ) : (
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          )}
          <span className="flex-1 break-words">{actionError ?? actionNotice}</span>
          <button
            type="button"
            onClick={() => {
              setActionError(null);
              setActionNotice(null);
            }}
            className="shrink-0 px-1 text-[11px] font-medium underline opacity-80 hover:opacity-100"
          >
            dismiss
          </button>
        </div>
      )}

      {/* Mobile section tabs */}
      <div className="flex shrink-0 gap-1 overflow-x-auto border-b border-slate-200 bg-slate-50/80 px-2 py-1.5 lg:hidden">
        {mobileTabs.map((tab) => {
          const active = mobileTab === tab.id;
          return (
            <button
              key={tab.id}
              type="button"
              onClick={() => {
                setMobileTab(tab.id);
                if (tab.id !== "chat") setRightTab(tab.id);
              }}
              className={`inline-flex min-h-11 min-w-[68px] flex-1 items-center justify-center gap-1 rounded-lg px-2 text-xs font-medium transition ${
                active
                  ? "bg-white text-slate-900 shadow-sm ring-1 ring-slate-200"
                  : "text-slate-600 active:bg-white/70"
              }`}
            >
              {tab.label}
              {tab.count !== null && (
                <span className="text-[10px] opacity-70">{tab.count}</span>
              )}
              {tab.alert ? (
                <span className="rounded-full bg-rose-600 px-1.5 py-0.2 text-[10px] font-bold text-white">
                  {tab.alert}
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      {/* Split body: Transcript | Timeline & Writes */}
      <div className="grid min-h-0 flex-1 grid-cols-1 grid-rows-1 divide-y divide-slate-200 lg:grid-cols-12 lg:divide-x lg:divide-y-0">
        {/* Left: Transcript & Ops Composer */}
        <div
          className={`${
            mobileTab === "chat" ? "flex" : "hidden"
          } min-h-0 min-w-0 flex-col lg:flex lg:col-span-7`}
        >
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/70 px-3 py-2 sm:px-3.5">
            <div className="flex items-center gap-2 text-xs font-medium text-slate-700">
              <span>Transcript</span>
              {conversation && <StatusBadge value={conversation.state} />}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setShowMasked((v) => !v)}
                className={`inline-flex min-h-9 items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition sm:min-h-0 ${
                  showMasked
                    ? "border-teal-300 bg-teal-50 text-teal-800"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
                title="Compare ops-authorized text vs masked text sent to Gemini"
              >
                {showMasked ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
                <span className="sm:hidden">{showMasked ? "Masked" : "Ops view"}</span>
                <span className="hidden sm:inline">
                  {showMasked ? "Showing: Masked to LLM" : "Showing: Ops View"}
                </span>
              </button>

              {conversation &&
                conversation.state !== "resolved" &&
                !optedOut && (
                  <button
                    type="button"
                    onClick={() => {
                      setShowActionPanel((v) => !v);
                      setPendingAction(null);
                      setActionError(null);
                      setActionNotice(null);
                    }}
                    title={
                      takeover
                        ? "Prepare a validated manual TMS action"
                        : "Open form (enable Take Over Chat before executing)"
                    }
                    className={`hidden items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition lg:inline-flex ${
                      showActionPanel
                        ? "border-indigo-300 bg-indigo-50 text-indigo-800"
                        : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                    }`}
                  >
                    <ClipboardCheck className="h-3 w-3" />
                    {showActionPanel ? "Close TMS Action" : "TMS Action"}
                  </button>
                )}

              {conversation && conversation.state !== "resolved" && (
                <div className="hidden items-center gap-1 lg:flex">
                  <select
                    value={resolveOutcome}
                    onChange={(e) => setResolveOutcome(e.target.value)}
                    onFocus={() => onInputFocusChange(true)}
                    onBlur={() => onInputFocusChange(false)}
                    className="rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700 outline-none"
                  >
                    <option value="ops_resolved">Ops Resolved (Admin)</option>
                    <option value="close_politely">Closed Politely</option>
                    <option value="no_reply">No Reply</option>
                  </select>
                  <button
                    type="button"
                    onClick={handleResolveClick}
                    disabled={resolving}
                    className="rounded-md bg-emerald-600 px-2 py-1 text-[11px] font-semibold text-white transition hover:bg-emerald-700 disabled:opacity-60"
                  >
                    Resolve
                  </button>
                </div>
              )}
            </div>
          </div>

          {showActionPanel && conversation && (
            <div className="thin-scroll max-h-[55dvh] shrink-0 overflow-y-auto border-b border-slate-200 bg-slate-50/80 px-3 py-3 sm:px-3.5 lg:max-h-none lg:overflow-visible">
              {pendingAction ? (
                <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-amber-900">
                      <ShieldAlert className="h-3.5 w-3.5" />
                      Confirm manual TMS write
                    </span>
                    <span className="rounded bg-white/70 px-1.5 py-0.5 font-mono text-[10px] text-amber-800">
                      takeover active
                    </span>
                  </div>
                  <dl className="mt-2 space-y-1">
                    {pendingAction.summary.map((item) => (
                      <div key={item.label} className="flex gap-2">
                        <dt className="w-20 shrink-0 text-amber-700">{item.label}</dt>
                        <dd className="break-all font-medium text-slate-900">
                          {item.value}
                        </dd>
                      </div>
                    ))}
                  </dl>
                  <p className="mt-2 text-[11px] leading-snug text-amber-800">
                    Executing creates a new action-intent and Idempotency-Key and runs the
                    same validation, pincode lookup, write executor and reconciliation as chat.
                  </p>
                  <div className="mt-3 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={handleConfirmAction}
                      disabled={executingAction || !takeover}
                      className="inline-flex min-h-11 items-center gap-1.5 rounded-lg bg-amber-700 px-3 text-xs font-semibold text-white transition hover:bg-amber-800 disabled:bg-slate-300 sm:min-h-0 sm:rounded-md sm:px-2.5 sm:py-1.5 sm:text-[11px]"
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {executingAction ? "Executing TMS Action…" : "Confirm & Execute TMS Action"}
                    </button>
                    <button
                      type="button"
                      onClick={() => setPendingAction(null)}
                      disabled={executingAction}
                      className="min-h-11 rounded-lg border border-amber-300 bg-white px-3 text-xs font-medium text-amber-900 transition hover:bg-amber-100 disabled:opacity-60 sm:min-h-0 sm:rounded-md sm:px-2.5 sm:py-1.5 sm:text-[11px]"
                    >
                      Cancel
                    </button>
                  </div>
                </div>
              ) : (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleReviewAction();
                  }}
                  className="space-y-2.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                      <ClipboardCheck className="h-3.5 w-3.5 text-indigo-600" />
                      Structured TMS Action (no free-form outcome writes)
                    </span>
                    {!takeover && (
                      <span className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-medium text-amber-800">
                        Enable Take Over Chat first
                      </span>
                    )}
                  </div>

                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                      Action
                      <select
                        value={actionType}
                        onChange={(e) => {
                          setActionType(e.target.value as OpsActionName);
                          setPendingAction(null);
                        }}
                        onFocus={() => onInputFocusChange(true)}
                        onBlur={() => onInputFocusChange(false)}
                        className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                      >
                        <option value="reattempt">Re-attempt delivery</option>
                        <option value="address">Correct address update</option>
                        <option value="payment_mode">Switch COD → Prepaid</option>
                        <option value="rto">Mark RTO / return</option>
                      </select>
                    </label>

                    {actionType === "reattempt" && (
                      <>
                        <div className="grid grid-cols-2 gap-2">
                          <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                            Date (IST)
                            <input
                              type="date"
                              value={actionDate}
                              min={istDateString(0)}
                              max={istDateString(3)}
                              onChange={(e) => setActionDate(e.target.value)}
                              onFocus={() => onInputFocusChange(true)}
                              onBlur={() => onInputFocusChange(false)}
                              className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                            />
                          </label>
                          <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                            Slot
                            <select
                              value={actionSlot}
                              onChange={(e) => setActionSlot(e.target.value)}
                              onFocus={() => onInputFocusChange(true)}
                              onBlur={() => onInputFocusChange(false)}
                              className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                            >
                              <option value="morning">Morning</option>
                              <option value="afternoon">Afternoon</option>
                              <option value="evening">Evening</option>
                            </select>
                          </label>
                        </div>
                        <label className="text-[11px] font-medium text-slate-600 sm:col-span-2">
                          Note (optional)
                          <input
                            type="text"
                            value={actionNote}
                            maxLength={200}
                            onChange={(e) => setActionNote(e.target.value)}
                            onFocus={() => onInputFocusChange(true)}
                            onBlur={() => onInputFocusChange(false)}
                            placeholder="e.g., customer confirmed via phone"
                            className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                          />
                          <span className="mt-0.5 block text-[10px] font-normal text-slate-400">
                            Allowed: today through +3 days IST, excluding Sundays.
                          </span>
                        </label>
                      </>
                    )}

                    {actionType === "address" && (
                      <>
                        <label className="text-[11px] font-medium text-slate-600 sm:col-span-2">
                          House / street (line1)
                          <input
                            type="text"
                            value={actionLine1}
                            onChange={(e) => setActionLine1(e.target.value)}
                            onFocus={() => onInputFocusChange(true)}
                            onBlur={() => onInputFocusChange(false)}
                            placeholder="Flat / house, street"
                            className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                          />
                        </label>
                        <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                          Landmark
                          <input
                            type="text"
                            value={actionLandmark}
                            onChange={(e) => setActionLandmark(e.target.value)}
                            onFocus={() => onInputFocusChange(true)}
                            onBlur={() => onInputFocusChange(false)}
                            placeholder="Nearby landmark"
                            className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                          />
                        </label>
                        <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                          City
                          <input
                            type="text"
                            value={actionCity}
                            onChange={(e) => setActionCity(e.target.value)}
                            onFocus={() => onInputFocusChange(true)}
                            onBlur={() => onInputFocusChange(false)}
                            placeholder="City"
                            className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                          />
                        </label>
                        <label className="text-xs font-medium text-slate-600 sm:text-[11px]">
                          Pincode
                          <input
                            type="text"
                            inputMode="numeric"
                            maxLength={6}
                            value={actionPincode}
                            onChange={(e) =>
                              setActionPincode(e.target.value.replace(/\D/g, "").slice(0, 6))
                            }
                            onFocus={() => onInputFocusChange(true)}
                            onBlur={() => onInputFocusChange(false)}
                            placeholder="6-digit pincode"
                            className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 font-mono text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                          />
                        </label>
                      </>
                    )}

                    {actionType === "payment_mode" && (
                      <p className="rounded-md border border-slate-200 bg-white px-2.5 py-2 text-[11px] text-slate-600 sm:col-span-2">
                        Proposed change: switch this COD shipment to{" "}
                        <strong className="text-slate-800">Prepaid</strong>. Current payment mode:{" "}
                        <strong className="text-slate-800">
                          {humanizeCode(shipment.payment_mode)}
                        </strong>
                        .
                      </p>
                    )}

                    {actionType === "rto" && (
                      <label className="text-[11px] font-medium text-slate-600 sm:col-span-2">
                        RTO reason
                        <input
                          type="text"
                          value={actionReason}
                          maxLength={200}
                          onChange={(e) => setActionReason(e.target.value)}
                          onFocus={() => onInputFocusChange(true)}
                          onBlur={() => onInputFocusChange(false)}
                          placeholder="e.g., customer refused / never ordered"
                          className="mt-1 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-base text-slate-800 outline-none focus:border-indigo-400 focus:ring-2 focus:ring-indigo-100 sm:mt-0.5 sm:min-h-0 sm:rounded-md sm:px-2 sm:py-1.5 sm:text-xs"
                        />
                      </label>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[10px] text-slate-400">
                      A review step with explicit confirmation follows before any TMS write.
                    </span>
                    <button
                      type="submit"
                      disabled={!takeover}
                      className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-lg bg-indigo-600 px-3 text-xs font-semibold text-white transition hover:bg-indigo-700 disabled:bg-slate-300 sm:min-h-0 sm:rounded-md sm:py-1.5 sm:text-[11px]"
                    >
                      Review Action
                    </button>
                  </div>
                </form>
              )}
            </div>
          )}

          <div
            onScroll={onScrollActivity}
            className="thin-scroll min-h-0 flex-1 space-y-2.5 overflow-y-auto overscroll-contain bg-slate-50/40 p-3 sm:p-3.5"
          >
            {messages.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">
                No conversation messages yet for this shipment.
              </div>
            ) : (
              messages.map((m) => {
                const isCustomer = m.sender === "customer";
                const isOps = m.sender === "ops";
                const isSystem = m.sender === "system";
                const displayText =
                  showMasked && m.masked_text ? m.masked_text : m.text;
                const wasMasked =
                  isCustomer && m.masked_text && m.masked_text !== m.text;

                if (isSystem) {
                  return (
                    <div key={m.id} className="text-center">
                      <span className="inline-block rounded-full bg-slate-200/70 px-2.5 py-0.5 text-[10px] text-slate-600">
                        {displayText}
                      </span>
                    </div>
                  );
                }

                return (
                  <div
                    key={m.id}
                    className={`flex flex-col ${isCustomer ? "items-start" : "items-end"}`}
                  >
                    <div className="mb-0.5 flex items-center gap-1 text-[10px] text-slate-500">
                      {isCustomer ? (
                        <>
                          <User className="h-3 w-3" />
                          <span>Customer</span>
                        </>
                      ) : isOps ? (
                        <>
                          <Headset className="h-3 w-3 text-indigo-600" />
                          <span className="font-medium text-indigo-700">Ops Agent</span>
                        </>
                      ) : (
                        <>
                          <Bot className="h-3 w-3 text-teal-600" />
                          <span className="font-medium text-teal-700">AI Agent</span>
                        </>
                      )}
                      <span>• {formatTimeIST(m.created_at)}</span>
                      {wasMasked && (
                        <span
                          className={`rounded px-1 py-0.2 text-[9px] font-medium ${
                            showMasked
                              ? "bg-teal-100 text-teal-800"
                              : "bg-slate-200/80 text-slate-600"
                          }`}
                        >
                          {showMasked ? "PII masked" : "masked for LLM"}
                        </span>
                      )}
                    </div>
                    <div
                      className={`max-w-[85%] rounded-xl px-3 py-2 text-[13px] leading-snug shadow-sm ${
                        isCustomer
                          ? "border border-slate-200 bg-white text-slate-900"
                          : isOps
                          ? "bg-indigo-600 text-white"
                          : "border border-teal-200 bg-teal-50 text-slate-900"
                      }`}
                    >
                      <p className="whitespace-pre-wrap break-words">{displayText}</p>
                    </div>
                  </div>
                );
              })
            )}
          </div>

          {/* Ops manual message composer */}
          <div className="shrink-0 border-t border-slate-200 bg-white p-2.5 sm:p-3">
            {optedOut ? (
              <div className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                <Ban className="h-4 w-4 shrink-0" />
                Customer permanently opted out (STOP). Outbound ops & AI messaging are blocked.
              </div>
            ) : !conversation ? (
              <div className="text-xs text-slate-400">
                No conversation started yet. Open Customer Chat to initiate.
              </div>
            ) : !takeover ? (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs text-slate-600">
                <span>Enable <strong>Take Over Chat</strong> above to send a manual ops reply (blocks simultaneous AI replies).</span>
              </div>
            ) : (
              <form onSubmit={handleSend} className="flex items-center gap-2">
                <input
                  type="text"
                  value={opsDraft}
                  onChange={(e) => setOpsDraft(e.target.value)}
                  onFocus={() => onInputFocusChange(true)}
                  onBlur={() => onInputFocusChange(false)}
                  placeholder="Write a manual ops reply to the customer…"
                  disabled={sending}
                  className="min-h-11 min-w-0 flex-1 rounded-lg border border-indigo-200 bg-indigo-50/30 px-3 py-2 text-base text-slate-900 placeholder-slate-400 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100 sm:min-h-0 sm:py-2 sm:text-xs"
                />
                <button
                  type="submit"
                  disabled={sending || !opsDraft.trim()}
                  aria-label="Send manual ops reply"
                  className="inline-flex h-11 w-11 shrink-0 items-center justify-center gap-1 rounded-lg bg-indigo-600 text-xs font-semibold text-white transition hover:bg-indigo-700 disabled:bg-slate-300 sm:h-auto sm:w-auto sm:px-3 sm:py-2"
                >
                  <Send className="h-3.5 w-3.5" />
                  <span className="hidden sm:inline">Send</span>
                </button>
              </form>
            )}
          </div>
        </div>

        {/* Right: Timeline & Pending Writes */}
        <div
          className={`${
            mobileTab === "chat" ? "hidden" : "flex"
          } min-h-0 min-w-0 flex-col lg:flex lg:col-span-5`}
        >
          <div className="hidden items-center gap-1 border-b border-slate-100 bg-slate-50/70 px-3 py-2 lg:flex">
            <button
              type="button"
              onClick={() => setRightTab("timeline")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                rightTab === "timeline"
                  ? "bg-white text-slate-900 shadow-sm ring-1 ring-slate-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <History className="h-3.5 w-3.5" />
              Timeline ({timeline.length})
            </button>
            <button
              type="button"
              onClick={() => setRightTab("writes")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                rightTab === "writes"
                  ? "bg-white text-slate-900 shadow-sm ring-1 ring-slate-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <KeyRound className="h-3.5 w-3.5" />
              TMS Writes ({pending_writes.length})
              {escalatedWriteCount > 0 && (
                <span className="rounded-full bg-rose-600 px-1.5 py-0.2 text-[10px] font-bold text-white">
                  {escalatedWriteCount}
                </span>
              )}
            </button>
            <button
              type="button"
              onClick={() => setRightTab("voice")}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition ${
                rightTab === "voice"
                  ? "bg-white text-slate-900 shadow-sm ring-1 ring-slate-200"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <PhoneCall className="h-3.5 w-3.5" />
              Voice ({voice_calls.length})
            </button>
            {latestPincodeEvent && (
              <span className="ml-auto">{renderPincodeBadge()}</span>
            )}
          </div>

          <div
            onScroll={onScrollActivity}
            className="thin-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain p-3 sm:p-3.5"
          >
            {rightTab === "timeline" ? (
              timeline.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-400">
                  No timeline events recorded yet.
                </p>
              ) : (
                <ol className="relative space-y-3 border-l border-slate-200 pl-4">
                  {timeline.map((ev) => {
                    const meta = ev.metadata ?? {};
                    const isError =
                      ev.event_type.includes("escalated") ||
                      ev.event_type.includes("failed") ||
                      ev.event_type.includes("validation") ||
                      ev.event_type === "pincode_city_mismatch" ||
                      (ev.event_type === "pincode_serviceability_checked" &&
                        meta.serviceable === false);
                    const isGood =
                      ev.event_type.includes("succeeded") ||
                      ev.event_type.includes("reconciled") ||
                      ev.event_type.includes("resolved") ||
                      (ev.event_type === "pincode_serviceability_checked" &&
                        meta.serviceable === true);
                    return (
                      <li key={ev.id} className="relative">
                        <span
                          className={`absolute -left-[21px] top-1 h-2.5 w-2.5 rounded-full border-2 border-white ${
                            isError
                              ? "bg-rose-500"
                              : isGood
                              ? "bg-emerald-500"
                              : "bg-sky-500"
                          }`}
                        />
                        <div className="flex items-start justify-between gap-2">
                          <span className="text-xs font-semibold text-slate-800">
                            {formatEventLabel(ev.event_type)}
                          </span>
                          <span className="shrink-0 text-[10px] text-slate-400">
                            {formatDateTimeIST(ev.created_at)}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[11px] text-slate-500">
                          actor: <span className="font-mono text-slate-600">{ev.actor}</span>
                        </div>
                        {ev.event_type === "pincode_serviceability_checked" && (
                          <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                            <span
                              className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                                meta.serviceable === true
                                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                                  : meta.serviceable === false
                                  ? "border-rose-200 bg-rose-50 text-rose-700"
                                  : "border-slate-200 bg-slate-50 text-slate-600"
                              }`}
                            >
                              {meta.serviceable === true
                                ? "Serviceable"
                                : meta.serviceable === false
                                ? "Unserviceable"
                                : "Lookup failed"}
                            </span>
                            {meta.cached === true && (
                              <span className="rounded bg-sky-50 px-1.5 py-0.5 text-[10px] font-medium text-sky-700">
                                Cached
                              </span>
                            )}
                            {meta.lookup_failed === true && (
                              <span className="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                                Proceeding to TMS write validation
                              </span>
                            )}
                          </div>
                        )}
                        {ev.event_type === "pincode_city_mismatch" && (
                          <div className="mt-1.5">
                            <span className="inline-flex items-center rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-[10px] font-semibold text-amber-800">
                              City mismatch: {String(meta.returned_city ?? "—")} vs{" "}
                              {String(meta.shipment_city ?? "—")}
                            </span>
                          </div>
                        )}
                        {Object.keys(meta).length > 0 && (
                          <div className="mt-1 rounded-md bg-slate-50 p-2 font-mono text-[10px] text-slate-600 break-all">
                            {Object.entries(meta)
                              .filter(([, v]) => v !== null && v !== undefined)
                              .map(([k, v]) => (
                                <div key={k}>
                                  <span className="text-slate-400">{k}:</span>{" "}
                                  {typeof v === "object" ? JSON.stringify(v) : String(v)}
                                </div>
                              ))}
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ol>
              )
            ) : rightTab === "writes" ? (
              pending_writes.length === 0 ? (
                <p className="py-6 text-center text-xs text-slate-400">
                  No TMS writes recorded for this shipment.
                </p>
              ) : (
              <div className="space-y-3">
                {pending_writes.map((pw) => {
                  const canRetry =
                    pw.status === "escalated" || pw.status === "failed_retryable";
                  return (
                    <div
                      key={pw.action_intent_id}
                      className="rounded-lg border border-slate-200 bg-slate-50/60 p-3 text-xs"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-slate-900">
                          {humanizeCode(pw.action)}
                        </span>
                        <StatusBadge value={pw.status} />
                      </div>
                      <div className="mt-2 space-y-1 font-mono text-[10px] text-slate-600 break-all">
                        <div>
                          <span className="text-slate-400">action_intent_id:</span>{" "}
                          {pw.action_intent_id}
                        </div>
                        <div>
                          <span className="text-slate-400">idempotency_key:</span>{" "}
                          {pw.idempotency_key}
                        </div>
                        <div className="flex flex-wrap gap-x-3">
                          <span>
                            <span className="text-slate-400">attempts:</span> {pw.attempts}
                          </span>
                          {pw.last_http_status != null && (
                            <span>
                              <span className="text-slate-400">http:</span>{" "}
                              {pw.last_http_status}
                            </span>
                          )}
                        </div>
                        {pw.last_error && (
                          <div className="rounded bg-rose-50 px-2 py-1 text-rose-700">
                            {pw.last_error}
                          </div>
                        )}
                      </div>
                      {canRetry && (
                        <button
                          type="button"
                          onClick={() => handleRetryClick(pw.action_intent_id)}
                          disabled={retryingId === pw.action_intent_id}
                          className="mt-2.5 inline-flex items-center gap-1.5 rounded-md bg-rose-600 px-2.5 py-1.5 text-[11px] font-semibold text-white transition hover:bg-rose-700 disabled:opacity-60"
                        >
                          <RefreshCw
                            className={`h-3 w-3 ${
                              retryingId === pw.action_intent_id ? "animate-spin" : ""
                            }`}
                          />
                          Retry with same Idempotency-Key
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
              )
            ) : voice_calls.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-400">
                No voice fallback calls recorded for this shipment.
              </p>
            ) : (
              <div className="space-y-3">
                {voice_calls.map((vc) => (
                  <div
                    key={vc.id}
                    className="rounded-lg border border-violet-200 bg-violet-50/40 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 font-semibold text-slate-900">
                        <PhoneCall className="h-3.5 w-3.5 text-violet-700" />
                        {humanizeCode(vc.status)}
                        {vc.outcome ? ` • ${humanizeCode(vc.outcome)}` : ""}
                      </span>
                      <span className="rounded-full border border-violet-200 bg-white px-2 py-0.5 text-[10px] font-semibold uppercase text-violet-700">
                        {vc.provider}
                      </span>
                    </div>
                    <div className="mt-2 space-y-1 font-mono text-[10px] text-slate-600 break-all">
                      <div>
                        <span className="text-slate-400">action_intent_id:</span>{" "}
                        {vc.action_intent_id}
                      </div>
                      <div>
                        <span className="text-slate-400">idempotency_key:</span>{" "}
                        {vc.idempotency_key}
                      </div>
                      {vc.provider_call_id && (
                        <div>
                          <span className="text-slate-400">provider_call_id:</span>{" "}
                          {vc.provider_call_id}
                        </div>
                      )}
                      <div className="flex flex-wrap gap-x-3">
                        <span>
                          <span className="text-slate-400">language:</span>{" "}
                          {vc.language}
                        </span>
                        <span>
                          <span className="text-slate-400">duration:</span>{" "}
                          {vc.duration_sec}s
                        </span>
                        <span>
                          <span className="text-slate-400">cost:</span>{" "}
                          {formatCurrencyINR(vc.cost_inr, 2)}
                        </span>
                      </div>
                      {vc.outcome_write_intent_id && (
                        <div>
                          <span className="text-slate-400">outcome_write_intent_id:</span>{" "}
                          {vc.outcome_write_intent_id}
                        </div>
                      )}
                    </div>
                    {vc.summary && (
                      <div className="mt-2 rounded bg-white px-2 py-1.5 text-[11px] text-slate-700">
                        <span className="font-semibold text-slate-500">Summary: </span>
                        {vc.summary}
                      </div>
                    )}
                    {vc.script_text && (
                      <details className="mt-2 rounded bg-white px-2 py-1.5 text-[11px] text-slate-700">
                        <summary className="cursor-pointer font-semibold text-slate-500">
                          Voice script ({vc.language})
                        </summary>
                        <p className="mt-1 whitespace-pre-wrap">{vc.script_text}</p>
                      </details>
                    )}
                    <div className="mt-2 text-[10px] text-slate-400">
                      Triggered {formatDateTimeIST(vc.created_at)}
                      {vc.updated_at ? ` • updated ${formatDateTimeIST(vc.updated_at)}` : ""}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      <MobileSheet
        open={showActionsSheet}
        onClose={() => setShowActionsSheet(false)}
        title="Shipment actions"
        description={`${shipment.brand} • ${shipment.awb}`}
      >
        <div className="space-y-3">
          <a
            href={`/chat/${encodeURIComponent(shipment.awb)}`}
            target="_blank"
            rel="noreferrer"
            className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-4 text-sm font-semibold text-slate-700 active:bg-slate-50"
          >
            <ExternalLink className="h-4 w-4" />
            Customer Chat
          </a>

          {canTriggerVoice && (
            <button
              type="button"
              onClick={() => void handleVoiceFallbackClick()}
              disabled={triggeringVoice}
              className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl border border-violet-300 bg-violet-50 px-4 text-sm font-semibold text-violet-800 active:bg-violet-100 disabled:opacity-60"
            >
              <PhoneOutgoing className="h-4 w-4" />
              {triggeringVoice
                ? "Triggering Voice…"
                : latestVoiceCall
                ? "Voice Fallback Sent (Idempotent)"
                : "Trigger Voice Fallback"}
            </button>
          )}

          {conversation && conversation.state !== "resolved" && !optedOut && (
            <button
              type="button"
              onClick={() => {
                setShowActionsSheet(false);
                setMobileTab("chat");
                setShowActionPanel((v) => !v);
                setPendingAction(null);
                setActionError(null);
                setActionNotice(null);
              }}
              className="flex min-h-12 w-full items-center justify-center gap-2 rounded-xl border border-indigo-200 bg-indigo-50 px-4 text-sm font-semibold text-indigo-800 active:bg-indigo-100"
            >
              <ClipboardCheck className="h-4 w-4" />
              {showActionPanel ? "Hide TMS Action Form" : "TMS Action"}
            </button>
          )}

          {conversation && conversation.state !== "resolved" && (
            <div className="rounded-xl border border-slate-200 bg-slate-50/60 p-3">
              <label className="text-xs font-semibold text-slate-600">
                Resolve conversation
                <select
                  value={resolveOutcome}
                  onChange={(e) => setResolveOutcome(e.target.value)}
                  className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 text-base text-slate-700 outline-none focus:border-emerald-500"
                >
                  <option value="ops_resolved">Ops Resolved (Admin)</option>
                  <option value="close_politely">Closed Politely</option>
                  <option value="no_reply">No Reply</option>
                </select>
              </label>
              <button
                type="button"
                onClick={() => void handleResolveClick()}
                disabled={resolving}
                className="mt-2.5 min-h-11 w-full rounded-lg bg-emerald-600 px-3 text-sm font-semibold text-white active:bg-emerald-700 disabled:opacity-60"
              >
                {resolving ? "Resolving…" : "Resolve"}
              </button>
            </div>
          )}

          {!conversation && (
            <p className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2.5 text-xs text-slate-500">
              No conversation exists for this shipment yet. Open Customer Chat to initiate one.
            </p>
          )}
        </div>
      </MobileSheet>
    </div>
  );
}
