# Dellivery NDR Rescue

AI agent and live Gurugram ops console that rescues failed Cash-on-Delivery (COD) shipments (NDRs) over a WhatsApp-style web chat in **English, Hinglish, Hindi (Devanagari), and Tamil**, writes verified outcomes back to the flaky Dellivery TMS sandbox idempotently, and gives ops agents live visibility with human takeover.

Built for **India AI Open Round 2 — FDE Build**. See [docs/discovery.md](docs/discovery.md) (≤ 2 pages) for user research, metrics, pilot scope, and risks, and [plan.md](plan.md) for the live build checklist.

---

## Live URLs *(update after Railway / Vercel deploy)*

- **Ops Console (`/ops`):** `https://<your-vercel-app>.vercel.app/ops`
- **Customer Web Chat (`/chat/:awb`):** `https://<your-vercel-app>.vercel.app/chat/<AWB>`
- **Backend API (`/health`):** `https://<your-railway-app>.up.railway.app/health`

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
```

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
| `ENABLE_PINCODE_SERVICEABILITY` | `false` | Track C Bonus 1 flag (keep `false` until Track A gate passes) |
| `ENABLE_VOICE_FALLBACK` | `false` | Track C Bonus 3 flag (keep `false` until Track A gate passes) |
