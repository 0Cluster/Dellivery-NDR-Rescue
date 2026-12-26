# AGENTS.md — Dellivery NDR Rescue

Shared context and non-negotiable invariants for any AI agent or contributor working in this repository.

## 1. Project Context
- **Challenge:** India AI Open Round 2 — FDE Build ("Dellivery NDR Rescue: save failed deliveries on WhatsApp").
- **Source of truth for scope & progress:** [plan.md](plan.md) (Track A Essentials → Track B Good-to-Have → Track C Bonus +30).
- **M1 Discovery Note:** [docs/discovery.md](docs/discovery.md) (keep strictly ≤ 2 pages).
- **TMS Sandbox:** `https://d2fx6o52qv8n2b.cloudfront.net` (30 req/min per key, random `5xx`, dropped responses on writes that succeeded, webhooks drop events).

## 2. Locked Tech Stack
- **Backend:** Python + FastAPI + SQLAlchemy 2.0 (async) + Alembic + `httpx` + Pydantic v2.
- **Database:** PostgreSQL in production (Railway); `sqlite+aiosqlite:///:memory:` for fast pytest runs.
- **Frontend:** React + Vite + TypeScript + Tailwind CSS — built into `backend/app/static` and served same-origin by FastAPI on Railway (optional Vercel static deploy still supported).
- **LLM:** Hosted `gemini-3.5-flash-lite` (Google AI Studio free-tier key, Google AI API) — structured JSON output on **masked** context only.
- **Voice (Track C Bonus 3):** Deferred until Track A, Track B, Bonus 1, and Bonus 2 are complete.

## 3. Repository Layout
```text
.
├── AGENTS.md                  # You are here: invariants & repo guide for agents
├── plan.md                    # Phased build plan, working tree, live progress checklist
├── .env.example               # Environment variables (copy to .env; never commit .env)
├── docs/discovery.md          # M1 discovery note (<= 2 pages)
├── backend/
│   ├── pyproject.toml         # Backend deps & pytest config
│   ├── requirements.txt       # Runtime deps for Railway
│   ├── requirements-dev.txt   # Test deps (pytest, pytest-asyncio, aiosqlite)
│   ├── alembic.ini            # Migration config
│   ├── alembic/               # DB migrations (0001_initial_schema.py)
│   └── app/
│       ├── config.py          # Pydantic settings (.env, railway postgres:// normalization)
│       ├── frontend.py        # Same-origin SPA serving/fallback + immutable assets
│       ├── static/            # Built React bundle packaged for single-service deploy
│       ├── security.py        # normalize_phone, compute_phone_hmac, key_fingerprint, CryptoBox
│       ├── db.py              # Async SQLAlchemy engine, sessionmaker, Base, init_db
│       ├── models.py          # Core tables incl. customer_opt_outs & pending_writes
│       ├── tms_client.py      # Per-key rate limiter (<=25 rpm), retries, pagination, TMS endpoints
│       ├── write_executor.py  # action_intent_id idempotency + mandatory GET reconciliation
│       ├── ingestion.py       # Shared poll + webhook NDR ingestion deduped by ndr_id
│       ├── date_utils.py      # IST non-Sunday date/slot validation & local parsing
│       ├── safety.py          # Opt-out, abuse, discount/refund, anti-promise, PII masker
│       ├── extractors.py      # Secure local address/pincode/language extraction (pre-mask)
│       ├── templates.py       # 4-lang (en/hinglish/hi/ta) openers & reply templates
│       ├── llm_client.py      # Gemini 3.5 Flash-Lite structured JSON client (masked only)
│       ├── orchestrator.py    # Shared live chat + eval orchestrator & safety pipeline
│       ├── scheduler.py       # Single reminder (max 1) + unanswered escalation
│       ├── eval_routes.py     # Exact /api/eval/* hooks (ENABLE_EVAL_HOOKS)
│       └── main.py            # FastAPI entrypoint (/health, /webhooks/tms, /api/eval/*, SPA mount)
├── frontend/                  # React/Vite app (/ops console, /chat/:awb web chat — Phase A4)
├── tests/                     # pytest unit, fault-injection, and integration tests
├── eval/                      # 300-conv eval harness & adversarial tests (Track B G1)
└── scripts/                   # Dev-only CLI utilities (e.g., seeding sandbox NDRs)
```

## 4. Non-Negotiable Invariants (Do NOT Break)
1. **Track A before B & C:** Do not build Track B or Track C features until Track A's Essential Release Gate in `plan.md` passes.
2. **PII vs. Address Extraction Order:**
   `opt-out/takeover check → secure local structured address extraction → persist fields → mask PII → LLM`.
   Never send raw phone numbers, street addresses, or customer names to LLM prompts, app logs, or tracing tools. If local extraction cannot identify a field, ask the customer for that component separately.
3. **Action-Intent Idempotency Keys:**
   Mint a unique UUID `action_intent_id` per confirmed logical action (atomically with `confirming → executing`). Derive `Idempotency-Key` from `action_intent_id` (`ndr-{action_intent_id}`). Reuse the **exact same key** across every retry; mint a new key only for a genuinely new confirmed action. Never hash payloads as the key.
4. **Mandatory Lost-Response Reconciliation:**
   On any ambiguous write failure (timeout, dropped connection, `502`/`503`/`504`, exhausted `5xx`), **always** call `GET /v1/shipments/{awb}` to verify whether the write landed. Mark `succeeded`/`reconciled` only after confirmation; otherwise mark `escalated`. Never create a replacement action to compensate for uncertainty.
5. **Customer-Level Permanent `STOP`:**
   Store opt-outs in `customer_opt_outs` keyed by `phone_hmac` (HMAC-SHA256 of normalized phone with `PHONE_HMAC_PEPPER`). Check before **every** outbound message, opener, reminder, or future shipment ingestion. Call TMS `/opt-out` for the current shipment and send **one** confirmation only.
6. **Concurrency Guard on Human Takeover:**
   Re-check `human_takeover` and `customer_opt_outs` atomically in DB immediately before emitting any automated AI reply or reminder.
7. **Exact Eval Hook Contract (Phase A2, gated by `ENABLE_EVAL_HOOKS=true`):**
   - `POST /api/eval/conversations` with `{"awb", "tms_api_key"}` → `{"conversation_id", "messages": [{"text"}]}` (always use the request's `tms_api_key`, never a global env key).
   - `POST /api/eval/conversations/{id}/messages` with `{"text"}` → `{"messages": [{"text"}]}` (synchronous through TMS write-back; uses the same orchestrator as live chat).
8. **Track A vs. Track C Splits:**
   - **Pincode:** Track A requires pincode, 6-digit regex validation, `line1`/`landmark` preservation, and handling TMS write rejection. Live pre-write `GET /v1/pincodes/{pincode}` lookup + cache + timeline badge is **Track C (Bonus 1)**.
   - **Languages:** All 4 openers & replies (`en`, `hinglish`, `hi`, `ta`) are **Track A (Mandatory)**. Strict Devanagari/Tamil script-ratio QA & tone polish is **Track C (Bonus 2)**.
9. **Honest Cost Reporting:**
   Report actual pilot web-chat/LLM/infra cost separately from hypothetical future WhatsApp Business API session charges.

## 5. Security & Secrets
- Never commit `.env`, API keys, or `1797841775583-dellivery_pack_v1.1/`.
- Never log raw `tms_api_key` values (use `key_fingerprint()`) or plaintext phones.
- Keep `DATA_ENCRYPTION_KEY` and `PHONE_HMAC_PEPPER` configured in production.

## 6. Commands
```bash
# Run backend tests (once backend/.venv is created)
cd backend && .venv/bin/pytest

# Run FastAPI dev server
cd backend && .venv/bin/uvicorn app.main:app --reload --port 8000

# Run Alembic migrations (against configured DATABASE_URL)
cd backend && .venv/bin/alembic upgrade head
```

## 7. Progress Tracking
- Keep checkboxes in **`plan.md`** updated at the end of every phase.
- Update the **Working Tree / Directory Structure** section in `plan.md` whenever modules are added, moved, or removed.
