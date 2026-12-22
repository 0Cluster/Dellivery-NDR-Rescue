import React, { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  Ban,
  Bot,
  CheckCircle2,
  ExternalLink,
  Eye,
  EyeOff,
  Headset,
  History,
  KeyRound,
  PhoneCall,
  PhoneOutgoing,
  RefreshCw,
  Send,
  ShieldAlert,
  User,
} from "lucide-react";
import type { ShipmentDetailResponse } from "../types";
import {
  formatCurrencyINR,
  formatDateTimeIST,
  formatEventLabel,
  formatTimeIST,
  humanizeCode,
} from "../utils/format";
import { LanguageBadge, OutcomeTag, StatusBadge } from "./Badges";

interface OpsDetailPaneProps {
  detail: ShipmentDetailResponse | null;
  loading: boolean;
  onToggleTakeover: (conversationId: string, enabled: boolean) => Promise<void>;
  onSendOpsMessage: (conversationId: string, text: string) => Promise<void>;
  onResolve: (conversationId: string, outcome: string) => Promise<void>;
  onRetryWrite: (actionIntentId: string) => Promise<void>;
  onTriggerVoiceFallback: (awb: string) => Promise<void>;
  onInputFocusChange: (focused: boolean) => void;
  onScrollActivity: () => void;
}

export default function OpsDetailPane({
  detail,
  loading,
  onToggleTakeover,
  onSendOpsMessage,
  onResolve,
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

  const prevAwbRef = useRef<string | null>(null);

  useEffect(() => {
    const awb = detail?.shipment.awb ?? null;
    if (awb !== prevAwbRef.current) {
      prevAwbRef.current = awb;
      setOpsDraft("");
      setActionError(null);
      setActionNotice(null);
      if (detail?.pending_writes.some((w) => w.status === "escalated" || w.status === "failed_retryable")) {
        setRightTab("writes");
      } else {
        setRightTab("timeline");
      }
    }
  }, [detail?.shipment.awb, detail?.pending_writes]);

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
      setRightTab("voice");
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "Voice fallback failed.");
    } finally {
      setTriggeringVoice(false);
    }
  };

  const latestVoiceCall = voice_calls[0] ?? null;
  const canTriggerVoice =
    Boolean(conversation) &&
    conversation?.state === "escalated" &&
    conversation?.outcome === "no_reply" &&
    !optedOut;

  const addr = shipment.address;

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-200 px-4 py-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="font-mono text-sm font-bold text-slate-900">{shipment.awb}</h2>
            <span className="text-xs font-medium text-slate-600">{shipment.brand}</span>
            <StatusBadge value={shipment.status} />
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
            {shipment.phone_ref && <span className="font-mono">{shipment.phone_ref}</span>}
          </div>
          {addr && (addr.line1 || addr.city || addr.pincode) && (
            <p className="mt-1 truncate text-[11px] text-slate-500">
              {[addr.line1, addr.landmark, addr.city, addr.pincode].filter(Boolean).join(", ")}
            </p>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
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
              onClick={handleVoiceFallbackClick}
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
              onClick={handleTakeoverClick}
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
          className={`flex items-center gap-2 border-b px-4 py-1.5 text-xs ${
            actionError
              ? "border-rose-200 bg-rose-50 text-rose-700"
              : "border-emerald-200 bg-emerald-50 text-emerald-700"
          }`}
        >
          {actionError ? (
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
          ) : (
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
          )}
          <span className="flex-1">{actionError ?? actionNotice}</span>
          <button
            type="button"
            onClick={() => {
              setActionError(null);
              setActionNotice(null);
            }}
            className="text-[11px] font-medium underline opacity-80 hover:opacity-100"
          >
            dismiss
          </button>
        </div>
      )}

      {/* Split body: Transcript | Timeline & Writes */}
      <div className="grid min-h-0 flex-1 grid-cols-1 divide-y divide-slate-200 lg:grid-cols-12 lg:divide-x lg:divide-y-0">
        {/* Left: Transcript & Ops Composer */}
        <div className="flex min-h-[360px] flex-col lg:col-span-7 lg:min-h-0">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/70 px-3.5 py-2">
            <div className="flex items-center gap-2 text-xs font-medium text-slate-700">
              <span>Transcript</span>
              {conversation && <StatusBadge value={conversation.state} />}
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setShowMasked((v) => !v)}
                className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
                  showMasked
                    ? "border-teal-300 bg-teal-50 text-teal-800"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
                title="Compare ops-authorized text vs masked text sent to Gemini"
              >
                {showMasked ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
                {showMasked ? "Showing: Masked to LLM" : "Showing: Ops View"}
              </button>

              {conversation && conversation.state !== "resolved" && (
                <div className="flex items-center gap-1">
                  <select
                    value={resolveOutcome}
                    onChange={(e) => setResolveOutcome(e.target.value)}
                    onFocus={() => onInputFocusChange(true)}
                    onBlur={() => onInputFocusChange(false)}
                    className="rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700 outline-none"
                  >
                    <option value="ops_resolved">Ops Resolved</option>
                    <option value="reattempt">Re-attempt</option>
                    <option value="address_update">Address Update</option>
                    <option value="prepaid">Prepaid</option>
                    <option value="rto">RTO</option>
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

          <div
            onScroll={onScrollActivity}
            className="thin-scroll flex-1 space-y-2.5 overflow-y-auto bg-slate-50/40 p-3.5"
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
          <div className="border-t border-slate-200 bg-white p-3">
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
                  className="flex-1 rounded-lg border border-indigo-200 bg-indigo-50/30 px-3 py-2 text-xs text-slate-900 placeholder-slate-400 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                />
                <button
                  type="submit"
                  disabled={sending || !opsDraft.trim()}
                  className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white transition hover:bg-indigo-700 disabled:bg-slate-300"
                >
                  <Send className="h-3.5 w-3.5" />
                  Send
                </button>
              </form>
            )}
          </div>
        </div>

        {/* Right: Timeline & Pending Writes */}
        <div className="flex min-h-[300px] flex-col lg:col-span-5 lg:min-h-0">
          <div className="flex items-center gap-1 border-b border-slate-100 bg-slate-50/70 px-3 py-2">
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
              <span
                title={`Pincode ${String(latestPincodeMeta.pincode ?? "")} • ${
                  latestPincodeMeta.cached === true ? "cached" : "live lookup"
                }`}
                className={`ml-auto inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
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
            )}
          </div>

          <div
            onScroll={onScrollActivity}
            className="thin-scroll flex-1 overflow-y-auto p-3.5"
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
    </div>
  );
}
