import React, { useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import {
  AlertCircle,
  Ban,
  CheckCheck,
  Headset,
  Package,
  Send,
  ShieldCheck,
} from "lucide-react";
import { ApiError, api } from "../api";
import type { ChatState } from "../types";
import { formatCurrencyINR, formatTimeIST, humanizeCode, languageLabel } from "../utils/format";

const POLL_INTERVAL_MS = 5000;

export default function ChatPage() {
  const { awb = "" } = useParams<{ awb: string }>();
  const [chat, setChat] = useState<ChatState | null>(null);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notFound, setNotFound] = useState(false);

  const endRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const prevCountRef = useRef<number>(0);

  const fetchChat = useCallback(async (isInitial = false) => {
    if (!awb) return;
    try {
      const data = await api.getChatState(awb);
      setChat(data);
      setError(null);
      setNotFound(false);
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setNotFound(true);
        setError("We could not find a delivery record for this tracking ID.");
      } else if (isInitial) {
        setError(err instanceof Error ? err.message : "Unable to load chat.");
      }
    } finally {
      if (isInitial) setLoading(false);
    }
  }, [awb]);

  useEffect(() => {
    setLoading(true);
    fetchChat(true);
  }, [fetchChat]);

  useEffect(() => {
    if (notFound || !awb) return;
    const timer = window.setInterval(() => {
      if (document.hidden || sending) return;
      void fetchChat(false);
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [awb, fetchChat, notFound, sending]);

  useEffect(() => {
    const count = chat?.messages.length ?? 0;
    if (count > prevCountRef.current) {
      endRef.current?.scrollIntoView({ behavior: prevCountRef.current === 0 ? "auto" : "smooth" });
    }
    prevCountRef.current = count;
  }, [chat?.messages.length]);

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const text = draft.trim();
    if (!text || sending || !chat || chat.opted_out) return;

    setSending(true);
    setError(null);
    setDraft("");

    // Optimistic bubble for responsive WhatsApp feel
    const tempId = `temp-${Date.now()}`;
    setChat((prev) =>
      prev
        ? {
            ...prev,
            messages: [
              ...prev.messages,
              {
                id: tempId,
                sender: "customer",
                text,
                created_at: new Date().toISOString(),
              },
            ],
          }
        : prev,
    );

    try {
      const updated = await api.sendChatMessage(awb, text);
      setChat(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Message could not be sent.");
      setDraft(text);
      void fetchChat(false);
    } finally {
      setSending(false);
      inputRef.current?.focus();
    }
  };

  if (loading) {
    return (
      <div className="flex h-dvh items-center justify-center bg-[#e5ddd5] p-6">
        <div className="flex flex-col items-center gap-3 rounded-2xl bg-white px-8 py-6 shadow-md">
          <div className="h-7 w-7 animate-spin rounded-full border-2 border-wa-header border-t-transparent" />
          <p className="text-sm text-slate-600">Opening delivery chat…</p>
        </div>
      </div>
    );
  }

  if (notFound && !chat) {
    return (
      <div className="flex h-dvh items-center justify-center bg-[#e5ddd5] p-6">
        <div className="max-w-sm rounded-2xl bg-white p-6 text-center shadow-md">
          <Package className="mx-auto mb-3 h-10 w-10 text-slate-400" />
          <h1 className="text-base font-semibold text-slate-900">Shipment not found</h1>
          <p className="mt-1.5 text-sm text-slate-600">
            No active NDR exists for <span className="font-mono font-medium">{awb}</span>.
          </p>
        </div>
      </div>
    );
  }

  const optedOut = Boolean(chat?.opted_out);
  const humanTakeover = Boolean(chat?.human_takeover);

  return (
    <div className="flex h-dvh w-full justify-center bg-[#d1d7db] sm:py-4">
      <div className="flex h-full w-full max-w-md flex-col overflow-hidden bg-white shadow-2xl sm:rounded-2xl">
        {/* WhatsApp-style header */}
        <header
          className="flex shrink-0 items-center gap-3 bg-wa-header px-3 py-3 text-white shadow-sm sm:px-4"
          style={{ paddingTop: "max(0.75rem, env(safe-area-inset-top))" }}
        >
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-white/15 text-sm font-semibold">
            {(chat?.brand ?? "D").slice(0, 1).toUpperCase()}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-1.5">
              <h1 className="truncate text-[15px] font-semibold leading-tight">
                {chat?.brand ?? "Dellivery"} Delivery Support
              </h1>
              <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-200" />
            </div>
            <p className="truncate text-[11px] text-emerald-100">
              {chat ? `AWB ${chat.awb_last4}` : awb}
              {chat?.cod_amount != null ? ` • COD ${formatCurrencyINR(chat.cod_amount)}` : ""}
              {humanTakeover ? " • Specialist joined" : ""}
            </p>
          </div>
          {chat && (
            <span className="rounded-full bg-white/15 px-2 py-0.5 text-[11px] font-medium text-white">
              {languageLabel(chat.language)}
            </span>
          )}
        </header>

        {/* Sub-banner for status */}
        {chat && (
          <div className="flex items-center justify-between border-b border-slate-200/80 bg-[#f7f8fa] px-3.5 py-1.5 text-[11px] text-slate-600">
            <span className="truncate">
              Issue: <strong className="font-medium text-slate-800">{humanizeCode(chat.reason_code)}</strong>
            </span>
            <span className="shrink-0 font-medium text-slate-700">
              {chat.outcome
                ? `Outcome: ${humanizeCode(chat.outcome)}`
                : humanizeCode(chat.state)}
            </span>
          </div>
        )}

        {/* Messages area */}
        <main className="wa-wallpaper thin-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 py-3 sm:py-4">
          <div className="mx-auto mb-3 max-w-[85%] rounded-lg bg-[#fff8dc] px-3 py-1.5 text-center text-[11px] text-[#54656f] shadow-sm">
            Reply <span className="font-semibold">STOP</span> anytime to opt out permanently from automated delivery messages.
          </div>

          {humanTakeover && !optedOut && (
            <div className="mx-auto mb-3 flex max-w-[90%] items-center justify-center gap-1.5 rounded-lg bg-indigo-50 px-3 py-1.5 text-[11px] font-medium text-indigo-800 shadow-sm">
              <Headset className="h-3.5 w-3.5" />
              A Dellivery support specialist is now assisting you.
            </div>
          )}

          {optedOut && (
            <div className="mx-auto mb-3 flex max-w-[90%] items-center justify-center gap-1.5 rounded-lg bg-amber-50 px-3 py-1.5 text-[11px] font-medium text-amber-900 shadow-sm">
              <Ban className="h-3.5 w-3.5" />
              You have opted out. Automated messages are paused permanently.
            </div>
          )}

          <div className="flex flex-col gap-2">
            {chat?.messages.map((msg) => {
              const isCustomer = msg.sender === "customer";
              const isOps = msg.sender === "ops";
              const isTemp = String(msg.id).startsWith("temp-");

              return (
                <div
                  key={msg.id}
                  className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
                >
                  <div
                    className={`relative max-w-[85%] rounded-lg px-3 py-2 text-[14px] leading-snug shadow-sm ${
                      isCustomer
                        ? "rounded-tr-none bg-[#d9fdd3] text-[#111b21]"
                        : isOps
                        ? "rounded-tl-none border border-indigo-100 bg-indigo-50 text-[#111b21]"
                        : "rounded-tl-none bg-white text-[#111b21]"
                    }`}
                  >
                    {isOps && (
                      <div className="mb-0.5 text-[10px] font-semibold text-indigo-700">
                        Support Specialist
                      </div>
                    )}
                    <p className="whitespace-pre-wrap break-words">{msg.text}</p>
                    <div className="mt-1 flex items-center justify-end gap-1 text-[10px] text-[#667781]">
                      <span>{formatTimeIST(msg.created_at)}</span>
                      {isCustomer && (
                        <CheckCheck
                          className={`h-3.5 w-3.5 ${isTemp ? "text-slate-400" : "text-[#53bdeb]"}`}
                        />
                      )}
                    </div>
                  </div>
                </div>
              );
            })}

            {sending && (
              <div className="flex justify-start">
                <div className="rounded-lg rounded-tl-none bg-white px-3.5 py-2.5 shadow-sm">
                  <div className="flex items-center gap-1">
                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.2s]" />
                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400 [animation-delay:-0.1s]" />
                    <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-slate-400" />
                  </div>
                </div>
              </div>
            )}
            <div ref={endRef} />
          </div>
        </main>

        {error && (
          <div className="flex items-center gap-2 border-t border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
            <AlertCircle className="h-4 w-4 shrink-0" />
            <span className="truncate">{error}</span>
          </div>
        )}

        {/* Composer */}
        <footer
          className="shrink-0 border-t border-slate-200 bg-[#f0f2f5] px-2.5 py-2"
          style={{ paddingBottom: "max(0.5rem, env(safe-area-inset-bottom))" }}
        >
          {optedOut ? (
            <div className="py-2 text-center text-xs text-slate-500">
              Messaging is disabled because you opted out.
            </div>
          ) : (
            <form onSubmit={handleSend} className="flex items-center gap-2">
              <input
                ref={inputRef}
                type="text"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                placeholder="Type a message…"
                disabled={sending}
                className="min-h-11 min-w-0 flex-1 rounded-full bg-white px-4 py-2.5 text-base text-slate-900 placeholder-slate-400 shadow-sm outline-none ring-1 ring-slate-200 focus:ring-2 focus:ring-wa-header/40 disabled:opacity-60 sm:text-sm"
              />
              <button
                type="submit"
                disabled={sending || !draft.trim()}
                aria-label="Send message"
                className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-wa-header text-white shadow-sm transition hover:bg-wa-dark disabled:cursor-not-allowed disabled:bg-slate-300"
              >
                <Send className="h-4 w-4" />
              </button>
            </form>
          )}
        </footer>
      </div>
    </div>
  );
}
