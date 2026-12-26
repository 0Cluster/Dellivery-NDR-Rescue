# Architecture — Dellivery NDR Rescue

This document describes the production topology, component responsibilities, data model, critical request/write sequences, and engineering trade-offs for the Dellivery NDR Rescue pilot (India AI Open Round 2 — FDE Build).

Related documents: [README.md](README.md) (setup, feature status, AI usage log), [docs/discovery.md](docs/discovery.md) (pilot brief), [docs/release_report.md](docs/release_report.md) (remediation evidence and limitations), [plan.md](plan.md) (progress checklist).

---

## 1. System Context

Dellivery receives non-delivery reports (NDRs) for Cash-on-Delivery shipments from a flaky TMS sandbox (30 req/min per key, random `5xx`, dropped write responses, dropped webhooks). The system:

1. Ingests NDRs from the TMS via polling (source of truth) and a deduped webhook endpoint.
2. Opens a WhatsApp-style web chat with the customer in English, Hinglish, Hindi (Devanagari), or Tamil via the allowed built-in `/chat/:awb` channel.
3. Extracts structured address/pincode/language data **locally before masking**, then calls **Gemini 3.5 Flash-Lite** with masked context only for intent classification.
4. Validates everything deterministically (dates in IST excluding Sundays, pincodes, brand policy, anti-promise, confirmation).
5. Writes confirmed actions back to TMS using an `action_intent_id`-derived `Idempotency-Key` and mandatory `GET /v1/shipments/{awb}` reconciliation on ambiguous outcomes.
6. Gives ops agents a live console (`/ops`) with queue filters, timelines, human takeover, structured TMS action forms, voice fallback controls, brand config, and honest cost metrics.

```mermaid
flowchart LR
    subgraph Client["Customer & Ops Channels"]
        Chat["Customer Web Chat<br/>/chat/:awb<br/>5s poll"]
        Ops["Ops Console<br/>/ops<br/>6s poll, pause, mobile sheets"]
    end

    subgraph Edge["Deployment"]
        API["Railway<br/>FastAPI + SQLAlchemy 2.0<br/>Alembic on boot<br/>same-origin React SPA + API"]
        DB[("PostgreSQL<br/>Railway")]
    end

    subgraph Ingest["Ingestion"]
        Poll["Poll loop<br/>paginated TMS feed<br/>every 60s"]
        Hook["POST /webhooks/tms<br/>dedupe by ndr_id"]
        IngestSvc["ingestion.py<br/>normalize, encrypt phone,<br/>HMAC, opt-out check"]
    end

    subgraph Core["Shared Orchestrator"]
        Safety["Safety precedence<br/>STOP → takeover → abuse →<br/>discount ask → confirm"]
        Local["Local extractors<br/>address fields, pincode,<br/>language, IST slots"]
        Mask["PII masker + allowlist<br/>sanitize_llm_context()"]
        LLM["Gemini 3.5 Flash-Lite<br/>masked JSON only<br/>x-goog-api-key header"]
        Validators["Deterministic validators<br/>brand policy, anti-promise,<br/>confirmation, slot/date"]
        Sched["Scheduler<br/>1 opener → 1 reminder →<br/>escalation; stale-write recovery"]
    end

    subgraph TMSLayer["TMS Boundary"]
        TMSClient["TMSClient<br/>per-key 25 rpm limiter<br/>retries + Retry-After<br/>pincode lookup cache"]
        Exec["write_executor<br/>pending_writes row →<br/>Idempotency-Key ndr-{id} →<br/>mandatory GET reconcile"]
    end

    subgraph TrackC["Track C (flagged)"]
        Pincode["Pincode serviceability<br/>ENABLE_PINCODE_SERVICEABILITY"]
        Voice["Voice fallback<br/>ENABLE_VOICE_FALLBACK<br/>mock | twilio"]
    end

    TMS[("Dellivery TMS Sandbox")]

    Chat --> API
    Ops --> API
    API --> IngestSvc
    TMS --> Poll --> IngestSvc
    TMS --> Hook --> IngestSvc
    IngestSvc --> DB
    API --> Safety --> Local --> Mask --> LLM
    Mask --> Validators --> Exec
    Exec --> TMSClient --> TMS
    TMSClient --> Pincode
    Sched --> DB
    Sched --> Chat
    API --> Voice --> TMS
    API --> DB
    Exec --> DB
    Voice --> DB
```

---

## 2. Repository & Component Responsibilities

| Layer | Module(s) | Responsibility |
|---|---|---|
| Entry point | `backend/app/main.py` | FastAPI app, `/health`, `/webhooks/tms`, lifespan-owned `TMSClient`, background loops, router wiring, SPA mount |
| Frontend serving | `backend/app/frontend.py`, `backend/app/static/` | Same-origin static React bundle with SPA fallback for `/`, `/ops`, `/chat/:awb`; reserved API/webhook paths stay `404`; immutable hashed assets |
| Config | `backend/app/config.py` | Pydantic settings from `.env`/env; `postgres://` → `postgresql+asyncpg://` normalization; feature flags |
| Database | `backend/app/db.py`, `backend/app/models.py`, `backend/alembic/` | Async engine/session, ORM models, forward migrations `0001`–`0003` |
| Security | `backend/app/security.py` | Phone normalization, HMAC-SHA256 `phone_hmac`, key fingerprints, Fernet `CryptoBox` |
| Ingestion | `backend/app/ingestion.py` | Shared poll + webhook ingest, `ndr_id` dedupe, AWB collision detection, STOP suppression at ingest |
| TMS client | `backend/app/tms_client.py` | Shared async `httpx` client, per-key rate limiter (≤25 rpm), `429`/`5xx` retries, `Retry-After`, pagination, shipment/pincode/write endpoints |
| Write executor | `backend/app/write_executor.py` | Durable `pending_writes`, unique `action_intent_id`, derived `Idempotency-Key`, strict reconciliation, stale-write recovery |
| Orchestrator | `backend/app/orchestrator.py` | Shared live chat / eval / ops message pipeline; safety order; confirmation; TMS write execution; usage logging |
| Safety | `backend/app/safety.py` | Opt-out detection, abuse/off-topic/discount detection, anti-promise filter, PII masking, LLM context sanitizer |
| Extractors | `backend/app/extractors.py` | Pre-mask local address (`line1`/`landmark`/`pincode`), pincode format, language detection |
| Dates | `backend/app/date_utils.py` | IST timezone, local parsing, non-Sunday re-attempt slot validation |
| Templates | `backend/app/templates.py` | Openers and reply templates for `en`, `hinglish`, `hi`, `ta` |
| LLM | `backend/app/llm_client.py` | Gemini 3.5 Flash-Lite REST client, JSON schema, usage/cost calculation, fail-closed fallback |
| Scheduler | `backend/app/scheduler.py` | Proactive openers, single reminder, unanswered escalation, atomic re-checks |
| Eval hooks | `backend/app/eval_routes.py` | Exact `POST /api/eval/conversations` and `POST /api/eval/conversations/{id}/messages` contract |
| Chat API | `backend/app/chat_routes.py` | `GET/POST /api/chat/{awb}` for the customer web chat |
| Ops API | `backend/app/ops_routes.py` | Brand configs, diagnostics, metrics, cursor-paginated shipments, detail, takeover, manual messages, resolve, structured TMS actions, write retry, voice trigger |
| Pincode (Bonus 1) | `backend/app/pincode_service.py` | Tenant-scoped TTL cache + `GET /v1/pincodes/{pincode}` lookup, city alias comparison, fail-open metadata |
| Voice (Bonus 3) | `backend/app/voice_service.py`, `backend/app/voice_routes.py` | Idempotent single call per NDR, multilingual script, mock/Twilio providers, callback processing, TMS write reuse |
| Frontend | `frontend/src/` | Ops console (`/ops`), customer chat (`/chat/:awb`), responsive mobile master-detail layouts, brand config, metrics |

### HTTP / Route Surface

| Method & path | Purpose |
|---|---|
| `GET /health` | Status, env, feature booleans, LLM provider/model/configured (no secrets) |
| `POST /webhooks/tms` | TMS NDR webhook (deduped by `ndr_id`; 409 on AWB collision) |
| `POST /api/eval/conversations` | **Exact grading hook #1:** body `{"awb","tms_api_key"}` → `{"conversation_id","messages":[{"text"}]}` |
| `POST /api/eval/conversations/{conversation_id}/messages` | **Exact grading hook #2:** body `{"text"}` → `{"messages":[{"text"}]}`; synchronous through TMS write-back |
| `GET /api/chat/{awb}` / `POST /api/chat/{awb}/messages` | Live customer web-chat state and send |
| `GET/PUT /api/ops/brand-configs...` | Per-brand tone/languages/allowed actions |
| `GET /api/ops/diagnostics` | Scheduler heartbeat, pending/escalated counts, voice mode, LLM provider/model, configured flags |
| `GET /api/ops/metrics` | Distinct-NDR KPIs, verified rescues, actual pilot cost vs hypothetical WhatsApp projection |
| `GET /api/ops/shipments`, `GET /api/ops/shipments/{awb}` | SQL-filtered cursor-paginated queue and full shipment/conversation/timeline/writes/voice detail |
| `POST /api/ops/conversations/{id}/takeover`, `/messages`, `/resolve`, `/actions` | Human takeover, manual ops reply (masked + anti-promise), admin resolve, confirmed TMS action |
| `POST /api/ops/writes/{action_intent_id}/retry` | Reuse existing idempotency key to retry an unresolved write |
| `POST /api/ops/shipments/{awb}/voice-fallback` | Idempotent voice fallback trigger (guarded) |
| `POST /webhooks/voice`, `GET/POST /webhooks/voice/twiml/{voice_call_id}` | Voice provider callbacks / TwiML |

---

## 3. Data Model

```mermaid
erDiagram
    SHIPMENTS ||--o{ CONVERSATIONS : has
    SHIPMENTS ||--o{ TIMELINE_EVENTS : records
    SHIPMENTS ||--o{ PENDING_WRITES : attempts
    SHIPMENTS ||--o{ VOICE_CALLS : might_call
    CONVERSATIONS ||--o{ MESSAGES : contains
    CONVERSATIONS ||--o{ USAGE_LOGS : bills
    CUSTOMER_OPT_OUTS }o--o{ SHIPMENTS : suppresses_by_phone_hmac

    CUSTOMER_OPT_OUTS {
        string phone_hmac PK
        string source_awb
        string reason
        bool tms_opt_out_synced
        datetime opted_out_at
    }
    SHIPMENTS {
        string awb PK
        string ndr_id UK
        string brand
        string reason_code
        string payment_mode
        int cod_amount
        string customer_name
        text customer_phone_enc
        string phone_hmac
        json address_json
        json items_json
        string status
        bool opted_out
        string outreach_status
        datetime first_opener_at
        string tms_tenant_ref
    }
    CONVERSATIONS {
        string id PK
        string awb FK
        string phone_hmac
        string channel
        text tms_api_key_enc
        string state
        string language
        json collected_json
        datetime reminder_sent_at
        datetime last_customer_message_at
        bool human_takeover
        string outcome
    }
    MESSAGES {
        string id PK
        string conversation_id FK
        string sender
        text text
        text masked_text
        datetime created_at
    }
    TIMELINE_EVENTS {
        string id PK
        string awb FK
        string event_type
        string actor
        json metadata_json
        datetime created_at
    }
    PENDING_WRITES {
        string action_intent_id PK
        string idempotency_key UK
        string awb FK
        string ndr_id
        string conversation_id
        string action
        json payload_json
        string status
        int attempts
        int last_http_status
        text last_error
        json response_json
    }
    BRAND_CONFIGS {
        string brand PK
        string tone
        json allowed_actions_json
        json languages_json
        text escalation_note
    }
    USAGE_LOGS {
        string id PK
        string conversation_id
        string provider
        string model
        int input_tokens
        int output_tokens
        float cost_inr
    }
    VOICE_CALLS {
        string id PK
        string action_intent_id UK
        string idempotency_key UK
        string awb FK
        string conversation_id
        string provider
        string provider_call_id
        string status
        string outcome
        string language
        text script_text
        text summary
        int duration_sec
        float cost_inr
        string outcome_write_intent_id
    }
```

### Table notes and invariants

- **`customer_opt_outs`** — Permanent customer-level STOP keyed by `phone_hmac = HMAC-SHA256(normalized_phone, PHONE_HMAC_PEPPER)`. Checked on every outbound opener, AI reply, reminder, manual ops send, voice call, and future-shipment ingestion. Raw phones are not stored here.
- **`shipments`** — One row per `awb`; `ndr_id` unique. Raw phone encrypted in `customer_phone_enc` via `CryptoBox`; `phone_hmac` is the lookup key. `address_json` stores structured address fields; `outreach_status ∈ {pending, sent, suppressed, skipped_eval}`; `tms_tenant_ref` prevents cross-tenant AWB collisions on eval hooks.
- **`conversations`** — One row per channel/customer thread. `state` tracks lifecycle (`open`, `confirming`, `executing`, `resolved`, `escalated`, `opted_out`, `closed_politely`, …); `language ∈ {en, hinglish, hi, ta}`; `collected_json` holds extracted address, pending action, pending re-attempt draft, and guards such as `opt_out_ack_sent`. `tms_api_key_enc` is the per-conversation encrypted TMS key (eval always stores/uses the request's key). `human_takeover` blocks automated sends.
- **`messages`** — Conversation transcript with both original `text` and PII-masked `masked_text`; `sender ∈ {agent, customer, ops, system}`.
- **`timeline_events`** — Audit log per AWB with safe metadata only (e.g., `pincode_serviceability_checked`, `tms_write_reconciled`, `action_blocked_by_brand_config`, `voice_call_triggered`).
- **`pending_writes`** — Durable write-intent ledger. `action_intent_id` is a unique UUID minted per confirmed logical action; `idempotency_key = "ndr-" + action_intent_id` is unique and reused across retries. `status ∈ {pending, succeeded, reconciled, failed_non_retryable, escalated}`. `attempts`, `last_http_status`, `last_error`, and `response_json` support audit/reconciliation.
- **`brand_configs`** — Per-brand profile: `tone`, `allowed_actions_json`, `languages_json`, `escalation_note`; seeded idempotently on startup for the 10 pilot brands.
- **`usage_logs`** — Token/cost ledger for successful Gemini calls: `provider`, `model`, `input_tokens`, `output_tokens`, `cost_inr`. `cost_inr` uses paid-tier reference rates as a conservative upper bound; the live free-tier invoice is ₹0.
- **`voice_calls`** — Unique per AWB (`awb` unique) and per `action_intent_id` / `idempotency_key`, so duplicate triggers return the existing call. `outcome_write_intent_id` links a confirmed voice outcome to the single `pending_writes` row used for TMS write-back.

### Indexes
Composite indexes back the main read paths: `(awb, status)` on `pending_writes`/`voice_calls`, `(awb, created_at)` on `timeline_events`, `(awb, updated_at)` on `conversations`, `(conversation_id, created_at)` on `messages`, plus single-column indexes on queue filters (`brand`, `reason_code`, `status`, `opted_out`, `outreach_status`, `phone_hmac`, `conversation.state/outcome/human_takeover/last_customer_message_at`).

---

## 4. Critical Sequences

### 4.1 Inbound message safety pipeline (chat, eval, and ops share one orchestrator)

```
Customer/Evaluator message
  → re-load Conversation + Shipment + check customer_opt_outs(phone_hmac)
  → explicit STOP? (runs BEFORE closed_politely / takeover / abuse / confirmation / LLM)
      → persist customer_opt_outs, sync TMS /opt-out (idempotent), one ack
  → human_takeover? → store message, no automated AI reply
  → abuse / max-turn / closed states → deterministic close
  → LOCAL structured extraction (address line1/landmark/pincode, language, IST day/slot)
  → persist extracted fields into conversations.collected_json
  → mask PII + allowlisted sanitize_llm_context()
  → Gemini 3.5 Flash-Lite structured JSON (masked context only)
  → deterministic intent resolution + validators
  → reply / confirmation read-back / write executor
  → atomic DB re-check of human_takeover + customer_opt_outs before emitting automated reply
```

- The same `handle_customer_message()` path serves live chat (`/api/chat`), the exact eval hook (`/api/eval`), and ops-driven flows.
- `GeminiClient.classify()` fails closed (`None`) on missing key, timeout, HTTP error, or malformed JSON; deterministic local extraction still handles the turn and no speculative TMS write is made.

### 4.2 Confirmed TMS write: idempotency + lost-response reconciliation

```mermaid
sequenceDiagram
    participant U as Customer/Eval/Ops
    participant O as Orchestrator
    participant DB as PostgreSQL
    participant W as Write Executor
    participant T as TMS Sandbox

    U->>O: Confirmed action (e.g. reattempt date+slot)
    O->>DB: Validate date (IST non-Sunday), brand policy, pincode
    O->>DB: Mint action_intent_id + INSERT pending_writes (pending)
    O->>W: execute_confirmed_action(...)
    loop Up to TMS_WRITE_MAX_RETRIES
        W->>T: POST/PUT write with Idempotency-Key ndr-{action_intent_id}
        alt 2xx success
            T-->>W: 200
            W->>DB: status = succeeded
        else 429 / 5xx / timeout / dropped connection
            T-->>W: ambiguous failure
            W->>T: GET /v1/shipments/{awb} (mandatory reconcile)
            alt TMS state matches intended action
                T-->>W: confirmed state
                W->>DB: status = reconciled
            else still ambiguous
                W->>DB: status = pending or escalated (never replace key/action)
            end
        else 4xx non-retryable
            W->>DB: status = failed_non_retryable
        end
    end
    W->>DB: Update Shipment/Conversation + append timeline_events
    W-->>O: WriteResult (status, verified, action_intent_id)
    O-->>U: Persisted agent reply (never claims success unless verified)
```

- **Idempotency invariant:** the same `Idempotency-Key` is reused across all retries of that `action_intent_id`; a *new* key is minted only for a genuinely new confirmed action. Keys are never derived from a payload hash.
- **Reconciliation invariant:** any ambiguous write failure calls `GET /v1/shipments/{awb}` before marking `succeeded`/`reconciled`; otherwise the write is `escalated`. Stale pending writes are recovered in the background using the stored key, and ops can retry via `POST /api/ops/writes/{action_intent_id}/retry`.
- **Ops structured actions** (`/api/ops/conversations/{id}/actions`) require takeover, explicit confirmation, re-check opt-out/brand policy/pincode, and use the same write executor.

### 4.3 Customer-level permanent STOP

1. `detect_opt_out()` recognizes multilingual STOP phrasing with precedence over abuse/confirmation.
2. `customer_opt_outs` row keyed by `phone_hmac` is inserted (idempotent).
3. TMS `/opt-out` sync is written for the current shipment through the write executor.
4. Exactly one confirmation message is sent (guarded by `opt_out_ack_sent`), and no further automated or ops messages/reminders/voice calls are emitted for that `phone_hmac` across current **and future** shipments.
5. Future shipment ingestion checks `is_customer_opted_out()` and marks `outreach_status = suppressed` / `opted_out = true`.

### 4.4 Human takeover guard

- `POST /api/ops/conversations/{id}/takeover` sets `human_takeover = true`; ops messages are stored with sender `ops` (masked, anti-promise checked).
- Immediately before emitting any automated AI reply or reminder, the orchestrator/`_emit_agent_message` re-checks `human_takeover` and `customer_opt_outs` in the DB atomically; if either changed, no automated message is emitted.

### 4.5 Pincode serviceability (Track C Bonus 1)

- Flag: `ENABLE_PINCODE_SERVICEABILITY` (default `true`).
- Malformed pincode (non-6-digit) → local reject, zero TMS calls.
- Valid 6-digit pincode → `GET /v1/pincodes/{pincode}` via `pincode_service.py`, cached by `(tenant_key_fingerprint, pincode)` for `PINCODE_CACHE_TTL_SECONDS` (default `600s`), respecting the shared 25 rpm limiter.
- Unserviceable → localized proactive rejection in all 4 languages; preserve `line1`/`landmark`; never call `POST /address` until a serviceable pincode is confirmed.
- City mismatch → localized warning appended to confirmation; timeline logs `pincode_serviceability_checked` with safe metadata; fail-open when TMS lookup is transiently unavailable.

### 4.6 Voice fallback (Track C Bonus 3)

- Flag: `ENABLE_VOICE_FALLBACK`; provider `mock` (default) or `twilio`.
- Trigger requires exactly one unanswered chat reminder, no reply after it, not opted out, `human_takeover == false` (DB re-check), and calling window 09:00–20:00 IST (demo override flag exists).
- Persists `voice_calls` with unique `action_intent_id` / `idempotency_key = "voice-{id}"` **before** provider contact; duplicate triggers return existing row.
- `POST /webhooks/voice` accepts JSON or Twilio form payloads, updates status/outcome/cost, and routes confirmed outcomes through the same `pending_writes` + reconciliation pipeline; `"stop calling"` writes permanent `customer_opt_outs`.

---

## 5. Deployment Topology

```mermaid
flowchart LR
    Browser["Browser (incognito/live demo)"] --> Railway["Railway single service<br/>dellivery-ndr-rescue-production.up.railway.app<br/>/ops, /chat/:awb, /api/*, /health"]
    Railway --> PG[("Railway PostgreSQL")]
    Railway --> TMS["TMS Sandbox<br/>CloudFront"]
    Railway --> Gemini["Google AI Studio<br/>gemini-3.5-flash-lite free tier"]
```

- **Frontend:** React/Vite static build (`npm run build:railway`) packaged under `backend/app/static`; FastAPI serves `/assets/*` as immutable hashed files and falls back to `index.html` for `/`, `/ops`, and `/chat/:awb`. `VITE_API_BASE_URL` is empty so browser requests stay on the same Railway origin. CI diffs a fresh `frontend/dist` against `backend/app/static` so the committed bundle cannot drift silently.
- **Backend:** Railway container from `backend/Dockerfile` (root directory `backend/`); runs `alembic upgrade head` then `uvicorn`; `/health` healthcheck; single worker assumption for the in-process per-key rate limiter and scheduler loops (`ENABLE_BACKGROUND_LOOPS=true` in production). API, webhook, docs, and health routes are registered before the SPA catch-all, and unknown `/api/*` or `/webhooks/*` paths still return JSON `404`.
- **Config:** production env on Railway holds `DATABASE_URL`, `PHONE_HMAC_PEPPER`, `DATA_ENCRYPTION_KEY`, `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `CORS_ORIGINS=https://dellivery-ndr-rescue-production.up.railway.app`, `ENABLE_EVAL_HOOKS=true`, `ENABLE_BACKGROUND_LOOPS=true`, `ENABLE_PINCODE_SERVICEABILITY=true`, `ENABLE_VOICE_FALLBACK=true`, `VOICE_PROVIDER=mock`.
- **Legacy split deploy:** `frontend/vercel.json` remains for an optional Vercel static deployment; that mode requires `VITE_API_BASE_URL` pointing at Railway and the Vercel origin added to `CORS_ORIGINS`.

---

## 6. Trade-offs and Rationale

| Decision | Why chosen | Cost / limitation | Revisit trigger |
|---|---|---|---|
| **Built-in web chat (`/chat/:awb`) instead of live Meta WhatsApp Business API** | Allowed customer channel; zero Meta onboarding delay and no paid session fee; full end-to-end demo with real TMS writes | Not a real WhatsApp transport; projected WhatsApp cost is explicitly hypothetical | Real deployment after Meta BSP onboarding |
| **Polling as primary ingestion + deduped webhook** | Sandbox drops webhook events; polling guarantees eventual consistency; `ndr_id` dedupe makes both paths idempotent | Poll interval introduces up to ~60s detection delay; uses TMS rate budget | Webhook reliability SLA / push preview |
| **Local extraction before masking, LLM only for masked intent** | Hard invariant against PII leakage; deterministic address/pincode/date handling is more reliable than free-form model output | More local code paths and explicit clarification turns when a field is missing | No — safety invariant |
| **Deterministic validators around an LLM** | Model can't authorize dates/slots, brand-blocked actions, promises, or unconfirmed writes; fail-closed on missing credentials | Multiple guard layers to maintain | No — safety invariant |
| **Gemini 3.5 Flash-Lite via raw REST + JSON schema** | Free-tier Google AI Studio key; low latency/cost; fixed schema + allowlisted context; key sent in header | Free-tier rate limits; depends on external API | Paid tier / higher volume |
| **`action_intent_id` ledger + mandatory GET reconciliation** | Survives dropped responses without duplicate bookings; auditable status and retries | Extra DB row + GET per ambiguous write; some writes end `escalated` requiring ops | TMS adds first-class idempotency lookup API |
| **Per-key in-process rate limiter** | Simple and exact for the single Railway replica demo; shared across chat/eval/ops/poll/recovery via lifespan-owned `TMSClient` | Not safe across multiple workers/replicas without Redis or sticky routing; documented single-worker assumption | Horizontal scaling |
| **PostgreSQL in production; SQLite in-memory for pytest** | Fast deterministic unit/fault-injection tests; CI also rehearses Alembic on disposable PostgreSQL | Some SQL behavior differs (JSON, locking); covered by CI migration smoke plus Postgres-specific tests | Add more PG concurrency tests |
| **Feature flags for Track C** | Bonus 1/2/3 isolated; `/health` exposes booleans; easy to disable in demo | Extra config surface | Keep for pilot isolation |
| **Mock voice provider, Twilio adapter behind flag** | Deterministic live demo of call trigger/idempotency/webhook/reconciliation/cost without paid telephony or consent | Paid Twilio call is unverified; actual telephony needs consenting number, caller ID, webhook signature checks | Paid Twilio validation with consenting test number |
| **Usage ledger with paid-tier reference rates** | Conservative upper bound on cost; protects the ₹10 rescue ceiling story; free-tier invoice is explicitly stated as ₹0 | Reported LLM cost is not the literal free-tier bill; infra must be configured manually | Billing-tier flag or actual provider cost import |
| **No auth/RBAC, expiring chat links, or webhook signatures in demo** | Time-boxed pilot build prioritized Track A/B/C correctness and live evaluator contract | Public demo surfaces can be accessed by anyone who knows the URL; Phase 7 hardening is explicitly deferred | Before any real customer data or outbound telephony |
| **Single Railway service serves packaged React SPA + API** | One deployable origin, no cross-origin/CORS drift, one URL for `/ops`, `/chat/:awb`, `/api/*`, `/health`; backend root-directory deploy stays unchanged | Built bundle is committed under `backend/app/static` and must be refreshed with `npm run build:railway` (CI enforces parity) | Separate CDN/front-end hosting or root-workspace Docker build |
| **Public ops console with manual actions gated by DB checks** | Lets evaluators inspect live queue/timeline without login; actions still require confirmation, takeover, opt-out/brand/pincode checks and reconciliation | No per-user audit identity; actor recorded generically (`ops`) | Auth/RBAC in Phase 7 |
