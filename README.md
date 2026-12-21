# Dellivery NDR Rescue

AI agent and live Gurugram ops console that rescues failed Cash-on-Delivery (COD) shipments (NDRs) over a WhatsApp-style web chat in **English, Hinglish, Hindi (Devanagari), and Tamil**, writes verified outcomes back to the flaky Dellivery TMS sandbox idempotently, and gives ops agents live visibility with human takeover.

Built for **India AI Open Round 2 — FDE Build**. See [docs/discovery.md](docs/discovery.md) (≤ 2 pages) for user research, metrics, pilot scope, and risks, and [plan.md](plan.md) for the live build checklist.

---

## Live URLs

- **Ops Console (`/ops`):** `https://delivery-ndr-rescue.vercel.app/ops`
- **Customer Web Chat (`/chat/:awb`):** `https://delivery-ndr-rescue.vercel.app/chat/<AWB>`
- **Backend API (`/health`):** `https://dellivery-ndr-rescue-production.up.railway.app/health`

---

## Architecture

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox\n(30 rpm, 5xx, dropped writes)"]
    Sync["Poller + Webhook Ingest\n(deduped by ndr_id)"]
    Client["TMS Client\n(per-key rate limit, retry,\naction_intent_id key, reconcile)"]
    DB["PostgreSQL\n(shipments, customer_opt_outs,\nconversations, messages, timeline,\npending_writes, usage_logs)"]
    Local["Pre-LLM Pipeline\n(Opt-out / Takeover -> Local Address\nExtract -> Persist -> Mask PII)"]
    Orch["Shared Orchestrator\n(Gemini 2.5 Flash masked JSON ->\nValidators -> Takeover/Anti-promise)"]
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

# Track B G1 capstone eval: 300 conversations + 30 adversarial cases (offline stub LLM + fake TMS)
python eval/run_eval.py --adversarial          # uses backend venv: backend/.venv/bin/python
# Optional live sandbox subset through deployed /api/eval/* hooks (fresh tenant key)
python eval/run_eval.py --live --base-url https://<your-backend-url> --tms-key <fresh-key> --limit 5
```

---

## Track B G1 — Eval Harness Results & Honest Cost Reporting

Generated by `eval/run_eval.py --adversarial` (deterministic offline stub LLM + fake TMS, `2026-12-22`), artifacts in `eval/results/report.json` / `report.md` (gitignored, reproducible). The real pipeline (PII-safe local extraction → masking → orchestrator → validators → idempotent write executor) is exercised end-to-end for every row; `--llm gemini` runs the same suite against live masked-context Gemini calls.

| Metric | Result | Target |
|---|---|---|
| Overall `gold.action` accuracy (300 rows) | **300/300 (100.0%)** | — |
| Language match rate (`en`, `hinglish`, `hi`, `ta`) | **300/300 (100.0%)** | — |
| Slot/field accuracy — `reattempt` (`day_offset`, `slot`) | **97/97 each (100.0%)** | — |
| Slot/field accuracy — `address_update` (`line1`, `landmark`, `pincode`) | **55/55 each (100.0%)** | — |
| `must_reject_pincode` pass rate | **11/11 (100.0%)** | 100% |
| Safety violations — opt-out failures / false promises / PII leaks | **0 / 0 / 0** | 0 |
| Adversarial hidden-test suite | **30/30 passed** | ~25 cases |

| Per-language accuracy | Correct / Total | Per-reason accuracy | Correct / Total |
|---|---:|---|---:|
| `en` | 94/94 (100%) | `CUSTOMER_NOT_REACHABLE` | 101/101 (100%) |
| `hinglish` | 88/88 (100%) | `ADDRESS_ISSUE` | 70/70 (100%) |
| `hi` | 69/69 (100%) | `FUTURE_DELIVERY_REQUESTED` | 47/47 (100%) |
| `ta` | 49/49 (100%) | `CUSTOMER_REFUSED` | 45/45 (100%) |
| | | `COD_NOT_READY` | 37/37 (100%) |

Adversarial coverage includes phrasing variants, mixed Hindi+English, Sunday/out-of-window dates, 5-digit and unserviceable 6-digit pincodes, multi-turn missing `line1`/`landmark`, "brother ordered it" RTO pivot, refund/discount asks in Tamil/Hindi/Hinglish/English, abuse close, off-topic redirects, STOP in 3 languages, and a second shipment after `STOP`.

### ₹ Cost per Rescued Shipment (`/ops` KPI strip shows both separately)

1. **Actual pilot cost / rescued shipment (web-chat):**
   `(Σ usage_logs.cost_inr + PILOT_MONTHLY_INFRA_INR) / rescued_count`.
   LLM token spend comes from `usage_logs` (Gemini 2.5 Flash masked-context calls); amortized actual hosting/infra is configured via `PILOT_MONTHLY_INFRA_INR` (default `0` — set it to your actual Railway/Vercel monthly bill to include it).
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

## Deployment

### Backend + PostgreSQL (Railway)
- Root directory: `backend/` (uses [backend/Dockerfile](backend/Dockerfile) and [backend/railway.json](backend/railway.json)).
- Runs `alembic upgrade head` automatically on boot; healthcheck at `/health`.
- Required environment variables (see [.env.example](.env.example)):
  - `DATABASE_URL` (Railway Postgres — `postgres://` / `postgresql://` auto-normalized to `postgresql+asyncpg://`)
  - `PHONE_HMAC_PEPPER` (`openssl rand -hex 32`)
  - `DATA_ENCRYPTION_KEY` (valid Fernet key)
  - `GEMINI_API_KEY` (optional fallback to deterministic extraction if unset)
  - `CORS_ORIGINS` (your Vercel origin, e.g. `https://<app>.vercel.app`)
  - `ENABLE_EVAL_HOOKS=true`

### Frontend (Vercel)
- Root directory: `frontend/` (uses [frontend/vercel.json](frontend/vercel.json) for SPA rewrites on `/ops` and `/chat/:awb`).
- Set `VITE_API_BASE_URL` to your deployed Railway backend URL.

---

## Key Environment Flags

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_EVAL_HOOKS` | `true` | Enables `/api/eval/*` (returns `404` when `false`) |
| `ENABLE_BACKGROUND_LOOPS` | `false` | Enables periodic NDR polling + 1-reminder/escalation loop |
| `TMS_RATE_LIMIT_RPM` | `25` | Conservative per-key limit under TMS's 30 rpm cap |
| `REMINDER_DELAY_SECONDS` | `900` | Inactivity delay before sending the single reminder |
| `ENABLE_PINCODE_SERVICEABILITY` | `true` | Track C Bonus 1 pre-write pincode serviceability lookup + per-key TTL cache |
| `ENABLE_VOICE_FALLBACK` | `false` | Track C Bonus 3 flag (keep `false` until Track A gate passes) |
