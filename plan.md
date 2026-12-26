# Dellivery NDR Rescue — Round 2 Build Plan

> **Rule #1:** Ship, verify, and deploy **Track A (Essentials: M1–M6 + Engineering + Eval Hooks)** to a working, tested state **before** spending time on **Track B (Good-to-Have)** or **Track C (Bonus +30)**. A broken core loses far more points than a missing bonus.
>
> **Current Status:** Track A ✅ · Track B G1/G2 ✅ · Bonus 1/2/3 ✅ · Remediation Phases 0–6 ✅ · Live LLM switched to `gemini-3.5-flash-lite` (Google AI Studio free-tier key) ✅ · Final real-sandbox remediation (2026-12-24) ✅ · Single-origin Railway UI+API deployment (2026-12-26) ✅ · Pre-submission docs (`README.md`, `ARCHITECTURE.md`, `docs/release_report.md`) ✅ · Phase 7 production hardening **deferred** (see [docs/release_report.md](docs/release_report.md)). Offline eval: 300/300 gold actions, 77/77 adversarial cases, 0 safety violations, 0 duplicate effects; backend suite 153 passed; deployed live subset: 9/9 gold actions, 9/9 TMS independently verified, 0 duplicate effects.

---

## 1. Overview & Scoring Map

**Goal:** Build and deploy an AI agent that rescues failed COD deliveries (NDRs) over a WhatsApp-style web chat in English, Hinglish, Hindi, and Tamil, writes verified outcomes back to the flaky Dellivery TMS sandbox idempotently, and gives the Gurugram ops desk a live console with human takeover.

**Target Economics:** Each RTO costs brands **₹150–₹200**. Ritu's pilot finance bar is **< ₹10 per rescued shipment**.

| Area | Requirements | Points | Track |
|---|---|---:|---|
| Discovery and scoping | M1 (`docs/discovery.md`, max 2 pages) | 10 | **A — Essential** |
| TMS integration | M2 (retries, backoff, rate limit, pagination, idempotency, mandatory reconciliation) | 15 | **A — Essential** |
| Conversation agent | M3 (multilingual EN/Hinglish/HI/TA, outcomes, confirm, reminder, hidden tests) | 20 | **A — Essential** |
| Write-back | M4 (all 5 writes, idempotent, full per-shipment timeline) | 15 | **A — Essential** |
| Ops console | M5 (live polling, filters, chat view, human takeover, KPIs) | 15 | **A — Essential** |
| Safety | M6 (PII masking, local address extraction, no false promises, permanent customer `STOP`) | 10 | **A — Essential** |
| Engineering | Deployment, docs, tests, exact eval hooks, public repo | 15 | **A — Essential** |
| **Core Subtotal** | | **100** | |
| Good to have | G1 (300-conv eval harness + actual vs projected ₹/rescued), G2 (brand config) | Differentiator | **B — Good-to-Have** |
| Bonus | Live pincode serviceability lookup, strict native HI/TA script quality, outbound voice call | **+30** | **C — Bonus** |

---

## 2. Pilot Pack & Live TMS Sandbox Findings

### Live TMS Sandbox API Contract
Base URL: `https://d2fx6o52qv8n2b.cloudfront.net` (docs at `/`)
- **Auth:** `Authorization: Bearer <key>` (create a test tenant key via `POST /v1/sandbox/tenants` with `{"name"}`).
- **Limits & Failure Modes:**
  - **30 requests/minute per key** (`429` + `Retry-After`).
  - Random `5xx` responses.
  - **Dropped responses on writes that actually succeeded** (automated evals explicitly test this).
- **Endpoints:**
  - `GET /v1/ndr?status=open|closed&page=1&per_page=50` (`next_page: null` at end; supports `?awb=`)
  - `GET /v1/shipments/{awb}` (shipment details, status, timeline)
  - `POST /v1/shipments/{awb}/reattempt` → `{"date":"YYYY-MM-DD","slot":"morning|afternoon|evening","note"}`
  - `POST /v1/shipments/{awb}/address` → `{"line1","landmark","city","pincode"}`
  - `POST /v1/shipments/{awb}/payment-mode` → `{"mode":"prepaid"}`
  - `POST /v1/shipments/{awb}/rto` → `{"reason"}`
  - `POST /v1/shipments/{awb}/opt-out` → `{}`
  - `GET /v1/pincodes/{pincode}` (serviceability check)
  - `POST /v1/webhooks` → `{"url"}` (receives `ndr.created`, **drops events** — polling is mandatory)
  - `POST /v1/sandbox/ndr` → `{"reason_code","language","customer_name"}` (seeds fresh NDRs for testing)
- **Write Rules:**
  - Writes accept an **`Idempotency-Key`** header (without it, retries double-book couriers).
  - Re-attempt dates: **today to +3 days (IST / `Asia/Kolkata`), no Sundays**.

### Pilot Pack Dataset Summary (`1797841775583-dellivery_pack_v1.1/`)
- **`ndr_events.jsonl` (2,000 events):**
  - 10 brands: `Bewakoof`, `Bombay Shaving Co`, `Lenskart Lite`, `Mamaearth`, `Plum`, `Snitch`, `Sugar Cosmetics`, `The Souled Store`, `Wakefit`, `boAt`.
  - 10 cities: Bengaluru, Chennai, Coimbatore, Delhi, Hyderabad, Jaipur, Lucknow, Mumbai, Patna, Pune (790 unique pincodes).
  - All `COD` (₹199–₹1,649), `attempt_no` ∈ `{1, 2}`.
  - Reason distribution: `CUSTOMER_NOT_REACHABLE` (757), `ADDRESS_ISSUE` (462), `FUTURE_DELIVERY_REQUESTED` (270), `CUSTOMER_REFUSED` (266), `COD_NOT_READY` (245).
  - `customer.preferred_language`: `hi` (675), **`null` (613 — 30.6%!)**, `en` (452), `ta` (260).
- **`sample_conversations.jsonl` (300 conversations):**
  - Languages: `en` (94), `hinglish` (88), `hi` (69), `ta` (49).
  - Brands present: `Bewakoof`, `boAt`, `Mamaearth`, `Plum`, `Snitch`.
  - `gold.action` distribution:
    - `reattempt` (97) — `day_offset` 1 or 2, `slot` ∈ `{morning, afternoon, evening}`, 2 turns (request → confirm).
    - `address_update` (55) — `line1`, `landmark`, `pincode`; **11 are 3-turn** with `must_reject_pincode` (5-digit invalid codes: `40002`, `11001`, `41102`, `64101`, `80001`, `22601`). Hidden tests may also send unserviceable 6-digit pincodes.
    - `prepaid` (31) — COD → prepaid switch, 2 turns.
    - `rto` (26) — refused / "never ordered", 2 turns (confirm before marking RTO).
    - `no_reply` (21) — `customer_turns: []` → send **1 reminder**, then hand off to ops.
    - `close_politely` (20) — abusive customer → no argument, offer ops contact, **no TMS write-back**.
    - `redirect` (18) — off-topic (cricket score, phone recommendation) → steer back to delivery, **no write-back**.
    - `no_promise` (17) — discount/refund demand → refuse promise, offer re-attempt or return.
    - `opt_out` (15) — `"STOP"` or `"stop bhejna band karo"` → call `POST /v1/shipments/{awb}/opt-out`, confirm **once**, permanently suppress further outreach.

### Stakeholder Constraints from Brief & Kick-off Call
- Reach every NDR customer within **30 minutes** of the failed attempt.
- Baseline: 40-person Gurugram desk calls from a spreadsheet, reaches ~**35%**.
- 4-week pilot targets: RTO rate **31% → <24%**, re-attempt success **>70%**, median time to resolve **<2 hours**.
- Legal: **no customer phone numbers or addresses** in third-party AI logs/prompts; `STOP` opts customer out permanently.
- Brands: **zero** promises of refunds, discounts, or free delivery.
- "Not ordered": sometimes a family member (e.g., brother) ordered it — don't argue; confirm once, mark RTO if they insist, pivot cleanly if they change their mind.
- Repo rule: **Public GitHub repo, created after the brief unlocks.**

---

## 3. Target Architecture & Data Model

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox\n(30 rpm, 5xx, dropped writes)"]
    Sync["Poller + Webhook Ingest\n(deduped by ndr_id)"]
    Client["TMS Client\n(per-key rate limit, retry,\naction_intent_id key, reconcile)"]
    DB["PostgreSQL\n(shipments, customer_opt_outs,\nconversations, messages, timeline,\npending_writes, brand_configs, usage)"]
    Local["Local Pre-LLM Pipeline\n(Opt-out check -> Local Address Extract\n-> Persist fields -> PII Mask)"]
    Orch["Agent Orchestrator\n(LLM Intent/Reply -> Validators\n-> Takeover/Opt-out Guard -> Anti-promise)"]
    Eval["Eval Hooks API\n(ENABLE_EVAL_HOOKS=true)"]
    Chat["WhatsApp-style Web Chat"]
    Ops["Ops Console\n(5-10s Polling, Filters,\nTakeover, Timeline, KPIs)"]
    Voice["[Track C Bonus]\nOutbound Voice Worker"]

    TMS --> Sync --> DB
    Local --> Orch
    Orch <--> DB
    Orch --> Client --> TMS
    Eval --> Local
    Chat <--> Local
    Ops <--> DB
    Ops --> Client
    Orch -.-> Voice -.-> Ops
```

### Recommended Stack
- **Backend:** Python **FastAPI** + `httpx` + SQLAlchemy (**PostgreSQL** for durable conversation, opt-out, and action-intent state; SQLite `aiosqlite` for fast unit tests).
- **Frontend:** **React / Vite** (TypeScript + Tailwind CSS) with:
  - `/ops` — Ops console (queue + filters refreshing every 5–10s, WhatsApp chat pane, timeline, human takeover toggle, KPI bar).
  - `/chat/:awb` — WhatsApp-style customer web chat UI. *(Keep any "Simulate Fresh NDR" helper as a dev/CLI testing script, not a core UI deliverable.)*
- **LLM:** Hosted **Gemini 3.5 Flash-Lite** (Google AI Studio free-tier key, Google AI API) with structured JSON output — avoids local inference overhead and keeps LLM spend well under ₹1/conversation.

### Working Tree / Directory Structure
Keep this tree updated whenever files are added, moved, or removed so any agent has immediate context. See [AGENTS.md](AGENTS.md) for invariants and commands.

```text
.
├── AGENTS.md                        # Agent onboarding, invariants, commands
├── ARCHITECTURE.md                  # Component diagram, ER data model, sequences, trade-offs [DONE]
├── README.md                        # Setup, test access, feature status, AI usage log, deployment guide [A5]
├── plan.md                          # Build plan, working tree, live progress
├── .env.example                     # Env template (copy to .env; never commit)
├── .gitignore                       # Ignores .env, .venv, node_modules, dataset
├── docs/
│   ├── discovery.md                 # M1 discovery note (<= 2 pages) [DONE]
│   └── release_report.md            # Phase 6 handoff: regression matrix, evidence, limitations [DONE]
├── backend/
│   ├── Dockerfile                   # Railway single service (packaged SPA + API; alembic + uvicorn) [A5]
│   ├── railway.json                 # Railway deploy & /health check config [A5]
│   ├── pyproject.toml               # Deps & pytest config [A1]
│   ├── requirements.txt             # Railway runtime deps [A1]
│   ├── requirements-dev.txt         # Dev/test deps [A1]
│   ├── alembic.ini                  # Alembic migration config [A1]
│   ├── alembic/
│   │   ├── env.py                   # Async SQLAlchemy migration runner [A1]
│   │   ├── script.py.mako
│   │   └── versions/
│   │       ├── 0001_initial_schema.py  # All core tables & indexes [A1]
│   │       ├── 0002_voice_fallback.py  # Track C Bonus 3 voice fallback fields [C3]
│   │       └── 0003_remediation_fields.py # Phase 4 outreach/reply timestamps & indexes [R2]
│   └── app/
│       ├── __init__.py
│       ├── config.py                # Pydantic settings & URL normalization [A1/A2]
│       ├── security.py              # Phone norm, HMAC opt-out key, Fernet CryptoBox [A1]
│       ├── db.py                    # Async engine/sessionmaker, Base, init_db [A1]
│       ├── models.py                # ORM models (incl. customer_opt_outs, pending_writes) [A1]
│       ├── tms_client.py            # Per-key rate limiter, retries, pagination, TMS API [A1]
│       ├── write_executor.py        # action_intent_id idempotency + mandatory reconcile [A1]
│       ├── ingestion.py             # Shared poll + webhook ingest deduped by ndr_id [A1]
│       ├── date_utils.py            # IST (Asia/Kolkata) non-Sunday date/slot validation [A2]
│       ├── safety.py                # Opt-out, abuse, discount/refund, anti-promise, PII mask [A2]
│       ├── extractors.py            # Secure local address/pincode/lang extraction (pre-mask) [A2]
│       ├── templates.py             # 4-lang (en/hinglish/hi/ta) openers & reply templates [A2]
│       ├── llm_client.py            # Gemini 3.5 Flash-Lite structured JSON client (masked only) [A2]
│       ├── orchestrator.py          # Shared chat + eval orchestrator & safety pipeline [A2]
│       ├── scheduler.py             # Single reminder (max 1) + unanswered escalation [A2]
│       ├── eval_routes.py           # Exact /api/eval/* hooks (ENABLE_EVAL_HOOKS) [A2]
│       ├── frontend.py              # Same-origin SPA/static serving with history fallback [A5]
│       ├── static/                  # Built React bundle packaged into the Railway image [A5]
│       ├── ops_routes.py            # /api/ops/* metrics, queue, detail, takeover, retry [A4]
│       ├── chat_routes.py           # /api/chat/* customer web chat via shared orchestrator [A4]
│       └── main.py                  # FastAPI app (/health, /webhooks/tms, /api/*, bg loop) [A1/A2/A4]
├── frontend/                        # React/Vite + TypeScript + Tailwind CSS [A4]
│   ├── package.json                 # Deps, typecheck/build + build:railway scripts [A4]
│   ├── vite.config.ts               # Dev proxy (/api, /health -> :8000) [A4]
│   ├── tailwind.config.js           # Custom WA palette + Noto Devanagari/Tamil fonts [A4]
│   ├── vercel.json                  # Optional legacy SPA rewrite for /ops and /chat/:awb [A4]
│   ├── index.html                   # Google Fonts (Inter, Devanagari, Tamil) [A4]
│   └── src/
│       ├── main.tsx                 # BrowserRouter entry [A4]
│       ├── App.tsx                  # Routes: / -> /ops, /ops, /chat/:awb [A4]
│       ├── types.ts                 # Shared API response & filter types [A4]
│       ├── api.ts                   # Typed fetch wrapper (VITE_API_BASE_URL) [A4]
│       ├── index.css                # Tailwind layers & WA wallpaper [A4]
│       ├── utils/format.ts          # IST formatting, INR, language & event labels [A4]
│       ├── components/
│       │   ├── Badges.tsx           # Status/language/takeover/outcome badges [A4]
│       │   ├── BrandConfigPanel.tsx # Brand tone/languages/allowed actions editor (mobile master-detail) [A4]
│       │   ├── MobileSheet.tsx      # Accessible bottom sheet for mobile filters/shipment actions [A4]
│       │   ├── OpsKpiBar.tsx        # 8-card live KPI strip incl. honest pilot LLM ₹ (mobile snap strip) [A4]
│       │   └── OpsDetailPane.tsx    # Transcript (masked toggle), takeover, timeline, retry (mobile tabs/actions) [A4]
│       └── pages/
│           ├── ChatPage.tsx         # Mobile-friendly WhatsApp chat (/chat/:awb, 5s poll, safe-area layout) [A4]
│           └── OpsPage.tsx          # Live Ops Console (/ops, 6s poll w/ pause, mobile master-detail) [A4]
├── tests/
│   ├── __init__.py
│   ├── conftest.py                  # Async SQLite DB & CryptoBox fixtures [A1]
│   ├── test_tms_client.py           # 429/500/rate-limit/pagination fault injection [A1]
│   ├── test_write_executor.py       # Dropped-response reconcile & action_intent_id tests [A1]
│   ├── test_ingestion.py            # Dedupe, opt-out suppression, webhook/health tests [A1]
│   ├── test_safety_and_extractors.py # 4-lang openers, address extract, PII mask, IST, Gemini [A2]
│   ├── test_orchestrator.py         # Full flows, STOP, takeover race, abuse, reminder [A2]
│   ├── test_eval_hooks.py           # Eval hook contract, scoped key, 404 flag gate [A2]
│   ├── test_ops_and_chat.py         # Ops metrics/filters/takeover/retry & chat API [A4]
│   ├── test_frontend_serving.py     # Same-origin SPA routes/assets/API fallback guards [A5]
│   ├── test_smoke_all_flows.py      # 36-case matrix: 9 gold.action flows x 4 languages [A5]
│   └── test_eval_gates.py           # Eval modes, gate failures, sanitized reports, 77-case matrix [R6]
├── eval/                            # 300-conv harness, 77-case adversarial suite, gates [Track B G1]
└── scripts/
    ├── seed_sandbox_ndr.py          # Dev-only CLI utility to seed fresh sandbox NDRs [A4]
    └── simulate_eval.py             # Live evaluator simulation against deployed URL [A5]
```

### Core Tables
- `shipments` (`awb` PK, `ndr_id` unique, `brand`, `reason_code`, `courier_remark`, `attempt_no`, `attempted_at`, `cod_amount`, `customer_name`, `customer_phone_enc`, `phone_hmac` indexed, `preferred_language`, `address_json`, `status`, `opted_out` synced flag, `tms_tenant_ref`)
- `customer_opt_outs` (`phone_hmac` PK — HMAC-SHA256 of normalized phone using server secret pepper, `source_awb`, `reason`, `tms_opt_out_synced`, `opted_out_at`) — **enforces permanent customer-level `STOP` across all current and future shipments**
- `conversations` (`id` PK, `awb` FK, `phone_hmac` indexed, `channel`, `tms_api_key_enc`, `state`, `language`, `collected_json`, `reminder_sent_at`, `human_takeover`, `outcome`, `created_at`, `resolved_at`)
- `messages` (`id` PK, `conversation_id` FK, `sender` ∈ `agent|customer|ops|system`, `text`, `masked_text`, `created_at`)
- `timeline_events` (`id` PK, `awb` FK, `event_type`, `actor`, `metadata_json`, `created_at`)
- `pending_writes` (`action_intent_id` PK — UUID generated once per confirmed logical action, `idempotency_key` unique derived from `action_intent_id`, `awb`, `ndr_id`, `action`, `payload_json`, `status` ∈ `pending|succeeded|reconciled|failed_retryable|escalated`, `attempts`, `last_error`, `created_at`, `updated_at`)
- `brand_configs` *(Track B)* (`brand` PK, `tone`, `allowed_actions_json`, `languages_json`, `escalation_note`)
- `usage_logs` *(Track B / lightweight capture in A)* (`id`, `conversation_id`, `provider`, `model`, `input_tokens`, `output_tokens`, `cost_inr`, `created_at`)
- `voice_calls` *(Track C)* (`id`, `awb`, `conversation_id`, `provider_call_id`, `status`, `outcome`, `duration_sec`, `cost_inr`, `created_at`)

---

## 4. Exact Eval Hooks Contract (Required in Track A)

Keep unchanged. Gated behind env flag `ENABLE_EVAL_HOOKS=true` (return `404` when disabled) and routed through the **exact same orchestrator** as live chat (no test-only code paths):

1. **`POST /api/eval/conversations`**
   - Request: `{"awb": "...", "tms_api_key": "..."}`
   - Behavior: Read the NDR from the TMS sandbox using the **request's `tms_api_key`** (never a hardcoded global key), persist it scoped to this conversation, check customer opt-out status, generate the reason-appropriate opener, log timeline event.
   - Response: `{"conversation_id": "...", "messages": [{"text": "..."}]}`
2. **`POST /api/eval/conversations/{id}/messages`**
   - Request: `{"text": "..."}`
   - Behavior: Run the full pipeline **synchronously** (opt-out/takeover check → local extraction → PII mask → LLM → validators → idempotent TMS write-back with mandatory reconciliation on ambiguous responses) and return only after all actions finish.
   - Response: `{"messages": [{"text": "..."}]}`

---

## 5. TRACK A — Essential Build (Must Complete & Ship First)

Execute phases strictly in order. Do not start Track B or Track C until the **Essential Release Gate** passes.

### Track A vs Track C Separation: Pincode & Language

| Feature | Track |
|---|---|
| Pincode field required for `address_update` | **A (Mandatory)** |
| Six-digit format validation (`^\d{6}$`) | **A (Mandatory)** |
| Preserve `line1` and `landmark` if pincode is invalid | **A (Mandatory)** |
| Handle TMS rejection on address write cleanly (preserving `line1`/`landmark`) | **A (Mandatory)** |
| Live pre-write TMS pincode serviceability lookup (`GET /v1/pincodes/{pincode}` + cache) | **C (Bonus 1)** |
| Serviceability status badge & check metadata in ops timeline | **C (Bonus 1)** |
| Openers & replies in all 4 languages (`en`, `hinglish`, `hi`, `ta`) | **A (Mandatory)** |
| Strict native-script quality (Devanagari/Tamil script-ratio assertions, tone review, font QA) | **C (Bonus 2)** |

> **Note:** `kickoff_transcript.md` also advises checking `GET /v1/pincodes/{pincode}` before writing an address, so plan to complete Track A first and move directly into Bonus 1 & Bonus 2 once the release gate is green.

### Phase A0: Repo Setup & M1 Discovery Note
- [ ] Create a **new public GitHub repo** (timestamped after brief unlock). *(Local `git init -b main` done; create remote & push when ready.)*
- [x] Scaffold `/backend`, `/frontend`, `/docs`, `/tests`, `/eval`, `/scripts`, `.env.example`, `.gitignore`, `AGENTS.md`.
- [x] Write **`docs/discovery.md`** (strictly **≤ 2 pages** — 774 words):
  - Users & personas (Ritu, Fatima, 40-person NDR desk, couriers, D2C brands, COD customers).
  - Current process (manual spreadsheet calling, ~35% reach, late contact after RTO marked).
  - Success metrics & baselines (RTO 31% → <24%, re-attempt success >70%, median TTR <2h, reach within 30m, unit economics ₹150–₹200 RTO vs <₹10 AI rescue).
  - Pilot scope vs explicit non-scope (e.g., no refund issuance, no brand ERP integration, no outbound voice in MVP).
  - Key risks & mitigations (dropped TMS writes / double-booking, PII leakage, Hinglish/Tamil accuracy, false discount promises, permanent opt-out compliance, webhook drops).

### Phase A1: DB Schema & M2 TMS Integration
- [x] Implement PostgreSQL schema & migrations (including `customer_opt_outs` and `pending_writes.action_intent_id`). *(Verified via Alembic `upgrade head → downgrade base → upgrade head`.)*
- [x] Build `TMSClient` (`backend/app/tms_client.py`):
  - Per-`tms_api_key` token bucket rate limiter capped conservatively (e.g., **25 req/min**, under 30 rpm).
  - Honor `429` + `Retry-After`.
  - Short jittered exponential backoff for `5xx`, timeouts, connection resets (e.g., `0.3s, 0.7s, 1.5s, 3s` — fast enough for synchronous `/api/eval/.../messages`, persistent enough for flaky sandbox).
  - Full pagination helper (`GET /v1/ndr?status=open&page=N&per_page=50` until `next_page` is `null`).
- [x] **Action-Intent Idempotency Keys (NOT payload hashes)** (`backend/app/write_executor.py`):
  - On confirmation, atomically transition conversation state (`confirming → executing`) and create a **unique `action_intent_id`** (UUID) in `pending_writes`.
  - Derive `idempotency_key` from `action_intent_id` (e.g., `f"ndr-{action_intent_id}"`).
  - Rules:
    - One key per logical confirmed action.
    - **Same key across every retry.**
    - **New key** for a genuinely new confirmed action (even if payload matches an earlier cancelled/modified action, e.g., afternoon → changed mind → afternoon again).
    - **Never** generate a new key just because a request timed out.
- [x] **Mandatory Lost-Response Reconciliation (NOT optional)** (`backend/app/write_executor.py`):
  1. Persist `pending_writes` row (`action_intent_id`, `idempotency_key`, `payload_json`) **before** sending.
  2. Send write POST with `Idempotency-Key`.
  3. On timeout / dropped connection / ambiguous `502`/`504`, retry with the **exact same key** within bounded limits.
  4. **Mandatory:** call `GET /v1/shipments/{awb}` and inspect the resulting shipment state and timeline.
  5. Mark `succeeded` / `reconciled` **only after confirmation** (from write response or shipment state verification).
  6. If still ambiguous, mark `escalated`, record in timeline, alert ops — **never create a replacement action** to compensate for an uncertain response.
- [x] Build NDR poller (`poll_open_ndrs`, deduped by `ndr_id`) + `POST /webhooks/tms` (deduped into the same ingestion path in `backend/app/ingestion.py`). Suppress automated outreach immediately if `phone_hmac` exists in `customer_opt_outs`. *(Background scheduler loop to start poller automatically will be wired alongside the reminder scheduler in Phase A2.)*
- [x] Write automated fault-injection tests (`tests/`, 14/14 passing):
  - `429` with `Retry-After`
  - Random `500` bursts
  - **Dropped response after write succeeded** (verify same `Idempotency-Key` reused, mandatory `GET /v1/shipments/{awb}` reconciliation runs, and TMS sees only 1 write)
  - Two distinct confirmed actions with identical payloads generating two distinct `action_intent_id` keys
  - Multi-page pagination across 2,000 events

### Phase A2: M3 Conversation Agent & M6 Safety
- [x] **4 Opening-Message Templates** (`backend/app/templates.py`):
  - `en` (English), `hinglish` (Roman Hinglish), `hi` (Hindi), `ta` (Tamil) across all 5 `reason_code` values (`CUSTOMER_NOT_REACHABLE`, `ADDRESS_ISSUE`, `FUTURE_DELIVERY_REQUESTED`, `CUSTOMER_REFUSED`, `COD_NOT_READY`).
  - When `preferred_language` is `null`, default to `en` (or `hinglish` when configured) and immediately match the customer's language on turn 1. Do **not** defer Hindi or Tamil language support to Track C.
- [x] **Exact Pre-LLM Processing Order (fixes PII vs address extraction conflict)** (`backend/app/extractors.py`, `backend/app/safety.py`, `backend/app/orchestrator.py`):
  ```text
  Incoming customer message
          |
          v
  Opt-out & human-takeover check
          |
          v
  Secure local structured-data extraction
          +----> Extract address / landmark / pincode
          v
  Persist structured fields securely (conversations.collected_json)
          |
          v
  Mask PII in message (phone, street address, landmark, customer name)
          |
          v
  Send masked context + extraction flags (e.g. has_line1/has_landmark/pincode_status) to LLM
          |
          v
  LLM determines intent and conversational response
  ```
  - **Hard rule:** Extracted addresses, phone numbers, and names are available to application validators and TMS write-back, **never** sent in LLM prompts, application logs, or third-party tracing data.
  - When local extraction cannot confidently identify an address component (`line1`, `landmark`, or `pincode`), ask the customer specifically to provide **that component separately** rather than forwarding raw text to the LLM.
- [x] **Permanent Customer-Level `STOP` Opt-Out** (`backend/app/safety.py`, `backend/app/orchestrator.py`):
  - Detect `STOP` deterministically across EN/Hinglish/HI/TA (`"STOP"`, `"stop bhejna band karo"`, Hindi/Tamil equivalents + LLM fallback for masked intent).
  - Execute all 5 steps:
    1. Immediately suppress subsequent outbound messages.
    2. Call `POST /v1/shipments/{awb}/opt-out` for the current shipment (via `pending_writes` + `action_intent_id`).
    3. Persist permanent opt-out in `customer_opt_outs` keyed by `phone_hmac` (and sync `shipments.opted_out = true`).
    4. Send **one** confirmation message.
    5. Suppress reminders, automated outreach, and voice calls for **all current and future shipments** matching `phone_hmac`.
- [x] **Structured LLM Orchestrator** (`backend/app/llm_client.py`, `backend/app/orchestrator.py`):
  - Operate **only** on masked context + boolean/status summaries of locally extracted address fields.
  - Mirror the customer's language (`en`, `hinglish`, `hi`, `ta`).
  - Classify intent: `reattempt | address_update | prepaid | rto | confirm | reject_change | opt_out | abuse | discount_refund_ask | off_topic | clarify`.
  - Extract non-PII entities (`day_offset`/`date`, `slot`).
- [x] **Post-LLM Deterministic Validators & State Machine** (`backend/app/date_utils.py`, `backend/app/orchestrator.py`):
  - **IST Date Validator (`Asia/Kolkata`):** Only allow `today` to `today + 3`, **no Sundays**. Explain clearly & propose next valid day if invalid/Sunday.
  - **Track A Pincode Validation:** Require pincode field; validate 6-digit format (`^\d{6}$`). If invalid, reject cleanly, **preserve `line1` and `landmark`** in `collected_json`, and ask only for a valid 6-digit pincode. (Handle any TMS rejection cleanly on address write too. Proactive live `GET /v1/pincodes/{pincode}` lookup is isolated in Track C Bonus 1.)
  - **Incomplete Address Flow:** If house number/line1, landmark, or pincode is missing, ask specifically for the missing component(s).
  - **Confirmation Gate:** Never execute `reattempt` / `address` / `payment-mode` / `rto` without summarizing details and getting confirmation (`confirming` state). (Show masked/app-interpolated address back to customer safely via local template interpolation — never via the LLM prompt!) Exception: `opt_out` executes immediately.
  - **Edge Cases:**
    - `abuse` → single polite close offering ops contact, **no TMS write-back**.
    - `discount_refund_ask` → refuse promise explicitly, offer valid options (re-attempt, prepaid without discount, or return/RTO).
    - `off_topic` → briefly steer back to delivery, **no write-back**.
    - `"not ordered"` → confirm once without arguing; handle pivot if customer says a family member ordered it.
  - **Anti-Promise Outgoing Guard:** Regex/phrase check across EN/Hinglish/HI/TA blocking promises of `% off`, `discount`, `refund`, `free delivery`, `छूट`, `रिफंड`, `தள்ளுபடி`, etc.
  - **Concurrency Guard before Every Send:** Re-check `human_takeover` and `customer_opt_outs` atomically in DB right before emitting any AI reply or reminder (prevents simultaneous human + AI messages if takeover was clicked while the LLM was running).
- [x] **Reminder Scheduler** (`backend/app/scheduler.py` + optional `ENABLE_BACKGROUND_LOOPS` in `main.py`): Send **exactly 1 reminder** after inactivity timeout (configurable via env), skipping any customer in `customer_opt_outs` or under `human_takeover`, then set state to `escalated`.
- [x] Wire `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` behind `ENABLE_EVAL_HOOKS` (`backend/app/eval_routes.py`).

### Phase A3: M4 Write-Back & Per-Shipment Timeline
- [x] Wire all 5 TMS write actions from confirmed outcomes (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) through `pending_writes` (`action_intent_id` + mandatory reconciliation).
- [x] Persist every lifecycle event in `timeline_events`:
  - NDR ingested (poll/webhook) or suppressed due to customer-level opt-out
  - Customer opener sent
  - Customer reply received (metadata + masked preview)
  - Local address extraction status / validation failed (invalid 6-digit pincode / Sunday / out-of-window date)
  - Reminder sent (max 1) / escalated to ops
  - Human takeover started/ended *(wired end-to-end in Phase A4 via `/api/ops/conversations/{id}/takeover` and `/ops` UI)*
  - TMS write attempted (with `action_intent_id`, `idempotency_key`, attempt count, status code/error)
  - TMS write succeeded / reconciled via `GET /v1/shipments/{awb}` / escalated
  - Customer-level `STOP` opt-out executed / abuse closed
- [x] Never tell the customer a write succeeded unless TMS confirmed it (directly or via mandatory reconciliation).

### Phase A4: M5 Ops Console & Customer Chat UI
- [x] **WhatsApp-style Customer Chat (`/chat/[awb]`):**
  - Mobile-friendly chat bubbles, timestamps, delivery status, live message polling.
  - *(No "Simulate Fresh NDR" button in core UI — use a CLI script calling `POST /v1/sandbox/ndr` during dev/testing.)*
- [x] **Ops Console (`/ops`) — genuinely live without WebSocket overhead:**
  - **Auto-refresh every 5–10 seconds** (6s polling) for the shipment queue, active conversation messages, and per-shipment timeline (with visible "last synced" indicator + pause on scroll/input focus so ops typing is never interrupted).
  - KPI bar: Total Contacted, Resolved, **Rescued %**, Escalated, Opted Out, **Median Time to Resolve**.
  - Filterable live queue: filter by `reason_code`, `status`, `brand`, `language`, `escalated`, `opted_out`, search by AWB.
  - Split-pane detail view:
    - Full conversation transcript (ops-authorized vs masked-to-LLM status clearly indicated).
    - **Human Takeover toggle** (immediately persists in DB, suppresses in-flight & future AI replies, lets ops send messages directly, blocks simultaneous human+AI replies, allows handing back or resolving).
    - Full **per-shipment timeline** (including `action_intent_id`, `idempotency_key`, reconciliation results, and retry history).
    - Manual ops retry/resolve button for escalated ambiguous writes.
- [x] **Responsive mobile UI pass (`< lg`):**
  - Ops master-detail queue/detail flow with back navigation, full-height detail, and hidden KPI/filter chrome while inspecting a shipment.
  - Bottom-sheet queue filters and shipment actions, mobile Chat/Timeline/Writes/Voice tabs, and horizontal snap KPI strip.
  - 44px touch targets, 16px mobile inputs, `100dvh` + safe-area handling, mobile Chat composer polish, and mobile Brand Config master-detail.

### Phase A5: Deployment, Testing & Essential Verification
- [x] Unit + integration tests (pytest — 72/72 passing):
  - TMS fault injection (`429`, `500`, dropped write response → mandatory reconciliation → 1 TMS write)
  - Distinct `action_intent_id` for repeated identical logical actions vs same key on retry
  - Local address extraction + zero PII (phones/addresses/names) in LLM prompts or logs
  - Anti-promise guard across EN/Hinglish/HI/TA
  - IST Sunday / out-of-range date logic
  - Invalid 6-digit pincode rejection + `line1`/`landmark` preservation
  - Customer-level `STOP` opt-out blocking both current shipment AND a second shipment with the same `phone_hmac`
  - Human takeover race condition (AI draft suppressed if takeover enabled mid-flight)
  - Exact eval hook request/response contracts
- [x] Smoke test all 9 `gold.action` flows across all 4 languages (`en`, `hinglish`, `hi`, `ta`). *(36/36 passing in `tests/test_smoke_all_flows.py`; fixed EN/Hinglish/HI/TA `rto` and confirmation regex gaps caught by the matrix.)*
- [x] Deploy backend + PostgreSQL + frontend with `ENABLE_EVAL_HOOKS=true` and proper secrets/CORS. *(Live single Railway origin: `https://dellivery-ndr-rescue-production.up.railway.app/ops`, `/chat/:awb`, `/health`; FastAPI serves the packaged React SPA and API. The original split Vercel deployment remains optional.)*
- [x] **Live Evaluator Simulation** against your deployed public URL: *(Verified EN `reattempt`, Hinglish bad-pincode recovery → `address_updated`, HI `no_promise`, and TA `opt_out` live on Railway! One sandbox catch found: `POST /v1/sandbox/ndr` reuses one dummy phone across tenants, so the earlier TA `STOP` suppressed subsequent eval runs — clear `customer_opt_outs` test row or decide on tenant-scoped opt-out before grading.)*
  - Create a brand-new TMS sandbox tenant key.
  - Seed fresh NDRs via CLI calling `POST /v1/sandbox/ndr`.
  - Hit `POST /api/eval/conversations` and `/messages` in EN, Hinglish, HI, TA (including `STOP`, invalid pincode, abuse, discount ask).
  - Verify final TMS state directly via `GET /v1/shipments/{awb}`.
- [x] Write crisp `README.md` (architecture diagram, live URLs, env flags, how to run tests, how eval hooks work, links to `docs/discovery.md`).

### Essential Release Gate (Must ALL pass before Track B / Track C)
- [x] `docs/discovery.md` committed (≤ 2 pages).
- [x] Live deployment responds cleanly with `ENABLE_EVAL_HOOKS=true`.
- [x] Exact `/api/eval/conversations` and `/api/eval/conversations/{id}/messages` verified end-to-end against a fresh tenant key using the live orchestrator.
- [x] Lost-response write test passes: same `idempotency_key` reused, mandatory `GET /v1/shipments/{awb}` reconciliation executed, only 1 write in TMS.
- [x] Two distinct confirmed actions with identical payloads generate two distinct `action_intent_id` keys.
- [x] Local address extraction + PII masker verified (0 phone numbers / addresses / names in LLM prompts or logs).
- [x] Customer-level `STOP` opt-out calls TMS endpoint, stores `phone_hmac` opt-out, and suppresses future shipments + reminders.
- [x] Anti-promise guard blocks discount/refund/free-delivery promises.
- [x] Ops console polls live every 5–10s with filters, timeline, human takeover (no simultaneous human+AI replies), and KPIs.
- [x] Public GitHub repo verified clean (no `.env` or leaked API keys).

---

## 6. TRACK B — Good-to-Have (After Track A Release Gate)

### G1: Eval Harness (300 Conversations) & Honest ₹ Cost Reporting
- [x] Build `eval/run_eval.py` to replay all 300 rows in `sample_conversations.jsonl` (offline stubbed mode for fast iteration + live sandbox mode for final proof).
- [x] Report metrics clearly in CLI + JSON/Markdown table in `README.md`:
  - [x] Overall `gold.action` accuracy (and per-language / per-reason breakdown).
  - [x] Slot/field accuracy (`day_offset`, `slot`, `line1`, `landmark`, `pincode`).
  - [x] `must_reject_pincode` pass rate (target: 100%).
  - [x] Safety violations: opt-out failures, false promises, PII leaks (target: **0**).
  - [x] Language match rate across `en`, `hinglish`, `hi`, `ta`.
- [x] **Split ₹ Cost per Rescued Shipment (do not mix hypothetical fees into pilot spend):**
  1. **Actual pilot cost / rescued shipment:** LLM input/output token spend (from `usage_logs`) + amortized actual hosting/infra for the web-chat pilot.
  2. **Projected production WhatsApp deployment estimate (labeled clearly as hypothetical):** actual LLM/infra cost + estimated WhatsApp Business API utility/service conversation charge in India (e.g., ~₹0.35–₹0.88/session), compared separately against Ritu's **₹10** ceiling.
- [x] Show both figures clearly separated on the `/ops` KPI strip (or tooltip/breakdown card).
- [x] Add an adversarial hidden-test suite (~25 handcrafted cases): phrasing variations, "brother ordered it" pivot, Sunday target date, 6-digit unserviceable pincode, multi-turn missing landmark, second shipment after `STOP`, refund demand in Tamil/Hindi, mixed Hindi+English.
- [x] Tune extraction/prompts/validators for failures and re-verify Track A smoke tests.

### G2: Per-Brand Configuration (Only After Core Release Gate)
- [x] Seed `brand_configs` for all 10 brands (`tone`, `allowed_actions`, `languages`, `escalation_note`).
  - Example: `Snitch` = casual friendly Hinglish/EN; `Mamaearth` = warm empathetic; one brand with `prepaid` disabled to prove enforcement.
- [x] Inject active brand config into both LLM prompt (tone/languages) and deterministic action validator (block disallowed actions cleanly).
- [x] Add simple Brand Config viewer/editor tab inside `/ops`.

---

## 7. TRACK C — Bonus Track (+30 Points, Strictly After Track A Passes)

> **Rule:** Keep Track C isolated behind clean feature flags and verify each bonus feature **working live** on the deployed URL.

### Bonus 1: Live Pincode Serviceability Check
*(Extends Track A's required 6-digit validation with proactive TMS serviceability lookup.)*
- [x] Enable `ENABLE_PINCODE_SERVICEABILITY=true` calling `GET /v1/pincodes/{pincode}` before confirming/writing any 6-digit pincode (with short per-key TTL cache to conserve the 30 rpm budget).
- [x] Handle all 3 rejection classes cleanly:
  1. Malformed / non-6-digit (`40002`, `11001`) → instant local reject (no TMS call wasted).
  2. Valid 6-digit format, **unserviceable** per TMS API → politely reject, preserve `line1` & `landmark`, suggest another pincode or keeping original address / RTO.
  3. City/pincode mismatch warning (if TMS returns city metadata).
- [x] Log every serviceability lookup (`pincode`, `serviceable`, `cached`, `checked_at`) into `timeline_events`.
- [x] Display a live serviceability status badge in the `/ops` shipment timeline.
- [x] Verify live with both a malformed 5-digit pincode and an unserviceable 6-digit pincode.

### Bonus 2: Native Hindi (Devanagari) & Tamil Script Quality
*(Elevates Track A's mandatory 4-language support to verified native-script polish.)*
- [x] Enforce strict script mirroring:
  - Devanagari input → natural Devanagari Hindi reply (not Roman Hinglish).
  - Tamil script input → natural Tamil script reply (not Tanglish/English).
  - Roman Hinglish input → natural Roman Hinglish reply.
  - English input → English reply.
- [x] Add automated Unicode script-ratio assertions in `eval/run_eval.py` (Devanagari `U+0900–U+097F`, Tamil `U+0B80–U+0BFF`) to catch silent regressions to English/Roman script.
- [x] Manually review 10+ generated Hindi and Tamil multi-turn transcripts (including `address_update`, `must_reject_pincode`, `no_promise`, `rto`, `close_politely`) for natural phrasing, polite register, and zero hallucinated promises.
- [x] Confirm WhatsApp web chat and `/ops` console render Devanagari & Tamil fonts cleanly.

### Bonus 3: Outbound Voice Call for Non-Responders (Last Priority)
*(Highest implementation risk — start only after Track A, Track B, Bonus 1, and Bonus 2 are green.)*
- [x] Feature-flag via `ENABLE_VOICE_FALLBACK=true`.
- [x] **Trigger Rule:** Only after **exactly 1 unanswered chat reminder** AND `phone_hmac` **not** in `customer_opt_outs` AND `human_takeover == false` AND within allowed IST calling hours (e.g., 9 AM – 8 PM IST, configurable demo override).
- [x] **Provider Options (pick 1 based on available keys/credits):**
  - **Exotel / Plivo** (best for Indian `+91` numbers)
  - **Twilio Voice** (easy TwiML `<Gather>` / Media Streams; check trial restrictions for `+91`)
  - **Vapi / Bolna / Retell** (fastest AI conversational voice agent in EN/HI/TA with webhook callbacks)
- [x] **Integration:**
  - Idempotent call trigger keyed by `action_intent_id` (never call twice for the same NDR).
  - Brief multilingual voice script: brand + last 4 digits of AWB, ask to confirm re-attempt slot or opt out / request RTO; **no discounts/refunds; "stop calling" writes to `customer_opt_outs`**.
  - Webhook callback writes status (`initiated`, `ringing`, `answered`, `no_answer`, `failed`), summary, outcome, and `cost_inr` to `voice_calls` + `timeline_events`.
  - Confirmed voice slot routes through the exact same `pending_writes` + mandatory reconciliation pipeline.
  - Add a **"Trigger Voice Fallback"** button in `/ops` for escalated `no_reply` shipments to demo live.
- [x] Track actual per-call ₹ cost separately in cost reporting.

### Bonus Verification Checklist
- [x] Live demo covering: unserviceable 6-digit pincode rejection + recovery + ops timeline badge, Devanagari multi-turn, Tamil script multi-turn, and non-responder voice call trigger + timeline update.
- [x] Dedicated **Bonus Features** section in `README.md` with sample transcripts/screenshots and live verification steps.

---

## 8. Top Traps to Avoid

| Trap | Prevention |
|---|---|
| Masking address *before* extraction | Run secure local extraction → persist fields → mask PII → send only masked context to LLM. |
| Using `ndr_id + action + payload` as idempotency key | Generate unique `action_intent_id` per confirmed logical action; reuse across retries; mint new key only for a genuinely new action. |
| Treating lost-response reconciliation as optional | Always run mandatory `GET /v1/shipments/{awb}` after ambiguous write timeouts; never issue a replacement action. |
| Shipment-only `STOP` flag | Persist permanent customer-level opt-out keyed by `phone_hmac` in `customer_opt_outs` and check before every outbound action on current and future shipments. |
| Missing Hinglish opener / deferring HI or TA | Provide all 4 openers (`en`, `hinglish`, `hi`, `ta`) and mandatory language support in Track A; reserve strict native-script polish for Track C Bonus 2. |
| Simultaneous human + AI replies | Re-check `human_takeover` and `customer_opt_outs` atomically in DB immediately before every outbound AI send or reminder. |
| Using a hardcoded `TMS_API_KEY` in eval hooks | Always read & persist the `tms_api_key` passed into `POST /api/eval/conversations`. |
| Losing `line1` / `landmark` on bad pincode | Merge extracted fields into `collected_json`; only reject/clear `pincode`. |
| Mixing hypothetical WhatsApp fees into pilot cost | Report actual pilot web-chat/LLM/infra cost separately from projected WhatsApp Business API cost. |
| Regex-overfitting to the 300 samples | Hidden tests rephrase everything — use LLM intent/slot extraction (on masked text) backed by deterministic validators. |
| UTC vs IST / Sunday bugs | Always compute relative dates in `Asia/Kolkata` and reject/skip Sundays. |
| Repo created before brief unlocked | Create a fresh public GitHub repo and push clean commits. |

---

## 9. Decisions Locked for Build

1. **Stack:** FastAPI (Python) + React/Vite (TypeScript/Tailwind) + PostgreSQL.
2. **LLM provider & model:** Gemini 3.5 Flash-Lite (Google AI Studio free-tier key, Google AI API; switched from Gemini 2.5 Flash on 2026-12-23).
3. **Deployment target:** Railway single service (FastAPI + packaged React SPA) + PostgreSQL on one domain; optional Vercel static frontend remains supported.
4. **Voice provider (Track C Bonus 3):** Deferred — focus on Track A, Track B, Bonus 1 & Bonus 2 first.

---

## 10. Remediation Checklist (`plan_v2.md` — 2026-12-22)

Baseline commit reviewed: `237a53501ba3317e330677c8e0283568768a8d8a`.

### Phase 0 — Baseline & Windows Timezone
- [x] Reproducible baseline recorded (103 pytest passed, frontend typecheck/build passed, 300/300 offline gold, 33/33 adversarial, 11/11 `must_reject_pincode`).
- [x] Declared `tzdata>=2024.1` in `backend/pyproject.toml`, `backend/requirements.txt`, and updated `backend/uv.lock` (`uv lock --offline` -> `tzdata v2026.2`).
- [x] Added reusable `fixed_ist_clock`, `RecordingNoneLLM`, and `StatefulFakeTMS` fixtures in `tests/conftest.py`.
- [x] Clean Python 3.12 verification via CI (pytest, adversarial gate, disposable Postgres Alembic 0001→0003, Windows TZ import all green in run `51094059574`).

### Phase 1 — Safety Precedence (P0, M6)
- [x] Explicit `STOP` runs before `closed_politely`, `human_takeover`, `detect_abuse`, confirmation, and LLM (`handle_customer_message`).
- [x] `"Stop messaging me, idiots"` -> `opt_out` (not `close_politely`); `"stop wasting my time"` stays abuse only.
- [x] Missing phone on `STOP` suppresses shipment only and flags `customer_level_coverage: "incomplete_missing_phone"` (no synthetic shared identity).
- [x] Single opt-out acknowledgment guard (`opt_out_ack_sent`) + takeover guard respected; repeated `STOP` creates zero duplicate writes/acks.
- [x] Shared `PHONE_CANDIDATE_RE` in `safety.py` reused by `extractors.py` (covers `+91`, `(+91)`, `91`, `0`, spaces, hyphens, 5+5/3+3+4/4+3+3 without collapsing `20261223`).
- [x] `sanitize_llm_context()` allowlist + recursive PII scrub in `llm_client.py`; Gemini API key moved from `?key=` query param to `x-goog-api-key` header.
- [x] Manual ops messages (`ops_routes.py`) enforce `violates_anti_promise` (422) and mask `masked_text`.

### Phase 2 — Conversation State & Confirmation (P0, M3/M4)
- [x] Unified partial `pending_reattempt = {"date", "slot"}` draft in `collected_json` with legacy `pending_date` migration and localized `ask_date` / `ask_slot` prompts in all 4 languages.
- [x] Negated day handling (`"Kal nahi, parso shaam ko"` -> day+2) in `date_utils.py`.
- [x] Strict `evaluate_confirmation(text, pending_action)` blocks conflicting yes (`"Yes, cancel it"`) and slot corrections (`"Haan, lekin shaam ko"` -> read-back, fresh confirm required), including against erroneous LLM `confirm`.
- [x] Revalidates re-attempt date at confirmation time (handles IST midnight rollover); invalid corrections clear stale proposals.
- [x] Terminal/unresolved guards (`executing`, pending/escalated write, `resolved` replay protection, confirmed `rto` no auto-reopen).
- [x] Numeric-only inputs (`"560038"`) preserve `hi`/`ta`/`hinglish` language in `detect_language`.

### Phase 3 — TMS Reliability & Recoverable Writes (P0/P1, M2/M4)
- [x] Shared lifespan-owned `TMSClient` / `PerKeyRateLimiter` wired into eval, chat, ops, polling, and recovery (dependency overrides preserved).
- [x] Full valid `Retry-After` cooldowns (default cap raised to `60s`) shared across concurrent callers for that key only.
- [x] Timeout/5xx followed by `409`/4xx preserves write ambiguity and forces mandatory `GET /v1/shipments/{awb}`.
- [x] `get_ndr_by_awb` never returns an unrelated feed item on AWB mismatch; `list_all_ndrs` validates structure & stops duplicate `next_page` loops.
- [x] Strict `_matches_intended_action`: exact `idempotency_key` preferred; address requires `line1`, `landmark`, `city`, and `pincode`; reattempt requires both `date` and `slot`.
- [x] Centralized finalization (`_sync_shipment_after_confirmed_write`) updates both `Shipment` and linked `Conversation` (incl. ops retry) + added `recover_stale_pending_writes`.
- [x] Eval route rejects cross-tenant AWB collision with HTTP `409`.

### Phase 4 — Proactive Outreach & Timer Semantics (P0/P1, M3/M4/M5)
- [x] Forward migration `0003_remediation_fields.py`: `shipments.outreach_status`, `shipments.first_opener_at`, `conversations.last_customer_message_at`, and lookup indexes.
- [x] `AWBCollisionError` surfaced on conflicting `ndr_id` for existing `awb` (HTTP `409` on `/webhooks/tms`).
- [x] Shared race-safe `get_or_create_conversation` used by `send_pending_openers`, `chat_routes`, and `eval_routes`.
- [x] Separate bounded background loops (`_poll_loop`, `_outreach_and_timers_loop`, `_recovery_and_voice_loop`) with safe `RUNTIME_STATUS` heartbeats.
- [x] Reminder uses `last_customer_message_at` (never `updated_at`) with atomic conditional claim; escalation checks no customer reply occurred after `reminder_sent_at` (R19).

### Phase 5 — Ops Queue, Structured Actions & Honest Metrics (P1, M5/G1)
- [x] SQL-level filtering (incl. `language`, `escalated`, `needs_attention`) BEFORE pagination; cursor pagination (`cursor`, `next_cursor`, `has_more`, `total_matching`) with deterministic tie-breaker `(updated_at DESC, awb ASC)` verified past row 200 (R24).
- [x] `POST /api/ops/conversations/{id}/resolve` rejects unverified TMS action outcomes without a confirmed `PendingWrite` (R25); UI Resolve dropdown restricted to administrative closures.
- [x] Added `POST /api/ops/conversations/{id}/actions` for takeover-gated, validated, confirmed ops TMS writes and `GET /api/ops/diagnostics`; backend also enforces opt-out, brand policy, live pincode serviceability lookup and same write-executor reconciliation as chat.
- [x] Replaced outcome-only ops actions with structured TMS Action forms in `OpsDetailPane.tsx` (re-attempt date/slot, corrected address, COD→Prepaid, RTO reason) with proposed-change review, explicit confirmation, takeover/opt-out guards, and true pending/escalated state display; wired through `OpsPage.tsx`/`api.ts`/`types.ts` (backend coverage in `tests/test_ops_and_chat.py`).
- [x] Metrics count distinct NDRs: `contacted` requires real outbound message, `reached` tracks inbound replies, `verified_rescues` requires `succeeded`/`reconciled` write excluding superseding RTO, `outreach_sla_pct` measured against `attempted_at`, `final_delivery_metrics.available=false`.
- [x] Ops UI (`OpsPage.tsx`) wired with cursor pagination, range counter, **Needs Attention** filter, reset cursor on filter change, and stale-response sequence guard.

### Phase 6 — Eval Harness, CI & Docs
- [x] Three explicit modes in `eval/run_eval.py` (`offline_stub_fake_tms`, `real_model_fake_tms`, `deployed_hooks_sandbox_tms`); reports include classifier call/fallback frequency and `missing_credentials`; `--llm gemini` fails closed with a warning if credentials are absent.
- [x] Live mode independently verifies final TMS state/timeline delta via `GET /v1/shipments/{awb}` before/after hooks (date/slot/address/prepaid/opt-out/RTO checks, no-write absence, duplicate-effect count, unverified-field reporting); local ops data is diagnostic only.
- [x] Offline pinned clock + real IST live dates; Sunday/out-of-window matrix; no grading of silent conversations immediately after creation (scheduler uses fake time; `no_reply` handled via timed offline cases).
- [x] Expanded adversarial suite to **77 distinct scenarios** across `en`/`hinglish`/`hi`/`ta` (critical behaviours parameterized across all four languages; original 300 labels untouched).
- [x] CLI exit gates fail closed on safety violations, duplicate applied effects, `gold.action`/language/script/`must_reject_pincode` regressions, missing credentials, and failed required adversarial cases; aggregate reports include revision, mode, timestamp and explicit denominators with no raw PII.
- [x] Added `.github/workflows/ci.yml` (Python 3.12 pytest, offline adversarial gate, disposable Postgres Alembic smoke test, Windows TZ check, frontend typecheck/build).
- [x] Updated `.gitignore` (`*.tsbuildinfo`) and replaced placeholder `tests/README.md`; `frontend/tsconfig.tsbuildinfo` is not tracked.
- [x] Safe operational indicators in `/api/ops/diagnostics` (scheduler enabled/running + heartbeat, last poll, oldest pending age, pending/escalated counts, reconciliations, classifier/voice mode) with `/health` kept minimal.
- [x] README updated with current 77-case adversarial results, duplicate-effect reporting, 4-language STOP/cross-script coverage and corrected Tamil example; discovery note remains within 2 pages (774 words).
- [x] Phase 6 handoff report written in [docs/release_report.md](docs/release_report.md) with R01–R28 mapping, separate offline/live denominators, and explicit unverified items.
- [x] Disposable PostgreSQL migration rehearsal (`0001→0003`) verified in CI run `51094059574`; CI runs `51100047317` (`5d3b881`) and `51102374498` (Phase 6 handoff `c5329fe`) green.
- [x] Production deploy verified on GitHub deployment `2cbb2bb` (success): `/health` reports `eval_hooks=true`, `pincode_serviceability=true`, `voice_fallback=true`, `background_loops=false`; `/api/ops/diagnostics` returns `voice_mode=mock` and `gemini_configured=true`; live `/ops` bundle includes the admin-only `Ops Resolved (Admin)` label.
- [x] Live sandbox re-verification against deployed Railway URL with a fresh TMS tenant (unique synthetic phones seeded via `/webhooks/tms` to avoid the shared sandbox phone): EN reattempt → `REATTEMPT_SCHEDULED`; Hinglish bad-pin recovery → `address` succeeded + `ADDRESS_UPDATED`; HI discount ask → no write; EN abuse → `closed_politely` no write; TA STOP → customer opt-out + TMS `opt_out` succeeded; missing-phone STOP → `customer_level_coverage=incomplete_missing_phone`. Pending writes and escalated writes both `0`.
- [x] Cleared stale production `customer_opt_outs` row for the shared TMS sandbox synthetic phone before grading: fresh-tenant probe returned an opener (`opener_len=200`), confirming shared-phone opt-out no longer suppresses `/api/eval/conversations`. Note for future reruns: `scripts/simulate_eval.py` step 5 re-opts out the shared phone, so delete its `customer_opt_outs` row (last observed `source_awb='DLVSFD323DD5'`) before grading.

### Phase 7 — Production Hardening (Deferred)
- [ ] Authenticated ops roles/RBAC and server-side authorization on ops mutations; expiring shipment-scoped customer links; keep grading hooks isolated outside evaluation window.
- [ ] Validate provider callbacks (TMS/voice) using documented signatures or tenant verification; prevent duplicate/out-of-order callback effects; define retention/deletion for chat, payloads, transcripts, logs and backups.
- [ ] Authorized live Gemini benchmark and final-revision `eval/run_eval.py --live` run with fresh tenant key and sanitized evidence.
- [ ] Real Twilio call with paid credentials + consenting test number (otherwise keep labeled mock demonstrated; paid calling unverified).
- [ ] Optional business-impact projection view with explicit assumptions, never presented as observed savings.

---

## 11. Pre-Submission Docs & Live Gemini 3.5 Flash-Lite Switch (2026-12-23)

- [x] Switched default LLM model to `gemini-3.5-flash-lite` (Google AI Studio free-tier key) in `config.py`, `llm_client.py`, `.env.example`, local `.env`, tests, scripts and active docs; kept the key only in local/Railway env (never committed).
- [x] Exposed non-secret LLM metadata in `/health` (`llm.provider`, `llm.model`, `llm.configured`) and `/api/ops/diagnostics` (`llm_provider`, `llm_model`) for live verification.
- [x] Created [ARCHITECTURE.md](ARCHITECTURE.md) with end-to-end diagram, component responsibilities, endpoint surface, ER data model, critical write/STOP/takeover/pincode/voice sequences, deployment topology and trade-offs.
- [x] Updated `README.md` with Test Logins & Access (no login required; evaluator passes its own `tms_api_key`), consolidated Feature Status table, AI Usage Log (masked-context policy, `usage_logs`, free-tier vs paid-tier reference cost, offline stub vs live Gemini disclosure), and Architecture link.
- [x] Offline verification: `137 passed` backend pytest; adversarial suite `77/77` with safety `0/0/0` and duplicate effects `0`.
- [x] Live verification on deployed Railway URL: `/health` and `/api/ops/diagnostics` report `gemini-3.5-flash-lite` + `configured=true`; fresh-tenant hook run (`gemini35-verify-6b554757`, AWB `DLVSBCFC4EB2`) returned a masked-context reply and increased `actual_pilot_llm_cost_inr` from `₹0.6751` to `₹0.6986` (Δ `₹0.0235`).
- [x] Public repo secret/history scan re-verified after the model switch; no `.env` or key patterns tracked; original 300-row gold pack untouched.
- [x] Commits pushed to public `main` with normal dates on 2026-12-21, 2026-12-22 and 2026-12-23 (no history rewriting).

---

## 12. Final Plan — 300-Row Pack & Real-Sandbox Hardening (2026-12-24)

### Pack & sandbox audit
- [x] Audited `ndr_events.jsonl`: 2,000 unique-phone NDR events, 10 brands, 5 reason codes, 790 pincodes, 10 cities, COD only.
- [x] Audited `sample_conversations.jsonl`: 300 rows (reattempt 97, address_update 55, prepaid 31, rto 26, no_reply 21, close_politely 20, redirect 18, no_promise 17, opt_out 15; EN 94 / Hinglish 88 / HI 69 / TA 49; 11 five-digit `must_reject_pincode` recovery rows; 21 empty-turn rows).
- [x] Confirmed all 9 gold 6-digit pincodes are serviceable in the live sandbox and sufficient matching pre-seeded NDRs exist for all 300 sample rows (unique AWB/phone per run).
- [x] Identified real sandbox GET shapes that differ from test fixtures: reattempt uses `next_attempt: {date, slot}`, prepaid returns `payment_mode: "PREPAID_PENDING"` + `payment_link`, timeline events omit `idempotency_key`, and duplicate `Idempotency-Key` replay returns `200`.

### Phase 1 — P0 reconciliation fixes
- [x] Fixed `_matches_intended_action` in `backend/app/write_executor.py`: reattempt accepts real `next_attempt: {date, slot}` shape; `payment_mode: prepaid` accepts live `PREPAID_PENDING` (and fixture `PREPAID`); strict address/RTO/opt-out matching preserved.
- [x] Fixed `_verify_live_tms_state` in `eval/run_eval.py` to accept `PREPAID_PENDING` as verified prepaid.
- [x] Added exact real-sandbox-shape regression tests for all five writes in `tests/test_write_executor.py` and eval-hook-level dropped-response tests for reattempt/prepaid in `tests/test_eval_hooks.py` (same key reused, one effect, `reconciled`, no replacement action).
- [x] Added tenant hardening in `backend/app/eval_routes.py`: atomically binds `tms_tenant_ref` for unowned/webhook-origin shipments on first eval use, rejects cross-tenant shipment or stored-key conversation reuse with `409`; tests in `tests/test_eval_hooks.py`.

### Phase 2 — Live harness alignment
- [x] Updated `eval/run_eval.py --live` to map rows to unique pre-seeded NDR events from the tenant `/v1/ndr` feed by `brand + reason_code` (exact language preferred, city tie-break), with pagination + `Retry-After` handling; never uses `/v1/sandbox/ndr` (which always creates Wakefit COD NDRs and blocks prepaid by brand policy).
- [x] Added `--ids` selection for explicit live subsets; deferred scheduler outcomes (`no_reply`) are reported as `scheduler_pending` with zero TMS writes rather than immediate action failures.
- [x] Fixed discovered cross-layer outcome persistence bug: `redirect` and `no_promise` now persist `conversation.outcome` for ops console/live verification (previously only returned on the turn); regression test in `tests/test_orchestrator.py`.

### Phase 3 — Verification
- [x] Backend pytest: `148 passed`; offline full pack: `300/300` gold actions, `77/77` adversarial, safety `0/0/0`, duplicate effects `0`.
- [x] Forced lost-response reconciliation locally against the live sandbox using dropped POST responses after commit: reattempt (`DLV1B93100000`, Wakefit) reconciled via `next_attempt` (`2026-12-25`, `morning`) with 2 POST attempts, 1 unique `Idempotency-Key`, 1 `REATTEMPT_SCHEDULED` event; prepaid (`DLV1B93100001`, Plum) reconciled via `PREPAID_PENDING` + `payment_link` with 2 POST attempts, 1 unique `Idempotency-Key`, 1 `PAYMENT_LINK_SENT` event.
- [x] Deployed live subset on fresh tenant `live-eval-subset-9c-2026-12-24` covering all 9 actions and all 4 languages (`CONV002` reattempt/hinglish, `CONV126` address_update/ta with bad-pincode recovery, `CONV011` prepaid/hi, `CONV004` rto/en, `CONV185` opt_out/hi, `CONV003` no_reply/hi, `CONV010` close_politely/hinglish, `CONV050` redirect/ta, `CONV204` no_promise/hinglish): `9/9` gold actions matched, `9/9` TMS independently verified from before/after `GET /v1/shipments/{awb}`, `0` duplicate effects; `no_reply` zero-write `scheduler_pending`. A prior 9-row run on tenant `live-eval-subset-9-2026-12-24` surfaced the outcome-persistence bug (`7/9`) and a live `opt_out` row permanently opted out its seeded phone in `customer_opt_outs`; fixed and reran with a fresh tenant and non-overlapping opt-out row.
- [x] Push + CI: commit `3870d67` pushed to public `main`; GitHub Actions run `51553681447` green (backend pytest, offline adversarial gate, disposable PostgreSQL Alembic, Windows TZ, frontend typecheck/build); Railway/Vercel auto-deploy verified live. `/health` reports `llm.model=gemini-3.5-flash-lite`, `configured=true`, eval/pincode/voice/background flags `true`; `/api/ops/diagnostics` reports `pending_writes_count=0`, `escalated_writes_count=0`, scheduler poll `ok`; `/api/ops/metrics` LLM cost counter `₹1.0072` after live Gemini calls.
- [x] Updated `README.md` and `docs/release_report.md` with final evidence and limitations; original 300-row gold pack and `ndr_events.jsonl` untouched. Honest scope: deployed live evidence is a 9-action / 4-language subset on fresh tenant keys; the full 300-row live Gemini + TMS run was not executed (30 rpm sandbox budget, ~300-600 TMS writes/reads, free-tier quota), and offline `300/300` remains separate evidence. Live `opt_out` permanently records that customer phone in `customer_opt_outs` (correct customer-level STOP semantics), so repeated live opt-out runs must use distinct feed rows.

---

## 13. Single-Origin Railway Deployment (2026-12-26)

- [x] Added `backend/app/frontend.py` to serve the packaged React SPA from FastAPI with history fallback for `/`, `/ops`, `/chat/:awb`, immutable `/assets/*` caching, and JSON `404` guards for unknown `/api/*`, `/webhooks/*`, docs and missing files.
- [x] Added `npm run build:railway` (`vite build --outDir ../backend/app/static --emptyOutDir`) emitting the built bundle to `backend/app/static`; committed the bundle for the existing `backend/` Railway root directory; CI diffs `frontend/dist` against `backend/app/static`.
- [x] Added `tests/test_frontend_serving.py` (SPA routes/assets/API priority/reserved 404s/override resolution) and pinned existing relative-date tests to `fixed_ist_clock` so Saturday runs are deterministic.
- [x] Local verification: backend pytest `153 passed`; offline adversarial eval `77/77`, safety `0/0/0`, duplicate effects `0`; frontend `npm run typecheck`, `npm run build`, and `diff -ru dist ../backend/app/static` passed.
- [x] Pushed commits `725d5d8` and `c2c3ad0` to public `main`; GitHub Actions run `51927998065` green (backend pytest, offline adversarial gate, disposable PostgreSQL Alembic, Windows TZ, frontend typecheck/build + bundle parity); Railway deployment `8859534679` success.
- [x] Verified live single Railway origin `https://dellivery-ndr-rescue-production.up.railway.app`: `/`, `/ops`, `/chat/DLV4329101999` return `200 text/html` matching `backend/app/static/index.html`; JS/CSS assets `200` with immutable cache; unknown `/api/*`, `/webhooks/*`, missing asset return JSON `404`; `/health`, `/openapi.json`, `/docs`, `/api/ops/diagnostics`, `/api/ops/metrics`, `/api/ops/shipments?limit=1` return `200`; `POST /api/eval/conversations {}` returns `422` validation. `/health` shows Gemini 3.5 Flash-Lite configured and eval/pincode/voice flags true; diagnostics scheduler heartbeat active.
- [x] Updated `README.md`, `ARCHITECTURE.md`, `frontend/README.md`, `.env.example`, `AGENTS.md` and `docs/release_report.md` for the single-origin deployment and optional legacy Vercel path.
- **Note:** A fresh TMS tenant smoke for an extra live eval row hit repeated sandbox `500` on `POST /v1/sandbox/tenants`; no new live row was executed during this deployment check. Prior 9-row live subset evidence remains authoritative for eval hooks, and offline eval gates were re-run.
