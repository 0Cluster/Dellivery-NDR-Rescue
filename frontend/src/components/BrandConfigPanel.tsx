import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  Building2,
  CheckCircle2,
  ChevronLeft,
  RotateCcw,
  Save,
} from "lucide-react";
import { api } from "../api";
import type {
  BrandConfigItem,
  BrandConfigUpdatePayload,
} from "../types";
import {
  formatDateTimeIST,
  humanizeCode,
  languageLabel,
} from "../utils/format";

const ACTION_LABELS: Record<string, string> = {
  reattempt: "Schedule re-attempt",
  address: "Update delivery address",
  payment_mode: "Switch to prepaid",
  rto: "Confirm return (RTO)",
  opt_out: "Permanent STOP opt-out",
};

function draftFromItem(item: BrandConfigItem): BrandConfigUpdatePayload {
  return {
    tone: item.tone,
    allowed_actions: [...item.allowed_actions],
    languages: [...item.languages],
    escalation_note: item.escalation_note ?? "",
  };
}

export default function BrandConfigPanel() {
  const [items, setItems] = useState<BrandConfigItem[]>([]);
  const [actions, setActions] = useState<string[]>([]);
  const [languages, setLanguages] = useState<string[]>([
    "en",
    "hinglish",
    "hi",
    "ta",
  ]);
  const [selectedBrand, setSelectedBrand] = useState<string | null>(null);
  const [mobileEditorOpen, setMobileEditorOpen] = useState(false);
  const [draft, setDraft] = useState<BrandConfigUpdatePayload | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const selectedItem = useMemo(
    () => items.find((item) => item.brand === selectedBrand) ?? null,
    [items, selectedBrand],
  );

  const loadConfigs = useCallback(async (preferredBrand?: string | null) => {
    setLoading(true);
    setError(null);
    try {
      const resp = await api.listBrandConfigs();
      setItems(resp.items);
      setActions(resp.actions);
      setLanguages(resp.languages);
      const target =
        preferredBrand &&
        resp.items.some((item) => item.brand === preferredBrand)
          ? preferredBrand
          : resp.items.find((item) => item.brand === "Snitch")?.brand ??
            resp.items[0]?.brand ??
            null;
      setSelectedBrand(target);
      const item = resp.items.find((it) => it.brand === target) ?? null;
      setDraft(item ? draftFromItem(item) : null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load brand configs.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadConfigs();
  }, [loadConfigs]);

  const selectBrand = (item: BrandConfigItem) => {
    setSelectedBrand(item.brand);
    setDraft(draftFromItem(item));
    setMobileEditorOpen(true);
    setError(null);
    setNotice(null);
  };

  const toggleLanguage = (lang: string) => {
    if (!draft) return;
    setDraft({
      ...draft,
      languages: draft.languages.includes(lang)
        ? draft.languages.filter((l) => l !== lang)
        : [...draft.languages, lang],
    });
    setNotice(null);
  };

  const toggleAction = (action: string) => {
    if (!draft || action === "opt_out") return;
    setDraft({
      ...draft,
      allowed_actions: draft.allowed_actions.includes(action)
        ? draft.allowed_actions.filter((a) => a !== action)
        : [...draft.allowed_actions, action],
    });
    setNotice(null);
  };

  const save = async () => {
    if (!selectedBrand || !draft) return;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await api.updateBrandConfig(selectedBrand, {
        tone: draft.tone.trim(),
        allowed_actions: draft.allowed_actions,
        languages: draft.languages,
        escalation_note: draft.escalation_note?.trim() || null,
      });
      setItems((prev) =>
        prev.map((item) => (item.brand === updated.brand ? updated : item)),
      );
      setDraft(draftFromItem(updated));
      setNotice(`Saved brand config for ${updated.brand}.`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save brand config.");
    } finally {
      setSaving(false);
    }
  };

  const reset = () => {
    if (!selectedItem) return;
    setDraft(draftFromItem(selectedItem));
    setError(null);
    setNotice("Reverted unsaved changes.");
  };

  const editableActions = actions.filter((a) => a !== "opt_out");

  return (
    <section className="grid min-h-0 flex-1 grid-cols-1 gap-3 lg:grid-cols-12">
      <div
        className={`${
          mobileEditorOpen ? "hidden" : "flex"
        } min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm lg:col-span-4 lg:flex`}
      >
        <div className="flex shrink-0 items-center justify-between border-b border-slate-100 px-3.5 py-2.5">
          <span className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-500">
            <Building2 className="h-3.5 w-3.5" />
            Brand Configs
          </span>
          <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
            {items.length}
          </span>
        </div>
        <div className="thin-scroll min-h-0 flex-1 divide-y divide-slate-100 overflow-y-auto overscroll-contain">
          {loading && items.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-400">Loading brand configs…</div>
          ) : items.length === 0 ? (
            <div className="p-8 text-center text-xs text-slate-400">No brands configured.</div>
          ) : (
            items.map((item) => {
              const active = item.brand === selectedBrand;
              const prepaidDisabled = !item.allowed_actions.includes("payment_mode");
              return (
                <button
                  key={item.brand}
                  type="button"
                  onClick={() => selectBrand(item)}
                  className={`min-h-[68px] w-full px-3.5 py-3.5 text-left transition active:bg-teal-50/70 ${
                    active
                      ? "border-l-4 border-l-wa-header bg-teal-50/50"
                      : "border-l-4 border-l-transparent hover:bg-slate-50"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-xs font-bold text-slate-900">
                      {item.brand}
                    </span>
                    {prepaidDisabled && (
                      <span className="shrink-0 rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                        Prepaid off
                      </span>
                    )}
                  </div>
                  <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-500">
                    <span>{humanizeCode(item.tone)}</span>
                    <span>•</span>
                    <span>{item.languages.map((l) => languageLabel(l)).join(", ")}</span>
                  </div>
                </button>
              );
            })
          )}
        </div>
      </div>

      <div
        className={`${
          mobileEditorOpen ? "flex" : "hidden"
        } min-h-0 min-w-0 flex-1 flex-col lg:col-span-8 lg:flex`}
      >
        {selectedItem && draft ? (
          <div className="thin-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain rounded-xl border border-slate-200 bg-white p-3 shadow-sm sm:p-4 lg:max-h-[calc(100vh-230px)]">
            <div className="flex flex-wrap items-start justify-between gap-2 border-b border-slate-100 pb-3">
              <div className="flex min-w-0 items-start gap-1">
                <button
                  type="button"
                  onClick={() => setMobileEditorOpen(false)}
                  aria-label="Back to brand list"
                  className="-ml-1 inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-slate-600 active:bg-slate-100 lg:hidden"
                >
                  <ChevronLeft className="h-5 w-5" />
                </button>
                <div className="min-w-0">
                  <h2 className="truncate text-base font-bold text-slate-900">
                    {selectedItem.brand}
                  </h2>
                  <p className="mt-0.5 text-[11px] text-slate-500">
                    Last updated {formatDateTimeIST(selectedItem.updated_at)}
                  </p>
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={reset}
                  disabled={saving}
                  className="inline-flex min-h-10 items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 text-xs font-medium text-slate-700 shadow-sm transition hover:bg-slate-50 disabled:opacity-60 sm:min-h-0 sm:py-1.5"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Reset
                </button>
                <button
                  type="button"
                  onClick={() => void save()}
                  disabled={saving}
                  className="inline-flex min-h-10 items-center gap-1.5 rounded-lg bg-wa-header px-3 text-xs font-semibold text-white shadow-sm transition hover:opacity-95 disabled:opacity-60 sm:min-h-0 sm:py-1.5"
                >
                  <Save className="h-3.5 w-3.5" />
                  {saving ? "Saving…" : "Save Changes"}
                </button>
              </div>
            </div>

            {error && (
              <div className="mt-3 flex items-start gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                {error}
              </div>
            )}
            {notice && (
              <div className="mt-3 flex items-start gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800">
                <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                {notice}
              </div>
            )}

            <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
              <div>
                <label className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                  Tone
                </label>
                <input
                  type="text"
                  value={draft.tone}
                  onChange={(e) => {
                    setDraft({ ...draft, tone: e.target.value });
                    setNotice(null);
                  }}
                  placeholder="e.g. warm_empathetic"
                  className="mt-1.5 min-h-11 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-base text-slate-900 outline-none focus:border-teal-500 focus:bg-white sm:min-h-0 sm:text-xs"
                />
                <p className="mt-1 text-[10px] text-slate-400">
                  Injected into the masked-context LLM prompt as brand tone guidance.
                </p>
              </div>

              <div>
                <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                  Languages
                </span>
                <div className="mt-1.5 flex flex-wrap gap-2">
                  {languages.map((lang) => {
                    const checked = draft.languages.includes(lang);
                    return (
                      <label
                        key={lang}
                        className={`inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm transition sm:min-h-0 sm:gap-1.5 sm:px-2.5 sm:py-1.5 sm:text-xs ${
                          checked
                            ? "border-teal-300 bg-teal-50 text-teal-900"
                            : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleLanguage(lang)}
                          className="h-4 w-4 accent-teal-600 sm:h-3.5 sm:w-3.5"
                        />
                        {languageLabel(lang)}
                      </label>
                    );
                  })}
                </div>
                <p className="mt-1 text-[10px] text-slate-400">
                  Guides opener fallback + LLM prompt; explicit customer language is still mirrored.
                </p>
              </div>
            </div>

            <div className="mt-4">
              <span className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                Allowed actions
              </span>
              <div className="mt-1.5 grid grid-cols-1 gap-2 sm:grid-cols-2">
                {editableActions.map((action) => {
                  const checked = draft.allowed_actions.includes(action);
                  return (
                    <label
                      key={action}
                      className={`flex min-h-11 cursor-pointer items-center justify-between gap-2 rounded-lg border px-3 py-2.5 text-sm transition sm:min-h-0 sm:py-2 sm:text-xs ${
                        checked
                          ? "border-teal-200 bg-teal-50/60 text-slate-800"
                          : "border-slate-200 bg-slate-50 text-slate-500"
                      }`}
                    >
                      <span>{ACTION_LABELS[action] ?? humanizeCode(action)}</span>
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleAction(action)}
                        className="h-4 w-4 shrink-0 accent-teal-600 sm:h-3.5 sm:w-3.5"
                      />
                    </label>
                  );
                })}
                <label className="flex min-h-11 cursor-not-allowed items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900 sm:min-h-0 sm:py-2 sm:text-xs">
                  <span>{ACTION_LABELS.opt_out}</span>
                  <input
                    type="checkbox"
                    checked
                    disabled
                    readOnly
                    className="h-4 w-4 shrink-0 accent-amber-700 sm:h-3.5 sm:w-3.5"
                  />
                </label>
              </div>
              <p className="mt-1 text-[10px] text-slate-400">
                STOP opt-out is always enforced for safety and cannot be disabled.
              </p>
            </div>

            <div className="mt-4">
              <label className="text-[11px] font-semibold uppercase tracking-wide text-slate-500">
                Escalation note
              </label>
              <textarea
                value={draft.escalation_note ?? ""}
                onChange={(e) => {
                  setDraft({ ...draft, escalation_note: e.target.value });
                  setNotice(null);
                }}
                rows={3}
                placeholder="Note shown to ops when a disallowed action is requested or a case needs human help."
                className="mt-1.5 min-h-24 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-base text-slate-900 outline-none focus:border-teal-500 focus:bg-white sm:text-xs"
              />
            </div>
          </div>
        ) : (
          <div className="flex h-full min-h-[240px] items-center justify-center rounded-xl border border-slate-200 bg-white p-8 text-xs text-slate-400 shadow-sm">
            {loading ? "Loading brand configs…" : "Select a brand to edit its config."}
          </div>
        )}
      </div>
    </section>
  );
}
