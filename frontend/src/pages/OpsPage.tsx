import { useCallback, useEffect, useRef, useState } from "react";
import {
  Ban,
  PauseCircle,
  RefreshCw,
  Search,
  SlidersHorizontal,
  X,
} from "lucide-react";
import { api } from "../api";
import type {
  OpsActionPayload,
  OpsActionResponse,
  OpsMetrics,
  ShipmentDetailResponse,
  ShipmentFilters,
  ShipmentListItem,
} from "../types";
import {
  formatCurrencyINR,
  formatRelativeSeconds,
  humanizeCode,
} from "../utils/format";
import {
  LanguageBadge,
  OutcomeTag,
  StatusBadge,
  TakeoverPill,
} from "../components/Badges";
import OpsDetailPane from "../components/OpsDetailPane";
import OpsKpiBar from "../components/OpsKpiBar";
import BrandConfigPanel from "../components/BrandConfigPanel";
import MobileSheet from "../components/MobileSheet";

const POLL_MS = 6000;
const SCROLL_PAUSE_MS = 4000;

export default function OpsPage() {
  const [activeTab, setActiveTab] = useState<"queue" | "brands">("queue");
  const [showFilters, setShowFilters] = useState(false);
  const [mobileDetailOpen, setMobileDetailOpen] = useState(false);
  const [metrics, setMetrics] = useState<OpsMetrics | null>(null);
  const [items, setItems] = useState<ShipmentListItem[]>([]);
  const [facets, setFacets] = useState<{
    brands: string[];
    reason_codes: string[];
    languages: string[];
  }>({
    brands: [],
    reason_codes: [],
    languages: ["en", "hinglish", "hi", "ta"],
  });

  const [filters, setFilters] = useState<ShipmentFilters>({});
  const [cursorStack, setCursorStack] = useState<(string | null)[]>([null]);
  const [pageMeta, setPageMeta] = useState<{
    total_matching: number;
    offset: number;
    has_more: boolean;
    next_cursor: string | null;
  }>({ total_matching: 0, offset: 0, has_more: false, next_cursor: null });
  const [selectedAwb, setSelectedAwb] = useState<string | null>(null);
  const [detail, setDetail] = useState<ShipmentDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const [lastSyncedAt, setLastSyncedAt] = useState<Date | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [syncing, setSyncing] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [inputFocused, setInputFocused] = useState(false);
  const [scrollPaused, setScrollPaused] = useState(false);
  const scrollTimerRef = useRef<number | null>(null);
  const filtersRef = useRef(filters);
  const selectedAwbRef = useRef(selectedAwb);
  const currentCursor = cursorStack[cursorStack.length - 1] ?? null;
  const cursorRef = useRef<string | null>(currentCursor);
  const reqSeqRef = useRef(0);

  filtersRef.current = filters;
  selectedAwbRef.current = selectedAwb;
  cursorRef.current = currentCursor;

  const updateFilters = useCallback((updater: (prev: ShipmentFilters) => ShipmentFilters) => {
    setCursorStack([null]);
    setFilters(updater);
  }, []);

  const isPaused = inputFocused || scrollPaused;

  const markScrollActivity = useCallback(() => {
    setScrollPaused(true);
    if (scrollTimerRef.current !== null) {
      window.clearTimeout(scrollTimerRef.current);
    }
    scrollTimerRef.current = window.setTimeout(() => {
      setScrollPaused(false);
    }, SCROLL_PAUSE_MS);
  }, []);

  useEffect(() => {
    return () => {
      if (scrollTimerRef.current !== null) {
        window.clearTimeout(scrollTimerRef.current);
      }
    };
  }, []);

  const refreshAll = useCallback(async (awbOverride?: string | null) => {
    const seq = ++reqSeqRef.current;
    setSyncing(true);
    try {
      const [m, list] = await Promise.all([
        api.getOpsMetrics(),
        api.listOpsShipments(filtersRef.current, { cursor: cursorRef.current, limit: 50 }),
      ]);
      if (seq !== reqSeqRef.current) return;
      setMetrics(m);
      setItems(list.items);
      setPageMeta({
        total_matching: list.total_matching ?? list.count,
        offset: list.offset ?? 0,
        has_more: Boolean(list.has_more),
        next_cursor: list.next_cursor ?? null,
      });
      if (list.facets) setFacets(list.facets);

      const targetAwb = awbOverride !== undefined ? awbOverride : selectedAwbRef.current;
      const inList = targetAwb ? list.items.some((i) => i.awb === targetAwb) : false;
      const effectiveAwb = inList
        ? targetAwb
        : list.items.length > 0
        ? list.items[0].awb
        : null;
      if (effectiveAwb !== selectedAwbRef.current) {
        setSelectedAwb(effectiveAwb);
        selectedAwbRef.current = effectiveAwb;
      }
      if (effectiveAwb) {
        const d = await api.getOpsShipmentDetail(effectiveAwb);
        if (seq !== reqSeqRef.current) return;
        if (selectedAwbRef.current === effectiveAwb) {
          setDetail(d);
        }
      } else {
        setDetail(null);
      }

      setLastSyncedAt(new Date());
      setLoadError(null);
    } catch (err) {
      if (seq === reqSeqRef.current) {
        setLoadError(err instanceof Error ? err.message : "Failed to sync ops data.");
      }
    } finally {
      if (seq === reqSeqRef.current) {
        setSyncing(false);
      }
    }
  }, []);

  // Initial load & when filters or page cursor change
  useEffect(() => {
    void refreshAll();
  }, [filters, currentCursor, refreshAll]);

  // 6-second auto-refresh (paused while typing or actively scrolling or tab hidden)
  useEffect(() => {
    const poll = window.setInterval(() => {
      if (document.hidden || isPaused) return;
      void refreshAll();
    }, POLL_MS);
    return () => window.clearInterval(poll);
  }, [isPaused, refreshAll]);

  // Tick relative "last synced" label every second
  useEffect(() => {
    const tick = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, []);

  const selectShipment = async (awb: string) => {
    setSelectedAwb(awb);
    selectedAwbRef.current = awb;
    setMobileDetailOpen(true);
    setDetailLoading(true);
    try {
      const d = await api.getOpsShipmentDetail(awb);
      if (selectedAwbRef.current === awb) {
        setDetail(d);
        setLoadError(null);
      }
    } catch (err) {
      if (selectedAwbRef.current === awb) {
        setLoadError(err instanceof Error ? err.message : "Failed to load shipment.");
      }
    } finally {
      if (selectedAwbRef.current === awb) {
        setDetailLoading(false);
      }
    }
  };

  const handleToggleTakeover = async (conversationId: string, enabled: boolean) => {
    await api.setHumanTakeover(conversationId, enabled, "ops_agent");
    await refreshAll(selectedAwbRef.current);
  };

  const handleSendOpsMessage = async (conversationId: string, text: string) => {
    await api.sendOpsMessage(conversationId, text, "ops_agent");
    await refreshAll(selectedAwbRef.current);
  };

  const handleResolve = async (conversationId: string, outcome: string) => {
    await api.resolveConversation(conversationId, outcome, "ops_agent");
    await refreshAll(selectedAwbRef.current);
  };

  const handleExecuteAction = async (
    conversationId: string,
    payload: OpsActionPayload,
  ): Promise<OpsActionResponse> => {
    const result = await api.executeOpsAction(conversationId, {
      ...payload,
      actor: payload.actor ?? "ops_agent",
    });
    await refreshAll(selectedAwbRef.current);
    return result;
  };

  const handleRetryWrite = async (actionIntentId: string) => {
    await api.retryPendingWrite(actionIntentId);
    await refreshAll(selectedAwbRef.current);
  };

  const handleTriggerVoiceFallback = async (awb: string) => {
    await api.triggerVoiceFallback(awb);
    await refreshAll(selectedAwbRef.current);
  };

  const hasActiveFilters = Object.values(filters).some(Boolean);
  const activeFilterCount = [
    filters.reason_code,
    filters.brand,
    filters.language,
    filters.status,
    filters.needs_attention,
    filters.escalated,
    filters.opted_out,
  ].filter(Boolean).length;

  return (
    <div className="flex h-dvh flex-col bg-slate-100 lg:h-full">
      {/* Top Bar */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-2.5 shadow-sm sm:gap-3 sm:px-5 sm:py-3">
        <div className="flex min-w-0 flex-1 items-center gap-2.5 sm:flex-none sm:gap-3">
          <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-wa-header text-sm font-bold text-white shadow-sm">
            D
          </div>
          <div className="min-w-0">
            <h1 className="truncate text-sm font-bold leading-tight text-slate-900 sm:text-base">
              <span className="sm:hidden">Dellivery NDR Ops</span>
              <span className="hidden sm:inline">Dellivery NDR Rescue — Ops Console</span>
            </h1>
            <p className="hidden text-[11px] text-slate-500 sm:block">
              Gurugram NDR Desk • Live queue polling every 6s
            </p>
          </div>
        </div>

        <nav
          className={`order-3 w-full items-center gap-1 rounded-lg bg-slate-100 p-1 sm:order-none sm:w-auto ${
            mobileDetailOpen ? "hidden lg:flex" : "flex"
          }`}
        >
          <button
            type="button"
            onClick={() => {
              setActiveTab("queue");
              setShowFilters(false);
            }}
            className={`min-h-10 flex-1 rounded-md px-3 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none ${
              activeTab === "queue"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            Queue
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveTab("brands");
              setMobileDetailOpen(false);
              setShowFilters(false);
            }}
            className={`min-h-10 flex-1 rounded-md px-3 py-1.5 text-xs font-semibold transition sm:min-h-0 sm:flex-none ${
              activeTab === "brands"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-500 hover:text-slate-800"
            }`}
          >
            Brand Config
          </button>
        </nav>

        <div className="flex shrink-0 items-center gap-2">
          {isPaused ? (
            <span className="inline-flex min-h-9 items-center gap-1 rounded-full border border-amber-200 bg-amber-50 px-2.5 py-1 text-[11px] font-medium text-amber-800">
              <PauseCircle className="h-3.5 w-3.5" />
              <span className="hidden sm:inline">
                Auto-sync paused ({inputFocused ? "typing" : "scrolling"})
              </span>
              <span className="sm:hidden">Paused</span>
            </span>
          ) : (
            <span className="inline-flex min-h-9 items-center gap-1.5 rounded-full border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-medium text-emerald-700">
              <span className="h-2 w-2 rounded-full bg-emerald-500 animate-pulse" />
              <span className="hidden sm:inline">
                Live • synced {formatRelativeSeconds(lastSyncedAt, nowMs)}
              </span>
              <span className="sm:hidden">Live</span>
            </span>
          )}

          <button
            type="button"
            onClick={() => void refreshAll()}
            disabled={syncing}
            aria-label="Refresh queue"
            className="inline-flex h-10 w-10 items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white text-xs font-medium text-slate-700 shadow-sm transition hover:bg-slate-50 disabled:opacity-60 sm:h-auto sm:w-auto sm:px-3 sm:py-1.5"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${syncing ? "animate-spin" : ""}`} />
            <span className="hidden sm:inline">Refresh</span>
          </button>
        </div>
      </header>

      {/* Main Content */}
      <main
        className={`flex min-h-0 flex-1 flex-col gap-2.5 pb-[max(0.75rem,env(safe-area-inset-bottom))] sm:gap-3 sm:p-4 ${
          mobileDetailOpen ? "p-2" : "p-3"
        }`}
      >
        {loadError && (
          <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
            {loadError}
          </div>
        )}

        {activeTab === "queue" ? (
          <>
            {/* KPI Bar */}
            <div
              className={`shrink-0 ${
                mobileDetailOpen ? "hidden lg:block" : ""
              }`}
            >
              <OpsKpiBar metrics={metrics} />
            </div>

            {/* Filter Bar */}
            <section
              className={`${
                mobileDetailOpen ? "hidden lg:flex" : "flex"
              } shrink-0 items-center gap-2 rounded-xl border border-slate-200 bg-white px-2.5 py-2 shadow-sm sm:px-3 sm:py-2.5`}
            >
              <div className="relative min-w-0 flex-1 lg:min-w-[180px] lg:max-w-[240px]">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  value={filters.q ?? ""}
                  onChange={(e) => updateFilters((f) => ({ ...f, q: e.target.value }))}
                  onFocus={() => setInputFocused(true)}
                  onBlur={() => setInputFocused(false)}
                  placeholder="Search AWB or NDR ID…"
                  className="min-h-11 w-full rounded-lg border border-slate-200 bg-slate-50 py-2 pl-8 pr-2.5 text-base text-slate-900 placeholder-slate-400 outline-none focus:border-teal-500 focus:bg-white sm:min-h-0 sm:py-1.5 sm:text-xs"
                />
              </div>

              <div className="hidden min-w-0 flex-1 flex-wrap items-center gap-2 lg:flex">
                <select
                  value={filters.reason_code ?? ""}
                  onChange={(e) => updateFilters((f) => ({ ...f, reason_code: e.target.value }))}
                  onFocus={() => setInputFocused(true)}
                  onBlur={() => setInputFocused(false)}
                  className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 outline-none"
                >
                  <option value="">All Reasons</option>
                  {facets.reason_codes.map((r) => (
                    <option key={r} value={r}>
                      {humanizeCode(r)}
                    </option>
                  ))}
                </select>

                <select
                  value={filters.brand ?? ""}
                  onChange={(e) => updateFilters((f) => ({ ...f, brand: e.target.value }))}
                  onFocus={() => setInputFocused(true)}
                  onBlur={() => setInputFocused(false)}
                  className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 outline-none"
                >
                  <option value="">All Brands</option>
                  {facets.brands.map((b) => (
                    <option key={b} value={b}>
                      {b}
                    </option>
                  ))}
                </select>

                <select
                  value={filters.language ?? ""}
                  onChange={(e) => updateFilters((f) => ({ ...f, language: e.target.value }))}
                  onFocus={() => setInputFocused(true)}
                  onBlur={() => setInputFocused(false)}
                  className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 outline-none"
                >
                  <option value="">All Languages</option>
                  <option value="en">English (EN)</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi (हिन्दी)</option>
                  <option value="ta">Tamil (தமிழ்)</option>
                </select>

                <select
                  value={filters.status ?? ""}
                  onChange={(e) => updateFilters((f) => ({ ...f, status: e.target.value }))}
                  onFocus={() => setInputFocused(true)}
                  onBlur={() => setInputFocused(false)}
                  className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 outline-none"
                >
                  <option value="">All Statuses</option>
                  <option value="uncontacted">Uncontacted</option>
                  <option value="open">Open</option>
                  <option value="confirming">Confirming</option>
                  <option value="collecting_address">Collecting Address</option>
                  <option value="executing">Executing</option>
                  <option value="resolved">Resolved</option>
                  <option value="escalated">Escalated</option>
                  <option value="opted_out">Opted Out</option>
                  <option value="closed_politely">Close Politely</option>
                  <option value="no_reply">No Reply</option>
                </select>

                <button
                  type="button"
                  onClick={() =>
                    updateFilters((f) => ({
                      ...f,
                      needs_attention: f.needs_attention === "true" ? "" : "true",
                    }))
                  }
                  className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                    filters.needs_attention === "true"
                      ? "border-violet-300 bg-violet-50 text-violet-800"
                      : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Needs Attention
                </button>

                <button
                  type="button"
                  onClick={() =>
                    updateFilters((f) => ({
                      ...f,
                      escalated: f.escalated === "true" ? "" : "true",
                    }))
                  }
                  className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                    filters.escalated === "true"
                      ? "border-rose-300 bg-rose-50 text-rose-700"
                      : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Escalated Only
                </button>

                <button
                  type="button"
                  onClick={() =>
                    updateFilters((f) => ({
                      ...f,
                      opted_out: f.opted_out === "true" ? "" : "true",
                    }))
                  }
                  className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                    filters.opted_out === "true"
                      ? "border-amber-300 bg-amber-50 text-amber-800"
                      : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  Opted Out
                </button>

                {hasActiveFilters && (
                  <button
                    type="button"
                    onClick={() => updateFilters(() => ({}))}
                    className="inline-flex items-center gap-1 rounded-lg px-2 py-1.5 text-xs font-medium text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                  >
                    <X className="h-3.5 w-3.5" />
                    Clear
                  </button>
                )}
              </div>

              <button
                type="button"
                onClick={() => setShowFilters(true)}
                className={`inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-lg border px-3 text-xs font-semibold transition active:bg-slate-100 lg:hidden ${
                  activeFilterCount > 0
                    ? "border-teal-300 bg-teal-50 text-teal-800"
                    : "border-slate-200 bg-white text-slate-700"
                }`}
              >
                <SlidersHorizontal className="h-4 w-4" />
                Filters
                {activeFilterCount > 0 && (
                  <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-teal-600 px-1 text-[10px] font-bold text-white">
                    {activeFilterCount}
                  </span>
                )}
              </button>
            </section>

        {/* Split-Pane Queue + Detail */}
        <section className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-12">
          {/* Queue */}
          <div
            className={`${
              mobileDetailOpen ? "hidden" : "flex"
            } min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:col-span-4 lg:flex`}
          >
            <div className="flex shrink-0 items-center justify-between border-b border-slate-100 px-3.5 py-2.5">
              <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                NDR Queue
              </span>
              <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                {pageMeta.total_matching > 0
                  ? `${pageMeta.offset + 1}–${pageMeta.offset + items.length} of ${pageMeta.total_matching}`
                  : "0"}
              </span>
            </div>

            <div
              onScroll={markScrollActivity}
              className="thin-scroll min-h-0 flex-1 divide-y divide-slate-100 overflow-y-auto overscroll-contain"
            >
              {items.length === 0 ? (
                <div className="p-8 text-center text-xs text-slate-400">
                  No shipments match the current filters.
                </div>
              ) : (
                items.map((item) => {
                  const active = item.awb === selectedAwb;
                  return (
                    <button
                      key={item.awb}
                      type="button"
                      onClick={() => void selectShipment(item.awb)}
                      aria-current={active ? "true" : undefined}
                      className={`min-h-[76px] w-full px-3.5 py-3.5 text-left transition active:bg-teal-50/70 ${
                        active
                          ? "border-l-4 border-l-wa-header bg-teal-50/50"
                          : "border-l-4 border-l-transparent hover:bg-slate-50"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex min-w-0 items-center gap-1.5">
                          <span className="truncate font-mono text-xs font-bold text-slate-900">
                            {item.awb}
                          </span>
                          <LanguageBadge lang={item.language} />
                          {item.human_takeover && <TakeoverPill compact />}
                        </div>
                        <StatusBadge value={item.conversation_state} />
                      </div>

                      <div className="mt-1 flex items-center justify-between gap-2 text-[11px] text-slate-600">
                        <span className="truncate font-medium">
                          {item.brand}
                          {item.city ? ` • ${item.city}` : ""}
                        </span>
                        <span className="shrink-0 font-mono text-slate-500">
                          {formatCurrencyINR(item.cod_amount)}
                        </span>
                      </div>

                      <div className="mt-1 flex flex-wrap items-center gap-1.5">
                        <span className="text-[10px] text-slate-500">
                          {humanizeCode(item.reason_code)}
                        </span>
                        {item.outcome && <OutcomeTag outcome={item.outcome} />}
                        {item.opted_out && (
                          <span className="inline-flex items-center gap-0.5 rounded bg-amber-50 px-1 py-0.5 text-[10px] font-medium text-amber-800">
                            <Ban className="h-2.5 w-2.5" />
                            STOP
                          </span>
                        )}
                      </div>

                      {item.last_message && (
                        <p className="mt-1.5 truncate text-[11px] text-slate-400">
                          {item.last_message_sender === "ops" ? "Ops: " : ""}
                          {item.last_message}
                        </p>
                      )}
                    </button>
                  );
                })
              )}
            </div>
            {(cursorStack.length > 1 || pageMeta.has_more) && (
              <div className="flex items-center justify-between border-t border-slate-100 bg-slate-50 px-3 py-2 text-[11px]">
                <button
                  type="button"
                  disabled={cursorStack.length <= 1 || syncing}
                  onClick={() => setCursorStack((s) => (s.length > 1 ? s.slice(0, -1) : s))}
                  className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40 sm:min-h-0 sm:px-2 sm:py-1"
                >
                  Previous
                </button>
                <span className="text-slate-500">
                  Page {cursorStack.length}
                </span>
                <button
                  type="button"
                  disabled={!pageMeta.has_more || !pageMeta.next_cursor || syncing}
                  onClick={() => {
                    if (pageMeta.next_cursor) {
                      setCursorStack((s) => [...s, pageMeta.next_cursor]);
                    }
                  }}
                  className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 font-medium text-slate-700 hover:bg-slate-100 disabled:opacity-40 sm:min-h-0 sm:px-2 sm:py-1"
                >
                  Next
                </button>
              </div>
            )}
          </div>

          {/* Detail Pane */}
          <div
            className={`${
              mobileDetailOpen ? "flex" : "hidden"
            } min-h-0 min-w-0 flex-1 flex-col lg:col-span-8 lg:flex`}
          >
            <OpsDetailPane
              detail={detail}
              loading={detailLoading}
              onBackToQueue={() => setMobileDetailOpen(false)}
              onToggleTakeover={handleToggleTakeover}
              onSendOpsMessage={handleSendOpsMessage}
              onResolve={handleResolve}
              onExecuteAction={handleExecuteAction}
              onRetryWrite={handleRetryWrite}
              onTriggerVoiceFallback={handleTriggerVoiceFallback}
              onInputFocusChange={setInputFocused}
              onScrollActivity={markScrollActivity}
            />
          </div>
        </section>
          </>
        ) : (
          <BrandConfigPanel />
        )}
      </main>

      <MobileSheet
        open={showFilters}
        onClose={() => setShowFilters(false)}
        title="Filter queue"
        description={`${pageMeta.total_matching} matching NDR${pageMeta.total_matching === 1 ? "" : "s"}`}
        footer={
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => updateFilters(() => ({}))}
              disabled={!hasActiveFilters}
              className="min-h-11 flex-1 rounded-lg border border-slate-200 bg-white px-3 text-sm font-semibold text-slate-700 active:bg-slate-50 disabled:opacity-40"
            >
              Clear all
            </button>
            <button
              type="button"
              onClick={() => setShowFilters(false)}
              className="min-h-11 flex-1 rounded-lg bg-wa-header px-3 text-sm font-semibold text-white active:opacity-95"
            >
              Show results
            </button>
          </div>
        }
      >
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3">
            <label className="text-xs font-semibold text-slate-600">
              Reason
              <select
                value={filters.reason_code ?? ""}
                onChange={(e) =>
                  updateFilters((f) => ({ ...f, reason_code: e.target.value }))
                }
                className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 text-base text-slate-700 outline-none focus:border-teal-500"
              >
                <option value="">All Reasons</option>
                {facets.reason_codes.map((r) => (
                  <option key={r} value={r}>
                    {humanizeCode(r)}
                  </option>
                ))}
              </select>
            </label>

            <label className="text-xs font-semibold text-slate-600">
              Brand
              <select
                value={filters.brand ?? ""}
                onChange={(e) => updateFilters((f) => ({ ...f, brand: e.target.value }))}
                className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-3 text-base text-slate-700 outline-none focus:border-teal-500"
              >
                <option value="">All Brands</option>
                {facets.brands.map((b) => (
                  <option key={b} value={b}>
                    {b}
                  </option>
                ))}
              </select>
            </label>

            <div className="grid grid-cols-2 gap-3">
              <label className="text-xs font-semibold text-slate-600">
                Language
                <select
                  value={filters.language ?? ""}
                  onChange={(e) =>
                    updateFilters((f) => ({ ...f, language: e.target.value }))
                  }
                  className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-base text-slate-700 outline-none focus:border-teal-500"
                >
                  <option value="">All</option>
                  <option value="en">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi</option>
                  <option value="ta">Tamil</option>
                </select>
              </label>

              <label className="text-xs font-semibold text-slate-600">
                Status
                <select
                  value={filters.status ?? ""}
                  onChange={(e) =>
                    updateFilters((f) => ({ ...f, status: e.target.value }))
                  }
                  className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-white px-2.5 text-base text-slate-700 outline-none focus:border-teal-500"
                >
                  <option value="">All</option>
                  <option value="uncontacted">Uncontacted</option>
                  <option value="open">Open</option>
                  <option value="confirming">Confirming</option>
                  <option value="collecting_address">Collecting Address</option>
                  <option value="executing">Executing</option>
                  <option value="resolved">Resolved</option>
                  <option value="escalated">Escalated</option>
                  <option value="opted_out">Opted Out</option>
                  <option value="closed_politely">Close Politely</option>
                  <option value="no_reply">No Reply</option>
                </select>
              </label>
            </div>
          </div>

          <div>
            <span className="text-xs font-semibold text-slate-600">Quick filters</span>
            <div className="mt-1.5 grid grid-cols-1 gap-2">
              <button
                type="button"
                onClick={() =>
                  updateFilters((f) => ({
                    ...f,
                    needs_attention: f.needs_attention === "true" ? "" : "true",
                  }))
                }
                className={`flex min-h-11 items-center justify-between rounded-lg border px-3 text-sm font-medium transition ${
                  filters.needs_attention === "true"
                    ? "border-violet-300 bg-violet-50 text-violet-800"
                    : "border-slate-200 bg-white text-slate-600"
                }`}
              >
                Needs Attention
                <span
                  className={`h-2.5 w-2.5 rounded-full ${
                    filters.needs_attention === "true" ? "bg-violet-600" : "bg-slate-300"
                  }`}
                />
              </button>
              <button
                type="button"
                onClick={() =>
                  updateFilters((f) => ({
                    ...f,
                    escalated: f.escalated === "true" ? "" : "true",
                  }))
                }
                className={`flex min-h-11 items-center justify-between rounded-lg border px-3 text-sm font-medium transition ${
                  filters.escalated === "true"
                    ? "border-rose-300 bg-rose-50 text-rose-700"
                    : "border-slate-200 bg-white text-slate-600"
                }`}
              >
                Escalated Only
                <span
                  className={`h-2.5 w-2.5 rounded-full ${
                    filters.escalated === "true" ? "bg-rose-600" : "bg-slate-300"
                  }`}
                />
              </button>
              <button
                type="button"
                onClick={() =>
                  updateFilters((f) => ({
                    ...f,
                    opted_out: f.opted_out === "true" ? "" : "true",
                  }))
                }
                className={`flex min-h-11 items-center justify-between rounded-lg border px-3 text-sm font-medium transition ${
                  filters.opted_out === "true"
                    ? "border-amber-300 bg-amber-50 text-amber-800"
                    : "border-slate-200 bg-white text-slate-600"
                }`}
              >
                Opted Out
                <span
                  className={`h-2.5 w-2.5 rounded-full ${
                    filters.opted_out === "true" ? "bg-amber-600" : "bg-slate-300"
                  }`}
                />
              </button>
            </div>
          </div>
        </div>
      </MobileSheet>
    </div>
  );
}
