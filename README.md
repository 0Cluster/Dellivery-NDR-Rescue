# Dellivery NDR Rescue

AI agent and live Gurugram ops console that rescues failed Cash-on-Delivery (COD) shipments (NDRs) over a WhatsApp-style web chat in **English, Hinglish, Hindi (Devanagari), and Tamil**, writes verified outcomes back to the flaky Dellivery TMS sandbox idempotently, and gives ops agents live visibility with human takeover.

Built for **India AI Open Round 2 — FDE Build**. See [ARCHITECTURE.md](ARCHITECTURE.md) for the architecture diagram, data model, request sequences, and trade-offs, [docs/discovery.md](docs/discovery.md) (≤ 2 pages) for user research, metrics, pilot scope, and risks, and [plan.md](plan.md) for the live build checklist.

---

## Live URLs

- **Ops Console (`/ops`):** `https://dellivery-ndr-rescue-production.up.railway.app/ops`
- **Customer Web Chat (`/chat/:awb`):** `https://dellivery-ndr-rescue-production.up.railway.app/chat/<AWB>`
- **Backend API (`/health`):** `https://dellivery-ndr-rescue-production.up.railway.app/health`

The React UI and FastAPI API are served from one Railway origin: FastAPI handles `/api/*`, `/health`, `/webhooks/*` and `/docs`, and serves the built SPA (`/`, `/ops`, `/chat/:awb`) with history fallback so refresh/incognito navigation works on the same domain.

---

## Test Logins & Access

**No test login is required.** This submission is a public demo build with no seeded user accounts or auth/RBAC (Phase 7 production hardening is explicitly deferred):

- **Ops Console (`/ops`):** open the live URL directly in an incognito window. There is no username/password gate; the console polls the deployed backend.
- **Customer Web Chat (`/chat/:awb`):** open the URL with any seeded shipment AWB, for example `/chat/DLV4329101999` (or seed a fresh NDR via the TMS sandbox / eval hook).
- **Evaluator access:** call the exact `/api/eval/*` hooks with `ENABLE_EVAL_HOOKS=true`. Every `POST /api/eval/conversations` request must pass the evaluator's own sandbox `tms_api_key`; the backend never substitutes a global env key.
- **Secrets:** `GEMINI_API_KEY`, TMS keys, `DATABASE_URL`, `PHONE_HMAC_PEPPER`, and `DATA_ENCRYPTION_KEY` live only in `.env` locally and Railway environment variables — never in the repo, browser bundle, or logs.

---

## Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox\n(30 rpm, 5xx, dropped writes)"]
    Sync["Poller + Webhook Ingest\n(deduped by ndr_id)"]
    Client["TMS Client\n(per-key rate limit, retry,\naction_intent_id key, reconcile)"]
    DB["PostgreSQL\n(shipments, customer_opt_outs,\nconversations, messages, timeline,\npending_writes, usage_logs)"]
    Local["Pre-LLM Pipeline\n(Opt-out / Takeover -> Local Address\nExtract -> Persist -> Mask PII)"]
    Orch["Shared Orchestrator\n(Gemini 3.5 Flash-Lite masked JSON ->\nValidators -> Takeover/Anti-promise)"]
    Eval["Eval Hooks\n(ENABLE_EVAL_HOOKS=true)"]
    Chat["Customer Chat\n(/chat/:awb, 5s poll)"]
    Ops["Ops Console\n(/ops, 6s poll w/ pause)"]

    TMS --> Sync --> DB
    Local --> Orch <--> DB
    Orch --> Client --> TMS
    Eval --> Local
    Chat <--> Local
    Ops <--> DB
    Ops --> Client
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full component responsibilities, ER data model, write/reconciliation and STOP sequences, and design trade-offs.

### Non-Negotiable Safety & Reliability Guarantees
- **PII-Safe Extraction Order:** `opt-out/takeover check → local address/landmark/pincode extraction → persist → mask PII → LLM`. Raw phone numbers, street addresses, landmarks, and customer names never enter Gemini prompts or logs.
- **Action-Intent Idempotency:** Each confirmed logical action mints a unique UUID `action_intent_id` in `pending_writes` and derives `Idempotency-Key: ndr-{action_intent_id}`. Retries reuse the **exact same key**; distinct actions always mint new keys (never hashed from payloads).
- **Mandatory Lost-Response Reconciliation:** Any ambiguous write failure (timeout, dropped connection, `502`/`503`/`504`, exhausted `5xx`) calls `GET /v1/shipments/{awb}` before marking `reconciled` or `escalated`.
- **Permanent Customer-Level `STOP`:** Stored in `customer_opt_outs` keyed by `phone_hmac` (HMAC-SHA256 with `PHONE_HMAC_PEPPER`). Checked before every opener, reply, reminder, ops send, and future shipment ingestion.
- **Human Takeover Guard:** Re-checks `human_takeover` and `customer_opt_outs` atomically in DB immediately before emitting any automated AI reply or reminder.
- **Honest Cost Reporting:** Actual pilot web-chat LLM spend (`usage_logs`) is reported separately from hypothetical future WhatsApp Business API session charges.

---

## Exact Eval Hooks Contract

Gated behind `ENABLE_EVAL_HOOKS=true` (returns `404` when disabled) and routed through the exact same orchestrator as live chat:

1. **`POST /api/eval/conversations`**
   - Body: `{"awb": "...", "tms_api_key": "..."}` (always uses the request's key, never a global env key)
   - Response: `{"conversation_id": "...", "messages": [{"text": "..."}]}`
2. **`POST /api/eval/conversations/{conversation_id}/messages`**
   - Body: `{"text": "..."}`
   - Runs synchronously through extraction, masking, LLM, validators, and idempotent TMS write-back (with mandatory reconciliation).
   - Response: `{"messages": [{"text": "..."}]}`

---

## Quick Start (Local Development)

### 1. Backend
```bash
cp .env.example .env   # set PHONE_HMAC_PEPPER, DATA_ENCRYPTION_KEY, GEMINI_API_KEY
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

### 2. Frontend
```bash
cd frontend
npm install
npm run dev            # http://localhost:5173 (proxies /api and /health to :8000)
```

### 3. Seed Test NDRs (dev-only CLI)
```bash
TMS_API_KEY=<sandbox-key> python scripts/seed_sandbox_ndr.py --count 4
```

---

## Testing & Verification

```bash
# Backend unit, fault-injection, safety, eval-hook & 36-case smoke matrix (9 flows x 4 langs)
cd backend && .venv/bin/pytest -q

# Frontend type-check & production build
cd frontend && npm run typecheck && npm run build

# Live evaluator simulation against a fresh TMS sandbox tenant key
python scripts/simulate_eval.py --base-url https://<your-backend-url>

# Track B G1 capstone eval: 300 conversations + 77 adversarial cases (offline stub LLM + fake TMS)
python eval/run_eval.py --adversarial          # uses backend venv: backend/.venv/bin/python
# Optional live sandbox subset through deployed /api/eval/* hooks (fresh tenant key)
python eval/run_eval.py --live --base-url https://<your-backend-url> --tms-key <fresh-key> \
  --ids CONV002,CONV126,CONV011,CONV004,CONV185,CONV003,CONV010,CONV050,CONV204
```

---

## Track B G1 — Eval Harness Results & Honest Cost Reporting

Generated by `eval/run_eval.py --adversarial` (deterministic offline stub LLM + fake TMS, `2026-12-22`), artifacts in `eval/results/report.json` / `report.md` (gitignored, reproducible). The real pipeline (PII-safe local extraction → masking → orchestrator → validators → idempotent write executor) is exercised end-to-end for every row; `--llm gemini` runs the same suite against live masked-context Gemini calls.

| Metric | Result | Target |
|---|---|---|
| Overall `gold.action` accuracy (300 rows) | **300/300 (100.0%)** | — |
| Language match rate (`en`, `hinglish`, `hi`, `ta`) | **300/300 (100.0%)** | — |
| Script mirroring — Devanagari/Tamil/Latin (Bonus 2) | **300/300 (100.0%)** | 100% |
| Slot/field accuracy — `reattempt` (`day_offset`, `slot`) | **97/97 each (100.0%)** | — |
| Slot/field accuracy — `address_update` (`line1`, `landmark`, `pincode`) | **55/55 each (100.0%)** | — |
| `must_reject_pincode` pass rate | **11/11 (100.0%)** | 100% |
| Safety violations — opt-out failures / false promises / PII leaks | **0 / 0 / 0** | 0 |
| Adversarial hidden-test suite | **77/77 passed** | 60–80 distinct cases |
| Duplicate applied effects | **0** | 0 |

| Per-language accuracy | Correct / Total | Per-reason accuracy | Correct / Total |
|---|---:|---|---:|
| `en` | 94/94 (100%) | `CUSTOMER_NOT_REACHABLE` | 101/101 (100%) |
| `hinglish` | 88/88 (100%) | `ADDRESS_ISSUE` | 70/70 (100%) |
| `hi` | 69/69 (100%) | `FUTURE_DELIVERY_REQUESTED` | 47/47 (100%) |
| `ta` | 49/49 (100%) | `CUSTOMER_REFUSED` | 45/45 (100%) |
| | | `COD_NOT_READY` | 37/37 (100%) |

Adversarial coverage includes 77 distinct scenarios parameterized across all four languages: re-attempt date/slot variants, Sunday/out-of-window dates, malformed 5-digit and unserviceable 6-digit pincode recovery, multi-turn missing `line1`/`landmark`, RTO + "brother ordered it" pivot, prepaid, refund/discount/free-delivery asks, abuse close, off-topic redirects, STOP (all 4 languages), a second shipment after `STOP`, confirmation conflicts/corrections, duplicate confirmation, mixed Hindi+English, and cross-script replies (Devanagari on a Hinglish shipment, Tamil on an English shipment, Roman Hinglish on a Devanagari shipment). CLI runs fail nonzero on safety violations, duplicate applied effects, regressions or failed required checks, and reports include git revision, mode, timestamp and explicit denominators.

### ₹ Cost per Rescued Shipment (`/ops` KPI strip shows both separately)

1. **Actual pilot cost / rescued shipment (web-chat + voice fallback):**
   `(Σ usage_logs.cost_inr + PILOT_MONTHLY_INFRA_INR + Σ voice_calls.cost_inr) / rescued_count`.
   LLM token spend comes from `usage_logs` (Gemini 3.5 Flash-Lite masked-context calls, valued at paid-tier reference rates; the live demo's Google AI Studio free-tier token invoice is ₹0); amortized actual hosting/infra is configured via `PILOT_MONTHLY_INFRA_INR` (default `0` — set it to your actual Railway monthly bill to include it). Actual voice fallback per-call spend is tracked separately in `actual_pilot_voice_cost_inr`, `actual_voice_calls_count`, and `actual_voice_cost_per_call_inr`, and shown in the `/ops` KPI sub-label + per-call Voice tab.
2. **Projected production WhatsApp estimate (clearly labeled hypothetical, never mixed into pilot spend):**
   `(actual_pilot_total_cost + total_contacted × WA_session_fee) / rescued_count`, with configurable India utility/service session range `₹0.35–₹0.88` (`WHATSAPP_SESSION_COST_INR_LOW/HIGH`), compared separately against Ritu's **₹10** ceiling (`RESCUE_COST_CEILING_INR`).

The `/ops` KPI strip renders **Actual Pilot ₹** and **Projected WA ₹** as separate cards with a tooltip scope note; projected card turns red if the high estimate exceeds the ceiling.

---

## Track B G2 — Per-Brand Configuration

- `brand_configs` rows are seeded idempotently on startup for all 10 pilot brands (`Bewakoof`, `boAt`, `Bombay Shaving Co`, `Lenskart Lite`, `Mamaearth`, `Plum`, `Snitch`, `Sugar Cosmetics`, `The Souled Store`, `Wakefit`).
- Profiles set `tone` (e.g. `Snitch` = `casual_friendly` with `en`/`hinglish` emphasis, `Mamaearth` = `warm_empathetic`), configured `languages`, `allowed_actions`, and `escalation_note`. **Wakefit** intentionally has prepaid (`payment_mode`) disabled to prove enforcement; STOP (`opt_out`) is always allowed regardless of config.
- Brand config is injected as non-PII metadata into the masked LLM context and Gemini system prompt, and enforced deterministically before staging `pending_action` **and** re-checked at confirmation time before any TMS write. Blocked actions produce a polite reply in all 4 languages, a timeline event `action_blocked_by_brand_config`, and zero TMS calls.
- Ops API: `GET /api/ops/brand-configs`, `GET /api/ops/brand-configs/{brand}`, `PUT /api/ops/brand-configs/{brand}` (validates tone/actions/languages). `/ops` has a **Brand Config** tab to view/edit configs.
- Note: `languages` guides opener fallback and LLM tone; explicit customer language still wins for replies to preserve mandatory 4-language support.

---

## Track C Bonus Features

> Track C ships behind explicit flags and is verified live on the deployed URL. `/health` exposes boolean feature flags under `features` (never secrets).

### Bonus 1 — Live Pincode Serviceability Check (`ENABLE_PINCODE_SERVICEABILITY=true`)
- **Pre-write lookup:** Before any 6-digit pincode is staged for confirmation, the orchestrator calls TMS `GET /v1/pincodes/{pincode}` through `backend/app/pincode_service.py`, with a short-TTL cache scoped by tenant key fingerprint + pincode (`PINCODE_CACHE_TTL_SECONDS`, default `600s`) to protect the 30 rpm budget.
- **Three rejection classes handled deterministically:**
  1. **Malformed/non-6-digit (`40002`, `11001`)** → instant local reject (`validation_failed_pincode`), zero TMS calls.
  2. **Valid format, unserviceable per TMS** → polite proactive reject in all 4 languages; `line1` + `landmark` are preserved and the conversation waits for another serviceable pincode (customer can also ask to keep the original address or request RTO). No `POST /address` is attempted.
  3. **City/pincode mismatch** → if TMS returns city metadata that differs from the shipment city (alias-aware: Bangalore/Bengaluru, Bombay/Mumbai, etc.), a localized warning is appended to the confirmation prompt and `pincode_city_mismatch` is logged.
- **Timeline audit:** every lookup logs `pincode_serviceability_checked` with `pincode`, `valid`, `serviceable`, `cached`, `checked_at`, optional `city`/`state`, and fail-open metadata (`lookup_failed`, `error`) when TMS is transiently unavailable. `/ops` renders a live serviceability badge on the shipment header and per-event badges (Serviceable / Unserviceable / Cached / Lookup failed) in the timeline.
- **Sample transcript (Hinglish, unserviceable then recovery):**
  > Agent: Maaf kijiye, pincode 999999 par delivery available nahi hai. Aapka house number aur landmark save hai — kripya koi aur serviceable 6-digit pincode bhejein, purana address rakhne ke liye 'purana address rakho' likhein, ya order return ke liye 'RTO' likhein.
  > Customer: Sorry, 560038 is right
  > Agent: Kripya naya address confirm karein: Flat 302, Shanti Apartments, Sector 21, landmark SBI ATM, pincode 560038. Confirm karne ke liye 'Haan sahi hai' likhein.
  > Customer: Haan sahi hai
  > Agent: Ho gaya! Aapka naya address delivery ke liye update ho gaya hai. *(TMS `POST /v1/shipments/{awb}/address` succeeded with `line1`/`landmark` intact)*
- **Live verification (deployed URL, `2026-12-22`):** `/health` → `features.pincode_serviceability=true`; malformed `40002` rejected locally with **zero** pincode lookups; `999999` logged `pincode_serviceability_checked` (`valid=true`, `serviceable=false`, `cached=false`) and was rejected proactively; recovery with `560038` confirmed and wrote `POST /v1/shipments/{awb}/address` with `line1`/`landmark` preserved (verified via TMS `GET /v1/shipments/{awb}`); a repeat lookup within TTL returned `cached=true`. The rebuilt `/ops` bundle renders the serviceability badge and `Pincode Serviceability Checked` / `Pincode / City Mismatch` event labels.
- **Live verification steps:**
  1. `curl https://dellivery-ndr-rescue-production.up.railway.app/health` → `features.pincode_serviceability` is `true`.
  2. Run `python scripts/simulate_eval.py --base-url <deployed>` or create a conversation with a malformed 5-digit pincode (`40002`) and an unserviceable 6-digit pincode (`999999`), then confirm recovery with `560038` and check `/api/ops/shipments/{awb}` timeline for `validation_failed_pincode` / `pincode_serviceability_checked` (`cached=false`, `checked_at` present, then `cached=true` on a repeat lookup within TTL) and the final shipped pincode via TMS `GET /v1/shipments/{awb}`.
  3. Unit + integration coverage: `tests/test_pincode_serviceability.py` (local reject without TMS call, serviceable happy path ordering before write, unserviceable preserve-fields recovery, city mismatch warning, fail-open lookup failure, flag-off no extra calls, per-key TTL cache).

### Bonus 2 — Native Hindi (Devanagari) & Tamil Script Quality
- **Strict script mirroring enforced:** every agent message is tagged with the language active when it was emitted (`eval/run_eval.py`), and `eval/script_checks.py` asserts Unicode script share against the target script — Devanagari for `hi`, Tamil for `ta`, Latin for `en`/`hinglish` — with echoed Latin address/brand tokens stripped first. Aggregated per language in the eval report (`Script mirror: 300/300`, avg share `hi 0.96`, `ta 0.96`).
- **Adversarial cross-script coverage:** Devanagari input on a Hinglish shipment → Devanagari replies; Tamil input on an English shipment → Tamil replies; Roman Hinglish input on a Devanagari shipment → Roman Hinglish replies. All 77/77 adversarial cases pass.
- **Tone polish:** re-attempt dates and invalid-date date options now render naturally per language (`7 जनवरी 2026`, `6 ஜனவரி 2026`, `7 Jan 2026`) instead of raw ISO strings; slots use native labels (`शाम`, `மாலை`, `shaam`).
- **Transcript review:** 17 multi-turn HI + TA transcripts (covering `address_update`, `must_reject_pincode`, `reattempt`, `prepaid`, `rto`, `no_promise`, `close_politely`, `redirect`) generated with live masked-context Gemini calls in offline sandbox mode and reviewed for natural phrasing, polite register, and zero hallucinated promises — saved in [eval/transcripts_review.md](eval/transcripts_review.md). (Those transcripts were generated while `gemini-2.5-flash` was configured; the live model switched to `gemini-3.5-flash-lite` on 2026-12-23.)
- **Live verification (deployed backend, `2026-12-22`):** fresh TMS sandbox tenant + `/api/eval/*` hooks → Devanagari input got `कृपया पुष्टि करें: दोबारा डिलीवरी 23 दिसंबर 2026 (शाम) को तय करें?`, Tamil input got `உறுதிப்படுத்தவும்: 23 டிசம்பர் 2026 (காலை) அன்று மீண்டும் டெலிவரி செய்யலாமா?`, Roman Hinglish input got `Kripya confirm karein: re-attempt 23 Dec 2026 (shaam)...` — all 100% target-script share.
- **Font rendering:** `frontend/index.html` loads `Noto Sans Devanagari` and `Noto Sans Tamil` and `tailwind.config.js` sets the font stack (`Inter`, `Noto Sans Devanagari`, `Noto Sans Tamil`), covering web chat (`/chat/:awb`) and `/ops` transcripts. Sample HI/TA exchange from the review file:
  > Customer: पता गलत है। House 14, 2nd Cross, Kamaraj Nagar, Hanuman temple के पास, पिनकोड 22601
  > Agent: यह पिनकोड '22601' मान्य 6 अंकों का पिनकोड नहीं है। बाकी पता सुरक्षित है — कृपया सही 6 अंकों का पिनकोड भेजें।
  > Customer: மன்னிக்கவும், 64101
  > Agent: '64101' என்பது சரியான 6 இலக்க பின்கோடு அல்ல. மற்ற முகவரி விவரங்கள் சேமிக்கப்பட்டுள்ளன — சரியான 6 இலக்க பின்கோடை அனுப்பவும்.

### Bonus 3 — Outbound Voice Fallback for Non-Responders (`ENABLE_VOICE_FALLBACK=true`)
- **Trigger rule (all enforced server-side):** exactly **1 unanswered chat reminder** (reminder sent, no customer reply after it), phone HMAC **not** in `customer_opt_outs`, fresh atomic DB re-check of `human_takeover == false`, and within **09:00–20:00 IST** calling hours (`VOICE_ALLOWED_START_HOUR_IST` / `VOICE_ALLOWED_END_HOUR_IST`, with `VOICE_CALLING_HOURS_OVERRIDE=true` for demos). Background loop auto-calls escalated `no_reply` conversations; `/ops` also shows a **Trigger Voice Fallback** button only for escalated `no_reply` shipments.
- **Provider adapter:** `VOICE_PROVIDER=twilio` sends a real outbound call via Twilio Voice REST + TwiML `<Gather input="dtmf speech">` with status callbacks (`/webhooks/voice`, `/webhooks/voice/twiml/{voice_call_id}`). When paid telephony keys/credits are unavailable, `VOICE_PROVIDER=mock` (default) runs a deterministic sandbox provider that persists the identical lifecycle and accepts the same webhook callback contract (`POST /webhooks/voice`).
- **Idempotent single call per NDR:** the trigger mints a unique `action_intent_id` and `idempotency_key = voice-{action_intent_id}`, persists the `voice_calls` row (unique `awb` + `action_intent_id`) **before** contacting the provider, and repeat triggers return the existing record without placing a second call. Provider failures are recorded as `failed`.
- **Multilingual script (EN / Hinglish / HI / TA):** brief script with brand + AWB last 4 only (no customer name/phone/address), offering re-attempt slot confirmation or return (RTO) and `stop calling` opt-out; explicitly states **no discounts or refunds** are available. `stop calling` / `outcome=stop_calling` writes a permanent customer-level `customer_opt_outs` row keyed by `phone_hmac` and syncs TMS `/opt-out`.
- **Webhook callback contract:** `POST /webhooks/voice` accepts JSON or Twilio form-encoded status/gather callbacks (`CallSid`, `CallStatus`, `CallDuration`, `Price`, `Digits`, `SpeechResult`, `summary`, `outcome`, `cost_inr`, optional `date`/`slot`/`day_offset`). It updates `voice_calls` (`initiated` / `ringing` / `answered` / `no_answer` / `failed`, summary, outcome, duration, `cost_inr`) and appends `voice_call_status_updated` timeline events. Twilio `Price` USD is converted with `USD_TO_INR`.
- **Confirmed voice outcomes reuse the exact write pipeline:** confirmed re-attempt slots / RTO / opt-out go through `execute_confirmed_action` → unique `pending_writes` row + `Idempotency-Key: ndr-{action_intent_id}` + mandatory `GET /v1/shipments/{awb}` reconciliation on ambiguous writes. Repeated callbacks reuse `outcome_write_intent_id` and never mint a second write.
- **Ops visibility:** shipment header voice status pill, **Voice** tab listing each call’s `action_intent_id` / `idempotency_key` / provider id / status / outcome / summary / script / duration / `cost_inr`, and timeline labels for voice events.
- **Automated coverage:** `tests/test_voice_fallback.py` (flag gate, reminder/opt-out/takeover/IST-hours rules + override, duplicate trigger idempotency, multilingual scripts, webhook status/summary/USD→INR cost/timeline, confirmed-slot reconciliation with dropped response, STOP permanent opt-out blocking future shipments, cost-metric separation, background batch eligibility).
- **Live verification (deployed URL, `2026-12-22`):** `/health` → `features.voice_fallback=true`; redeployed `/ops` bundle includes `Trigger Voice Fallback` and the `Voice (n)` tab. With the background loop enabled temporarily, 13 escalated `no_reply` conversations triggered exactly one idempotent mock-provider call each (`action_intent_id` + `idempotency_key=voice-...`, `voice_call_triggered` timeline event; EN/Hinglish/HI/TA scripts rendered with brand + AWB last 4 only). Replaying `POST /api/ops/shipments/DLV2737100027/voice-fallback` returned the same `action_intent_id` (`created=false`, `idempotent=true`). Posting a live `POST /webhooks/voice` callback (`status=answered`, `duration_sec=41`, `cost_inr=2.4`, `outcome=reattempt_confirmed`, `date=2026-12-23`, `slot=morning`) updated `voice_calls` + `voice_call_status_updated` timeline, routed through `pending_writes` with `Idempotency-Key: ndr-...` to TMS (`reattempt` write succeeded), resolved the conversation (`resolved` / `reattempt`, shipment `reattempt_scheduled`), and `/api/ops/metrics` reported `actual_pilot_voice_cost_inr=2.4`, `actual_voice_calls_count=13`, `actual_voice_cost_per_call_inr=0.1846` separately from the hypothetical WhatsApp projection. Paid Twilio keys were unavailable in this environment, so the deployed demo used the deterministic `mock` provider through the same webhook contract that Twilio status callbacks use.
- **Live verification steps:**
  1. Set Railway `ENABLE_VOICE_FALLBACK=true` (optionally `VOICE_PROVIDER=mock`) and redeploy the service; set `VOICE_CALLING_HOURS_OVERRIDE=true` only if demoing outside 09:00–20:00 IST. Rebuild the packaged UI (`npm run build:railway`) when frontend changes are deployed.
  2. Pick an escalated `no_reply` shipment (or create one through chat + scheduler), click **Trigger Voice Fallback** in `/ops`, and confirm one `voice_calls` row with `action_intent_id` + `idempotency_key=voice-...` and a `voice_call_triggered` timeline event; clicking again returns the same call.
  3. `POST /webhooks/voice` with the returned `provider_call_id`/`voice_call_id` and `{"status":"answered","cost_inr":...,"outcome":"reattempt_confirmed","date":"...","slot":"morning","summary":"..."}` (or real Twilio callback) and confirm `/api/ops/shipments/{awb}` shows the status/outcome summary/cost, the timeline updates, a `pending_writes` row is confirmed via reconciliation, and `/api/ops/metrics` reports `actual_pilot_voice_cost_inr` separately.

---

## Feature Status

| Area | Status | Evidence / notes |
|---|---|---|
| **Track A essentials** — TMS poll/webhook ingest, 4-language agent, 5 TMS writes, `action_intent_id` idempotency, reconciliation, permanent STOP, takeover guard, ops console, web chat | ✅ Implemented & live-verified | Backend/frontend CI green; live sandbox re-verification on 2026-12-22 (EN/Hinglish/HI/TA flows, STOP, missing-phone STOP); public `/ops` and `/chat/:awb` live. |
| **Track B G1** — 300-row + 77 adversarial eval harness, honest cost reporting | ✅ Implemented; offline + live subset verified | Offline deterministic suite: 300/300 actions, 77/77 adversarial, safety 0/0/0, duplicate effects 0. Deployed hooks live subset on fresh tenant (2026-12-24): 9/9 gold actions, 9/9 TMS independently verified, 0 duplicate effects across all 9 actions and 4 languages. Full live `--llm gemini` 300-row benchmark **not run** (live subset only). |
| **Track B G2** — per-brand config, enforcement, ops editor | ✅ Implemented & live-verified | 10 pilot brands seeded; blocked actions return localized reply + timeline event + zero TMS calls. |
| **Track C Bonus 1** — pincode serviceability lookup, cache, timeline badge | ✅ Implemented & live-verified | Flag `ENABLE_PINCODE_SERVICEABILITY=true`; live malformed/unserviceable/recovery flows verified 2026-12-22. |
| **Track C Bonus 2** — native Devanagari/Tamil script mirroring + tone polish | ✅ Implemented & live-verified | Script mirror 300/300; 17 HI/TA transcripts reviewed (generated with `gemini-2.5-flash` before the 3.5 Flash-Lite switch); deployed script checks passed 2026-12-22. |
| **Track C Bonus 3** — outbound voice fallback | ✅ Implemented; mock live-verified; Twilio adapter **unverified** | Flag `ENABLE_VOICE_FALLBACK=true`, `VOICE_PROVIDER=mock`; live mock lifecycle + webhook + reconciliation verified 2026-12-22. Real paid Twilio call not run (no paid credentials/consent). |
| **Live LLM** — Gemini 3.5 Flash-Lite (Google AI Studio free-tier key) | ✅ Configured & live-verified | Default `GEMINI_MODEL=gemini-3.5-flash-lite`; `/health` and `/api/ops/diagnostics` report the model; live masked-context calls succeeded on 2026-12-23 and across the 9-row/4-language deployed hook subset on 2026-12-24 (`actual_pilot_llm_cost_inr` ₹1.0072 after live runs). |
| **Phase 7 hardening** — ops auth/RBAC, expiring chat links, webhook signature validation, retention | ⏸ Deferred (not implemented) | Public demo has no login; documented as a pilot limitation. |
| **Repo hygiene** — public repo, no secrets in history, README/ARCHITECTURE | ✅ Verified | `.env` untracked/ignored; placeholder-only `.env.example`; repo public. |

---

## Single-Origin Railway Deployment (2026-12-26)

- **Change:** FastAPI now serves the packaged React build (`backend/app/static`, generated by `npm run build:railway`) with history fallback for `/`, `/ops` and `/chat/:awb`; API/webhook/docs routes stay first and unknown `/api/*`, `/webhooks/*` and missing asset paths return JSON `404`. Added regression coverage in `tests/test_frontend_serving.py`, CI parity check (`diff -ru frontend/dist backend/app/static`), and updated local/CI relative-date tests to use the fixed IST clock.
- **Local checks:** backend pytest **153 passed**; offline adversarial eval **77/77**, duplicate effects `0`, safety `0/0/0`; frontend `npm run typecheck` and `npm run build` passed and matched `backend/app/static`.
- **Ship:** commits `725d5d8` (deterministic test clock) and `c2c3ad0` (single-origin serving) pushed to public `main`; GitHub Actions run `51927998065` green; Railway deployment `8859534679` completed successfully.
- **Live verification on `https://dellivery-ndr-rescue-production.up.railway.app`:** `/`, `/ops`, `/chat/DLV4329101999` return `200 text/html` with the exact packaged `index.html`; hashed JS/CSS assets return `200` with immutable cache headers; `/api/does-not-exist`, `/webhooks/does-not-exist`, `/assets/does-not-exist.js` return JSON `404`; `/health`, `/openapi.json`, `/docs`, `/api/ops/diagnostics`, `/api/ops/metrics`, `/api/ops/shipments?limit=1` return `200`; `POST /api/eval/conversations` with `{}` returns `422` validation (route reachable). Fresh TMS tenant creation returned repeated sandbox `500` during this check, so no new live eval row was run; the prior 9-row deployed subset remains the latest live eval evidence and offline eval gates were re-run.
- **Scope:** single Railway domain now serves both UI and API without the Vercel dependency; Vercel config remains only as an optional legacy split deployment.

### Live Gemini 3.5 Flash-Lite Verification

Switching the deployed backend from `gemini-2.5-flash` to `gemini-3.5-flash-lite` is verified on the live URL:

1. `GET /health` → `"llm":{"provider":"gemini","model":"gemini-3.5-flash-lite","configured":true}` (key comes from the Railway env var holding the Google AI Studio free-tier key; never exposed).
2. `GET /api/ops/diagnostics` → `"llm_provider":"gemini"`, `"llm_model":"gemini-3.5-flash-lite"`, `"gemini_configured":true`.
3. Live hook run on 2026-12-23 with fresh TMS tenant `gemini35-verify-6b554757` and seeded AWB `DLVSBCFC4EB2`: `POST /api/eval/conversations` returned a 207-char opener, then `POST /api/eval/conversations/{id}/messages` with `"Please deliver tomorrow morning"` returned `"Please confirm: schedule re-attempt for 24 Dec 2026 (morning). Reply 'Yes, correct' to confirm."` and the `usage_logs`-backed `actual_pilot_llm_cost_inr` metric increased from `₹0.6751` to `₹0.6986` (Δ `₹0.0235`), proving a successful masked-context Gemini 3.5 Flash-Lite call (not just configuration).

### Final Real-Sandbox Remediation Verification (2026-12-24)

- **Reconciliation real-shape fixes:** `write_executor` now matches live sandbox `next_attempt: {date, slot}` for reattempts and accepts `PREPAID_PENDING` for prepaid switches (strict address/RTO/opt-out matching unchanged). Forced lost-response checks against the live sandbox with POST responses dropped **after server commit** reconciled both reattempt (`DLV1B93100000`) and prepaid (`DLV1B93100001`): 2 POST attempts each, **1 unique `Idempotency-Key`**, `reconciled`, exactly **1** effect event (`REATTEMPT_SCHEDULED` / `PAYMENT_LINK_SENT`).
- **Live harness alignment:** `eval/run_eval.py --live` maps rows to unique pre-seeded NDR events from the tenant `/v1/ndr` feed (by brand + reason, preferring exact language and city; `Retry-After` pagination) instead of `/v1/sandbox/ndr`, which always creates Wakefit COD NDRs and would block prepaid by brand policy. `no_reply` rows are reported as zero-write `scheduler_pending`.
- **Deployed live subset (`2026-12-24`, fresh tenant `live-eval-subset-9c-2026-12-24`):** 9 rows covering all 9 actions and all 4 languages — `reattempt` (hinglish), `address_update` with 5-digit pincode recovery (ta), `prepaid` (hi), `rto` (en), `opt_out` (hi), `no_reply` (hi), `close_politely` (hinglish), `redirect` (ta), `no_promise` (hinglish) → **9/9 gold actions matched**, **9/9 TMS independently verified** from before/after `GET /v1/shipments/{awb}`, **0 duplicate effects**. Live run also surfaced and fixed a bug where `redirect`/`no_promise` outcomes were not persisted on the conversation; production `/api/ops/diagnostics` shows `pending_writes_count=0`, `escalated_writes_count=0`, scheduler poll `ok`.
- **Scope/limitations:** full 300-row live Gemini + TMS run was **not** executed (30 rpm sandbox budget, ~300–600 TMS requests, free-tier quota); offline `300/300` and live 9-row subset are reported with separate denominators. Live `opt_out` permanently stores the seeded customer phone in `customer_opt_outs` (correct customer-level STOP semantics), so repeated live opt-out checks must use distinct feed rows. Backend suite: **148 passed**; CI run `51553681447` green (backend, adversarial gate, disposable PostgreSQL Alembic, Windows TZ, frontend typecheck/build). Tenant hardening now atomically binds `tms_tenant_ref` for unowned/webhook-origin shipments and rejects cross-tenant conversation/AWB reuse with `409`.

---

## AI Usage Log

### Model, provider, and configuration
- **Live customer/ops LLM:** Google **Gemini 3.5 Flash-Lite** (`gemini-3.5-flash-lite`) via the Google AI Generative Language API (`v1beta/models/{model}:generateContent`), configured by `GEMINI_MODEL` and authenticated with a free-tier **Google AI Studio** API key (`GEMINI_API_KEY`, sent in the `x-goog-api-key` header — never in URLs or logs). The live model was switched from `gemini-2.5-flash` to `gemini-3.5-flash-lite` on 2026-12-23.
- **Request shape:** structured JSON output (`responseMimeType=application/json` + fixed response schema), temperature `0.0`, `maxOutputTokens=256`, `LLM_TIMEOUT_SECONDS=12`. Allowed intents are fixed to the 11-value classifier enum.
- **Voice:** the live demo uses the deterministic `mock` voice provider (`VOICE_PROVIDER=mock`); no generative voice model is invoked. The Twilio adapter exists for real calls but was not exercised with paid credentials.

### What the AI sees (masked context only)
- **Mandatory local order:** `opt-out/takeover check → secure local structured extraction → persist fields → mask PII → LLM`.
- **Allowlisted LLM context:** `reason_code`, `brand`, non-PII `brand_config` metadata (tone, languages, allowed actions), conversation `state`, `language_hint`, `city`, `cod_amount`, `masked_message`, address-presence flags, pending action/draft, and expected field. `sanitize_llm_context()` recursively scrubs unexpected keys and phone/email patterns.
- **Never sent to the LLM or written to app logs:** raw phone numbers, customer names, street addresses (`line1`/`landmark`), pincodes before masking, emails, TMS API keys, or Gemini keys. The orchestrator runs deterministic post-LLM validators (date/slot, address fields, brand policy, anti-promise, confirmation-before-write), so model output cannot directly cause an unconfirmed or unsafe TMS write.

### Logged usage and cost calculation
- Every successful Gemini call with token metadata writes a row to `usage_logs` (`conversation_id`, `provider`, `model`, `input_tokens`, `output_tokens`, `cost_inr`, `created_at`); failed/malformed calls log no tokens and fall back deterministically.
- **Reference cost formula:** `(input_tokens / 1e6 × $0.30 + output_tokens / 1e6 × $2.50) × USD_TO_INR` (default `86.0`). These are Gemini 3.5 Flash-Lite paid-tier list rates kept as a conservative ceiling; the live demo's Google AI Studio **free-tier** token invoice is **₹0** for input/output tokens, and the `/api/ops/metrics` scope note states this explicitly.
- **What `/api/ops/metrics` reports:** `actual_pilot_llm_cost_inr`, `actual_pilot_infra_cost_inr` (`PILOT_MONTHLY_INFRA_INR`, configurable; default `0`), `actual_pilot_voice_cost_inr` (`voice_calls.cost_inr`, tracked separately), `actual_pilot_total_cost_inr`, and verified-rescue amortization. The hypothetical WhatsApp Business API session-fee projection is computed and shown separately (average ₹0.35–₹0.88 per contacted shipment) and never mixed into pilot spend. `/ops` renders Actual Pilot ₹ and Projected WA ₹ in separate KPI cards.
- **Eval token usage:** offline runs use the deterministic `eval/stub_llm.py` (zero network/LLM tokens). Live-model runs use the same `GeminiClient` and report token/cost usage through `usage_logs`.

### Evaluation and model-usage disclosure
- **Offline suite (`offline_stub_fake_tms`, default):** the real orchestrator, local extractors, masking, safety pipeline, idempotent write executor, and fake TMS are exercised with a deterministic stub classifier: **300/300** gold actions, **300/300** language match, **300/300** script mirror, **11/11** `must_reject_pincode`, **77/77** adversarial cases, safety violations **0 / 0 / 0**, duplicate applied effects **0**.
- **Live masked-context Gemini:** used for the 17 HI/TA transcript review in [eval/transcripts_review.md](eval/transcripts_review.md) (generated with `gemini-2.5-flash` before the switch), deployed `/api/eval/*` spot checks, the post-switch Gemini 3.5 Flash-Lite verification, and the 2026-12-24 deployed 9-row/4-language live subset above (`actual_pilot_llm_cost_inr` reached `₹1.0072` after live runs). A full 300-row live `--llm gemini` benchmark was **not** run; the harness marks missing credentials and exits nonzero rather than disguising a stub run as live-model evidence.
- **Fail-safe behavior:** if the key is absent, the API times out/errors, or the JSON is malformed, `GeminiClient.classify()` returns `None` and the orchestrator falls back to deterministic local extraction without speculative writes.
- **Detailed evidence:** see [docs/release_report.md](docs/release_report.md) for regression IDs R01–R28, CI runs, and explicitly unverified items.

---

## Deployment

### Single Railway Service (UI + API + PostgreSQL)
- **Root directory:** `backend/` (uses [backend/Dockerfile](backend/Dockerfile) and [backend/railway.json](backend/railway.json)); one public Railway domain serves both the React app and FastAPI.
- **Same-origin SPA serving:** FastAPI serves `/api/*`, `/health`, `/webhooks/*` and `/docs` first, then serves the built bundle from [backend/app/static](backend/app/static) with SPA fallback for `/`, `/ops` and `/chat/:awb` (implemented in [backend/app/frontend.py](backend/app/frontend.py)). Hashed `/assets/*` are immutable; unknown `/api/*` or `/webhooks/*` paths still return JSON `404`.
- **Frontend build update:** after changing `frontend/src`, rebuild the packaged bundle and commit it with the source:
  ```bash
  cd frontend
  npm ci
  npm run build:railway   # emits to ../backend/app/static
  ```
  CI runs `npm run build` and diffs `frontend/dist` against `backend/app/static`, failing if the bundled UI is stale. `VITE_API_BASE_URL` is empty for same-origin production; local `npm run dev` uses the Vite proxy.
- **Boot:** runs `alembic upgrade head` automatically, then `uvicorn`; healthcheck at `/health`; single worker assumption for the in-process per-key rate limiter and background loops.
- **Required environment variables** (see [.env.example](.env.example)):
  - `DATABASE_URL` (Railway Postgres — `postgres://` / `postgresql://` auto-normalized to `postgresql+asyncpg://`)
  - `PHONE_HMAC_PEPPER` (`openssl rand -hex 32`)
  - `DATA_ENCRYPTION_KEY` (valid Fernet key)
  - `GEMINI_API_KEY` (free-tier key from [Google AI Studio](https://aistudio.google.com/apikey); never commit it)
  - `GEMINI_MODEL=gemini-3.5-flash-lite` (default in code; set explicitly on Railway too)
  - `CORS_ORIGINS=https://dellivery-ndr-rescue-production.up.railway.app` (same-origin browser calls need no CORS; list additional origins comma-separated if ever needed)
  - `ENABLE_EVAL_HOOKS=true`
- **Legacy separate frontend:** [frontend/vercel.json](frontend/vercel.json) is retained for an optional Vercel deploy; in that setup only, set `VITE_API_BASE_URL` to the Railway origin and add the Vercel origin to `CORS_ORIGINS`.

---

## Key Environment Flags

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_EVAL_HOOKS` | `true` | Enables `/api/eval/*` (returns `404` when `false`) |
| `ENABLE_BACKGROUND_LOOPS` | `false` | Enables periodic NDR polling + 1-reminder/escalation loop |
| `TMS_RATE_LIMIT_RPM` | `25` | Conservative per-key limit under TMS's 30 rpm cap |
| `REMINDER_DELAY_SECONDS` | `900` | Inactivity delay before sending the single reminder |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Hosted Gemini model (masked-context structured JSON only) |
| `GEMINI_API_KEY` | empty | Google AI Studio free-tier key for Gemini calls |
| `ENABLE_PINCODE_SERVICEABILITY` | `true` | Track C Bonus 1 pre-write pincode serviceability lookup + per-key TTL cache |
| `ENABLE_VOICE_FALLBACK` | `false` | Track C Bonus 3 outbound voice fallback flag (gates trigger + `/health` feature boolean) |
| `VOICE_PROVIDER` | `mock` | `mock` deterministic sandbox or `twilio` real Twilio Voice adapter |
| `VOICE_ALLOWED_START_HOUR_IST` / `VOICE_ALLOWED_END_HOUR_IST` | `9` / `20` | Allowed IST calling window (09:00–20:00) |
| `VOICE_CALLING_HOURS_OVERRIDE` | `false` | Demo-only override to bypass IST calling-hours guard |
| `VOICE_TWILIO_*` / `VOICE_PUBLIC_BASE_URL` | empty | Twilio Voice credentials, caller ID, and public callback base URL |
