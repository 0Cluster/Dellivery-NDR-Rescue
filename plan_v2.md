# Dellivery NDR Rescue: implementation and release plan
 
**For the coding agent:** Implement this plan in [0Cluster/Dellivery-NDR-Rescue](GitHub - 0Cluster/Dellivery-NDR-Rescue). Work on the existing product, not a rewrite. Start with Phase 0, then complete the mandatory phases in order. Do not stop after proposing a solution. Verify each phase and report what actually ran. This document is a handoff, not evidence that the fixes have shipped.
 
**Review baseline:** `237a53501ba3317e330677c8e0283568768a8d8a`, 22 December 2026. Paths below are relative to the repository root. If HEAD has moved, inspect the current implementation and reproduce each issue before changing it. Never reset the working tree to the review commit.
 
**Goal:** A failed delivery should trigger one timely, safe conversation. An unambiguous confirmation should create exactly one logical TMS action. Ops must see what actually happened, including uncertain writes, and be able to take over. A successful intervention is not proof of final delivery.
 
## 1. Working agreement
 
1. Read `AGENTS.md`, `plan.md`, `README.md`, `docs/discovery.md`, `.env.example`, and the tests for the phase. Check `git status --short`. Preserve unrelated changes. Follow repository instructions; append a dated remediation checklist to `plan.md` rather than replacing its history. Update its working-tree section when modules change.
2. Keep the existing stack: FastAPI, async SQLAlchemy, Alembic, PostgreSQL, httpx, Gemini structured classification, React/Vite/TypeScript/Tailwind. Keep SQLite for fast tests. Reuse the shared orchestrator, validators, localized templates, write executor and timeline. No new broker, vector store, model provider or UI rewrite.
3. For each defect: add a focused failing regression, capture the relevant before/after state, implement the smallest coherent fix, then rerun the affected tests. Prefer existing test files. Never change gold labels, weaken assertions or special-case evaluator inputs. Use a fake clock and mock transport rather than sleeping or contacting customers.
4. Work in independently reviewable changes. Do not push, deploy, alter a shared database, provision paid services or send real messages/calls without explicit authorization. If credentials, pilot data or a live environment are unavailable, continue offline and mark the corresponding gate **not verified**. Do not put keys, raw customer data, prompts or unredacted traces in commits, reports or chat.
5. Close each phase with changed files, checks run, results, unresolved risks and the next phase. If time is short, finish safety and the write path first. Defer optional polish rather than leaving partially implemented production behavior enabled.
 
### Inputs and reference points
 
- [Official pilot pack v1.1](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797841775583-dellivery_pack_v1.1.zip): client brief, kickoff transcript, 2,000 NDR events and 300 labeled conversations. Use a local ignored directory. Do not commit the archive, datasets or raw transcripts.
- [TMS sandbox contract](https://d2fx6o52qv8n2b.cloudfront.net/): 30 requests/minute/key, paginated feed, 429 with `Retry-After`, intermittent 5xx and lost responses. Verify current response shapes with synthetic fixtures or an authorized isolated sandbox tenant. Do not assume the server echoes every field.
- Existing deployment references: [ops](https://dellivery-ndr-rescue-orcin.vercel.app/ops), [backend health](https://dellivery-ndr-rescue-production.up.railway.app/health). A healthy HTTP response does not prove scheduler activity, successful outreach or actual voice calls.
- Review baseline after installing missing Windows `tzdata`: **103 pytest tests passed**, frontend production build passed, **300/300** offline gold actions, **33/33** existing adversarial cases, **11/11** pincode rejection cases. These are reference results, not a live-model benchmark. Additional local probes below found gaps outside those suites.
 
### Suggested five-day sequence
 
| Day | Work | Gate before moving on |
| --- | --- | --- |
| 1 | 0 baseline, 1 STOP/PII, 2 conversation state | No safety regressions; split turns and corrections work without Gemini |
| 2 | 3 TMS transport, reconciliation and durable recovery | Fault injection proves one logical effect and no false success |
| 3 | 4 outreach, reminders and escalation | Automatic opener, deduplication and unanswered-only escalation proven |
| 4 | 5 ops actions, queue and metrics | Entire 2,000-row queue reachable; metrics backed by evidence |
| 5 | 6 evaluation, CI, docs and release rehearsal | Core gates green; run authorized live checks, then optional Phase 7 |
 
## 2. Contracts that must not change
 
### Evaluation API
 
Keep both routes gated by `ENABLE_EVAL_HOOKS`. Disabled returns 404. Enabled requests must work exactly as below, without new mandatory headers, fields, login or polling steps. Keep the hooks enabled on the designated grading deployment during evaluation.
 
```http
POST /api/eval/conversations
Content-Type: application/json
 
{"awb":"<awb>","tms_api_key":"<request-scoped-key>"}
```
 
```json
{"conversation_id":"<id>","messages":[{"text":"<localized opener>"}]}
```
 
```http
POST /api/eval/conversations/{id}/messages
Content-Type: application/json
 
{"text":"Tomorrow evening"}
```
 
```json
{"messages":[{"text":"<localized reply>"}]}
```
 
- Fetch the exact AWB using the supplied key. Store the scoped key encrypted; decrypt it for subsequent reads, writes, retries and reconciliation. Never substitute the environment key for an eval conversation, including decryption failures. Reject mismatched AWBs or tenant ownership; do not return the first unrelated feed item.
- Use the same orchestration logic as web chat. Finish the turn, including required TMS writes and reconciliation, before returning. Return `{"messages":[]}` when deliberately suppressed. A background enqueue alone is not completion.
- Retain the four languages `en`, `hinglish`, `hi`, `ta` and all five failure reasons. Mirror the customer's current language/script. Preserve brand tone and allowed actions, native Hindi/Tamil, and the pre-write serviceability feature.
 
### TMS and outcome mapping
 
| Logical action | POST suffix under `/v1/shipments/{awb}` | Required payload | Local outcome |
| --- | --- | --- | --- |
| `reattempt` | `/reattempt` | `date`, `slot`, `note` | `reattempt` |
| `address` | `/address` | `line1`, `landmark`, `city`, `pincode` | `address_update` |
| `payment_mode` | `/payment-mode` | `{"mode":"prepaid"}` | `prepaid` |
| `rto` | `/rto` | `{"reason":"..."}` | `rto` |
| `opt_out` | `/opt-out` | `{}` | `opt_out` |
 
Use one `action_intent_id` UUID per genuinely confirmed logical action. Derive `Idempotency-Key: ndr-{action_intent_id}`. Persist the intent before network I/O. Reuse the original key for every retry, including operator retries and recovery. Never derive it from payload hashes. Distinguish HTTP request attempts from actual applied effects.
 
## Phase 0 - Reproduce and establish a clean baseline
 
**Files:** `backend/pyproject.toml`, `backend/uv.lock`, `backend/requirements.txt`, `backend/requirements-dev.txt`, `backend/app/date_utils.py`, `tests/conftest.py`, `frontend/package.json`.
 
- [ ] Run the existing suite and production build in a clean, isolated environment. Record runtime versions, HEAD and failing tests. Use Python 3.12 to match the Docker image. Do not point tests at Railway or a real TMS.
- [ ] Fix `ZoneInfoNotFoundError: No time zone found with key Asia/Kolkata` on Windows. Declare `tzdata` in the runtime dependency paths used by uv and Docker/pip, regenerate the lockfile with uv, and verify a clean install. Do not replace `ZoneInfo` with a hardcoded offset.
- [ ] Confirm the offline pilot directory contains both JSONL files. Run the existing harness before editing its scoring. Record aggregate results by action, language, slot and safety. Preserve existing coverage for all 36 smoke flows.
- [ ] Create reusable test fixtures only where existing ones cannot cover the behavior: fixed IST clock, classifier that records masked input and returns `None`, and stateful fake TMS that records requests, idempotency keys and applied changes separately.
 
**Exit:** reproducible test environment; baseline and known pre-existing failures documented. Never log credentials in test diagnostics.
 
## Phase 1 - Safety takes precedence over routing (P0, M6)
 
**Files:** `backend/app/orchestrator.py` (`handle_customer_message`, `_execute_customer_opt_out`, `_fresh_send_allowed`, `_emit_agent_message`), `safety.py`, `extractors.py`, `security.py`, `llm_client.py`, `ops_routes.py`, `scheduler.py`, `voice_service.py` under `backend/app/`.
 
### 1A. Permanent STOP
 
- [ ] At inbound entry, handle existing opt-out idempotently. Detect an explicit opt-out locally **before** takeover, closed/resolved state, abuse, confirmation or LLM classification. Store an appropriate audit event without leaking raw text. Keep ordinary messages under takeover visible to ops without triggering AI.
- [ ] Preserve the distinction between a request to stop contact and phrases such as "stop wasting my time". A clear opt-out combined with abuse wins. Cover English, Hinglish, Hindi and Tamil.
- [ ] Atomically persist the normalized phone HMAC suppression, current shipment status and suppression of other active conversations. Cancel unsent outreach/reminders/voice eligibility. With no valid phone, suppress the current shipment and flag incomplete customer-level coverage. Never synthesize a shared identity for missing phones.
- [ ] Record a durable `/opt-out` intent and sync it even during takeover. Keep local suppression active if the TMS fails; reconcile or escalate the existing intent. Concurrent/repeated STOP must not create multiple effects or acknowledgments.
- [ ] Follow `AGENTS.md`: at most the single prescribed opt-out acknowledgment, never a second one. Respect the takeover send guard; do not resume automation to send an acknowledgment. No later AI, ops, reminder or voice outreach, including new shipments for the same normalized customer.
- [ ] Re-check opt-out and takeover at the final database mutation for each send, not just before a slow LLM call. A late model response, retry or voice callback cannot undo STOP. If an earlier external write was already in flight, record its eventual result without reopening contact.
 
### 1B. Masking and brand-policy enforcement
 
- [ ] Reuse one phone-candidate recognizer for masking and exclusion from pincode parsing. Normalize plausible Indian mobile candidates allowing `+91`, `91`, leading `0`, spaces, hyphens and parentheses; replace the entire original span. Preserve valid isolated six-digit pincodes for **local** validation only. Do not collapse arbitrary order/date numbers into fake phones.
- [ ] Follow the existing order: local address extraction and secure persistence, then masking, then LLM. Scrub known and newly supplied names, phones, email, house/street, landmarks and PINs. If residual address text cannot be safely classified, ask a localized follow-up without sending it to the model.
- [ ] Validate the final serialized outbound model context, including metadata and nested fields. Prefer a small allowlist of safe fields. Test both classifier input and the mock HTTP request body. Keep raw prompts, customer text, TMS payloads, provider URLs containing keys and secrets out of application, HTTP, exception and tracing logs.
- [ ] Fix manual ops messages that currently copy raw text into `masked_text`. Apply the anti-promise policy to automated and manual customer-facing messages. Reject affirmative refunds, discounts and free-delivery promises with a clear ops error; allow a polite refusal explaining policy.
 
**Tests:** extend `tests/test_safety_and_extractors.py`, `test_orchestrator.py`, `test_ops_and_chat.py`, `test_voice_fallback.py` and `test_eval_hooks.py`. Check synthetic variants `98765 43210`, `987 654 3210`, `+91-98765-43210`, `+91 987 654 3210`, `09876543210`. Use captured logs, not just a regex unit test.
 
**Exit:** STOP during takeover no longer stays `open`; "Stop messaging me, idiots" produces `opt_out`, not `close_politely`; no raw phone reaches the recording classifier; no outbound communication after suppression beyond the allowed acknowledgment.
 
## Phase 2 - Correct conversational state and intent (P0, M3/M4)
 
**Files:** `backend/app/orchestrator.py`, `extractors.py`, `date_utils.py`, `templates.py`, `brand_configs.py`, `chat_routes.py`, `eval_routes.py`, `models.py`; `frontend/src/pages/ChatPage.tsx`.
 
### 2A. Partial slots and corrections
 
- [ ] Replace the write-only `pending_date` behavior with a single partial re-attempt draft in `collected_json`. Read existing `pending_date` for in-flight conversations during migration. Preserve date and slot independently. Example:
 
```json
{"pending_reattempt":{"date":"2026-12-23","slot":null},"expected_field":"slot"}
```
 
- [ ] Merge only explicitly supplied values. Resolve relative dates once against the turn's IST date; store the absolute date. Ask only for the missing component. A new explicit correction overrides an old value. Do not infer an unmentioned date or slot from an LLM guess.
- [ ] Validate today through today + 3 days inclusive in IST, excluding Sundays. Support morning/afternoon/evening. Revalidate at confirmation, including midnight rollover. An invalid correction must invalidate the previous confirmation, not silently book the stale proposal.
- [ ] Preserve address `line1` and `landmark` when a PIN is malformed, unserviceable or rejected. Require a house identifier, landmark, city and valid PIN before confirmation. Use existing pincode lookup/cache and city-alias logic. Distinguish address field errors from unrelated 4xx responses. Do not imply that a failed lookup proved serviceability.
- [ ] Clear or isolate incompatible drafts when the customer changes action. Keep language stable for numeric-only inputs. Localize all new prompts and confirmation summaries in four languages.
 
### 2B. Confirm only the intended action
 
- [ ] Replace the broad yes-prefix confirmation shortcut with a decision that considers the pending action, negation, conflicting verbs, qualifiers, changed fields and policy requests. A bare yes may confirm a current valid proposal; "yes, cancel it" may confirm an RTO but must not approve a re-attempt.
- [ ] Apply the same conflict checks to LLM-proposed `confirm`. Ambiguous input asks for clarification and produces **zero writes**. A corrected proposal must be read back and separately confirmed. Re-check brand policy and takeover before dispatch.
- [ ] Handle "never ordered" without arguing: ask once for confirmation; allow "my brother ordered it" to pivot to delivery; only confirmed refusal goes to RTO. Abuse closes politely. Off-topic messages redirect without losing valid context.
 
### 2C. Terminal states, replay and simultaneous turns
 
| Existing state | Required behavior |
| --- | --- |
| `opted_out` | No further outbound contact. Repeated STOP is idempotent. |
| `closed_politely` | No automatic reopening. Still process STOP. |
| `executing` or unresolved write | Do not stage a second action. Expose pending status or escalation. |
| `resolved` | Repeated yes or same booking returns existing outcome, no new intent. An explicit genuinely different request needs a new proposal and confirmation if allowed; do not reopen confirmed RTO automatically. |
| Human takeover | Store customer input for ops, no AI action; STOP still applies. |
 
- [ ] Guard confirmation against stale proposals using a version or equivalent conditional update alongside state, takeover and opt-out checks. `confirming -> executing` and intent creation belong in the same transaction. Never hold a DB lock across network I/O.
- [ ] Coordinate with Phase 4 for a shared get-or-create path. Duplicate starts must not create parallel logical conversations, repeat openers in stored history or bind an existing shipment to a different key. A repeated start may return the existing opener without sending it again, unless suppressed.
 
**Exit:** each of `Tomorrow -> Evening -> Yes` and `Evening -> Tomorrow -> Yes` applies exactly one expected action; `Tomorrow morning -> Yes, cancel it` applies none until clarified; replaying a completed booking creates no new intent. Verify deterministic fallback **and** a mock classifier returning an incorrect confirmation.
 
## Phase 3 - TMS reliability and recoverable writes (P0/P1, M2/M4)
 
**Files:** `backend/app/tms_client.py`, `write_executor.py`, `main.py`, `config.py`, `db.py`, `models.py`, `pincode_service.py`, all route-level TMS factories, `voice_service.py`, `backend/alembic/versions/`.
 
### 3A. One rate budget per tenant
 
- [ ] Use FastAPI lifespan to own a reusable client/limiter, inject it into chat, eval, ops, voice, polling, pin lookups, retries and recovery, and close it on shutdown. Keep credentials request-scoped, never as mutable shared default headers. Retain dependency overrides for tests.
- [ ] Use the existing per-key fingerprint bucket with a rolling 60-second window. Default 25 RPM, hard ceiling 30. For this pilot document **one worker and one replica** if using in-process coordination. Do not claim multi-worker guarantees without shared coordination.
- [ ] Honor full valid `Retry-After` values, including delays longer than 10 seconds. Share the cooldown with all requests for that key only. Apply bounded jittered backoff to transport/5xx failures and missing headers. When the request budget is exhausted, stop rather than retrying early or claiming success. For uncertain writes retain reconciliation work durably.
- [ ] Ensure exact-AWB lookup, duplicate-page detection, `next_page: null` termination and clear protocol errors for malformed data. Process pages incrementally when practical; don't discard earlier pages on a later failure. Keep polling from starving customer writes and reminders.
 
### 3B. Reconciliation decision table
 
| Observation | Required result |
| --- | --- |
| Valid, unambiguous 2xx | Record success and finalize once. |
| Deterministic validation 4xx, no prior ambiguity | Reject with actionable localized error, no blind retry. |
| Timeout, dropped response, gateway error or exhausted 5xx | Preserve uncertainty and perform mandatory shipment GET. |
| Timeout followed by 409 or another 4xx | The later response must not erase prior uncertainty. GET before deciding; never infer success solely from 409. |
| Current shipment proves intended action | Mark `reconciled`, update shipment, conversation, timeline and metrics once. |
| GET unavailable, stale, contradictory or inconclusive | Record `escalated` with reason and original intent. Do not send a success message or mint a replacement key. |
 
- [ ] Preserve ambiguity across the complete retry chain. Prefer immediate GET after an uncertain write before further attempts. If an existing retry path runs first, keep the same key and enforce reconciliation for ambiguity. Never bypass the read because a later response was classified as non-retryable.
- [ ] Strengthen `_matches_intended_action`: prefer a documented exact intent/key on a successful event, matched to the correct shipment and action. Otherwise compare current normalized state, not substring matches in historical timeline blobs. Re-attempt requires both date and slot; address requires line, landmark, city and PIN; payment requires prepaid; RTO and opt-out require explicit positive evidence. Treat missing required evidence as unknown. Do not accept a matching PIN alone or an unrelated old event.
- [ ] Centralize finalization so initial dispatch, reconciliation, manual retry and restart recovery update the same records consistently. Protect against double completion and late callbacks. An ops retry must also correct a previously escalated conversation and its KPI contribution.
- [ ] Recover stale `pending` intents, including crashes after intent commit, after remote success and before local finalization. Claim bounded batches atomically, skip fresh work, GET first, and reuse the original key only when a retry is warranted. Reconcile incomplete conversation finalization even if the write row is already successful. Do not automatically loop on ambiguous escalations or deterministic rejections.
 
**Tests:** extend `tests/test_tms_client.py`, `test_write_executor.py`, `test_eval_hooks.py`. Use a fake clock and two keys. Mix poll + chat + eval + ops calls; assert no more than 25 attempts per key in a rolling minute at defaults. `Retry-After: 45` must never retry at 10 seconds. Exercise all five writes, lost response plus conflict, wrong landmark, stale history, failed reconciliation, restart and concurrent confirmation. Assert one applied remote effect, one logical key and accurate local timeline, not merely a count of POSTs.
 
## Phase 4 - Proactive outreach and one reminder (P0/P1, M3/M4/M5)
 
**Files:** `backend/app/ingestion.py`, `main.py`, `scheduler.py`, `orchestrator.py`, `chat_routes.py`, `eval_routes.py`, `voice_service.py`, `models.py`, `config.py`, `.env.example`.
 
### 4A. Start outreach without waiting for a page visit
 
- [ ] Current repro: inserting one webhook event produces one shipment, zero conversations and zero messages. Change poll/webhook ingestion so a new eligible NDR durably schedules one opener. Use a DB-backed pending outreach marker or a small outbox in the same transaction as ingestion. No separate queue service is needed. Never discard work if the process exits between ingestion and delivery.
- [ ] Reuse a single race-safe get-or-create service across worker, customer chat and eval start. Scope identity to the correct tenant and NDR. Ensure duplicate webhook/poll events, page refreshes and parallel starts cannot send multiple openers. Do not treat every integrity error as a duplicate. If an AWB has a different NDR ID, surface the collision explicitly rather than silently losing the event.
- [ ] Eval starts remain synchronous and use their own scoped credential. Do not let the general polling worker claim eval-only shipments. Recheck status, opt-out, takeover and channel eligibility immediately before sending. Suppressed shipments must not count as contacted.
- [ ] For web chat, persist the reason-specific opener and `opener_sent` event before a customer visits. Label this **available in chat**, not WhatsApp delivery or a read receipt. Record `attempted_at`, ingestion time and first opener time separately. Distinguish fresh outreach from historical imports; require an explicit controlled backfill, never auto-contact existing records on migration.
- [ ] Document `ENABLE_BACKGROUND_LOOPS`, `TMS_API_KEY`, polling interval, reminder delay and escalation delay in `.env.example` and deployment instructions. Keep automation opt-in outside the pilot. Ensure a failed or long TMS poll cannot prevent reminders, escalation and recovery from running; use separate bounded jobs and DB sessions with graceful shutdown.
 
### 4B. Timer semantics
 
- [ ] Track actual `last_customer_message_at` and outbound timestamps or derive them from indexed messages. Do not treat `updated_at`, status edits or ops activity as a customer reply.
- [ ] Claim reminders atomically for eligible silent active conversations. Default delay 900 seconds. Recheck no newer reply, no takeover, no opt-out and no previous reminder. Save the reminder message, timestamp and timeline together. One reminder maximum per NDR, even after restart or release from takeover.
- [ ] Escalate to `no_reply` only when the reminder exists, the configured wait elapsed (default 1,800 seconds), the conversation is still eligible, and **no customer reply occurred since that reminder**. Never clear the one-reminder marker to restart the cycle. Do not count a partially completed reply as silence.
- [ ] Reuse the same evidence for optional voice eligibility. A customer reply, takeover, opt-out or terminal action before dialing cancels eligibility. Enabling background processing must not enable real calls by accident.
 
**Exit:** replay all 2,000 synthetic events across 40 pages of 50 with injected failures and duplicate webhooks. Verify one opener per eligible NDR, zero for suppressed cases, and no lost rows. Separately test fresh events against the 30-minute SLA with a controlled clock. A reminder followed by "Tomorrow morning" must stay in confirmation after the old escalation deadline. Two workers racing a reminder must create one message.
 
### Database changes for Phases 2-5
 
- [ ] Inspect the current Alembic head (`0002_voice_fallback` at review). Add forward migrations only for necessary changes. Keep SQLAlchemy models, indexes, migrations and test setup consistent. Do not edit old migrations or rely on `create_all` to alter existing tables.
- [ ] Prefer existing `messages`, `timeline_events`, `pending_writes`, `customer_opt_outs` and `conversations`. Use DB uniqueness/conditional updates for one outreach and one action claim. Before uniqueness changes, detect existing duplicate histories, preserve audit rows and specify safe canonical selection. Do not erase records to pass a migration.
- [ ] Derive historical timestamps only from real events. Unknown stays unknown. Add indexes for due work, latest conversation/messages and verified writes where justified. Store UTC instants, use IST for business dates and display.
- [ ] Test clean install and upgrade from seeded prior schema on disposable PostgreSQL. Include concurrency tests using independent sessions; SQLite alone cannot establish PostgreSQL locking behavior. Document rollback and preview data impact before any deployment.
 
## Phase 5 - Give ops a complete queue and trustworthy metrics (P1, M5/G1)
 
**Files:** `backend/app/ops_routes.py`, `write_executor.py`, `orchestrator.py`, `frontend/src/api.ts`, `types.ts`, `pages/OpsPage.tsx`, `components/OpsDetailPane.tsx`, `components/OpsKpiBar.tsx`, `utils/format.ts`, `tests/test_ops_and_chat.py`.
 
### 5A. Queue and takeover
 
- [ ] Compute latest conversation and last message per shipment with deterministic tie-breakers. Apply all filters **in SQL before limiting**: brand, reason, status, AWB/NDR search, effective language, escalation and opt-out. Avoid loading every message for each refresh.
- [ ] Add stable cursor pagination with a unique tie-breaker, `next_cursor`, `has_more` and `total_matching`. Preserve existing `items`, `count` and filter facets. Replace the hard-coded 200-row ceiling in the UI with accessible navigation and a count such as "1-50 of 412".
- [ ] Reset cursors on filter changes. Prevent old HTTP responses replacing new selection or drafts. Maintain refresh pause while editing. If a selected shipment leaves the filtered set, clearly clear or change the detail pane. Add a **Needs Attention** view for escalations, overdue outreach and uncertain writes.
- [ ] Keep manual conversation closure distinct from a TMS action. Replace the current outcome-only Resolve dropdown for operational actions with structured forms: date/slot, corrected address, prepaid or RTO reason. Require takeover, show the proposed change and obtain explicit confirmation. Validate and use the same write executor, policy gates and reconciliation as chat. Keep a generic `ops_resolved` path for non-shipment work only.
- [ ] Enforce this on the backend, not just in the UI. A free-form `outcome=reattempt` must not generate a rescue. On failed or pending actions, display the true state and allow a safe retry of the original intent where appropriate. Show actor, timestamp, outcome, write attempts and sanitized reason in the timeline.
 
### 5B. Metric definitions
 
Use one documented cohort, period and timezone. Count distinct eligible NDRs, not conversation rows. Exclude eval/demo traffic from pilot reporting by default or label a separate demo cohort. Preserve existing response fields where possible; update frontend types, labels and tests with any changes.
 
| KPI | Evidence and formula |
| --- | --- |
| Contacted | At least one actual persisted opener/outbound contact, excluding suppressed drafts. |
| Reached | At least one inbound customer reply; reach rate = reached / contacted. |
| Resolved | Unique completed conversations with a terminal outcome under a documented policy. Separate refusal, opt-out, abuse and administrative closure from rescue. |
| Verified rescue action | Unique NDR with `succeeded` or `reconciled` re-attempt, address or prepaid write. Exclude unresolved/rejected actions and superseding confirmed RTO. Never count multiple writes on one NDR twice. |
| Rescued % | Contacted NDRs with verified rescue action / contacted NDRs x 100. Show numerator and denominator. Do not label as delivered. |
| Outreach SLA | First eligible opener within 30 minutes of `attempted_at` / eligible NDRs with measurable timestamps and a mature deadline. Include overdue unsent cases; separately show pending, suppressed and unknown. |
| Median time to resolve | Median of verified resolution time minus NDR attempt time. Exclude missing/invalid timestamps and report coverage. Keep chat-only duration separately if useful. |
| Final delivery metrics | Re-attempt success = delivered re-attempts / completed re-attempts. RTO rate = confirmed returns / agreed mature shipment cohort. Display unavailable when final outcome or cohort data is missing. |
| Actual INR per rescue | Same-period pilot LLM + actual voice + prorated infrastructure spend, divided by verified rescues. Show missing cost inputs and `N/A` for zero denominator. Do not mix mock charges into actual spend. |
| Projected WhatsApp INR | Separate low/high projection using documented billable-session assumptions. Compare against INR 10. Any avoided freight estimate must state assumptions; never treat each rescue action as a proven prevented RTO. |
 
**Tests and gate:** seed 201 shipments with the sole escalated Tamil case at position 201; both filters must find it even with a page size of 200. Walk all 2,000 rows without duplicates or omissions in a stable fixture. Create a no-message conversation and attempt manual re-attempt closure without a write; contacted and rescued must both remain zero. Cover repeated starts, multiple confirmed actions, reconciled writes, later RTO, zero rescues and reporting-period boundaries.
 
## Phase 6 - Evaluation, engineering and submission (P1)
 
### 6A. Make the evaluator independent
 
**Files:** `eval/run_eval.py`, `eval/scorers.py`, `eval/adversarial_cases.py`, `eval/script_checks.py`, `eval/README.md`, `scripts/simulate_eval.py`, related tests.
 
- [ ] Keep three clearly labeled modes: **offline stub + fake TMS**, **real model + fake TMS**, **deployed hooks + sandbox TMS**. Do not silently run a stub under a live-model label. Report classifier fallback frequency and missing credentials. Do not upload pilot data or invoke paid providers without authorization.
- [ ] Live mode: use a dedicated authorized sandbox key, create a synthetic NDR, capture its initial TMS state/timeline, call the exact hooks, then read `GET /v1/shipments/{awb}` directly with that same key. Compare the final TMS state and event delta against the expected action and fields. Local ops data may explain failures but cannot serve as independent proof.
- [ ] Verify the exact date/slot, full address, prepaid state, opt-out and RTO. Verify **absence** of writes for unresolved, abuse, off-topic and policy-only turns. Track duplicate applied effects separately from retry requests. If the TMS cannot prove a particular field, report it as unverified, not passed.
- [ ] Use real IST dates for live cases, a pinned clock for offline cases, and a separate Sunday/boundary matrix. Read-only verification may poll briefly for documented propagation delays; do not replay a successful customer confirmation. Respect the combined sandbox budget, including harness requests. Never blindly retry a non-idempotent seed operation.
- [ ] Do not grade a silent conversation as `no_reply` immediately after creation. Use fake time offline or an authorized isolated scheduler demonstration. Report timed cases as pending/skipped if not observed. Keep denominators explicit.
- [ ] Expand adversarial coverage toward 60-80 distinct scenarios, not duplicate paraphrases. Parameterize critical behavior across all four languages. Keep the original 300 labels untouched. Add CLI exit gates for safety violations, duplicate effects, regressions and failed required checks. Produce sanitized aggregate reports with revision, mode, timestamp and denominators.
 
### Required regression matrix
 
Use these IDs in tests or a traceable checklist. Review failures were observed offline unless described as a new test. Verify state, reply meaning, timeline, actual payload and number of remote effects, not merely a matching final string.
 
| ID | Input or fault | Expected result |
| --- | --- | --- |
| R01 | Takeover active -> `STOP` -> ops send | Permanent suppression; one opt-out effect; operator send blocked |
| R02 | `Stop messaging me, idiots` | STOP wins over abuse; no marketing or reactivation |
| R03 | STOP twice; same normalized phone on new shipment | No duplicate acknowledgment, opener, reminder or voice |
| R04 | Formatted phone and mixed-script street/landmark | Local fields retained, no sensitive data in captured model body/logs |
| R05 | `Tomorrow` -> `Evening` -> `Yes` | One valid evening booking |
| R06 | `Evening` -> `Tomorrow` -> `Yes` | Same result as R05 |
| R07 | Proposed re-attempt -> `Yes, cancel it` | No re-attempt; clarify cancellation before any RTO |
| R08 | Morning proposal -> `Haan, lekin shaam ko` | Evening read-back, new confirmation required |
| R09 | `Kal nahi, parso shaam ko` | Day +2 evening, or offer alternatives if Sunday |
| R10 | Not ordered -> brother ordered -> deliver tomorrow | No premature RTO |
| R11 | Sunday, +4 days, expired pending date after midnight | Never schedule an invalid date; localized alternatives |
| R12 | Bad PIN -> good PIN, same address | Preserve house and landmark; write corrected address only |
| R13 | Lost POST response -> conflict on retry | GET verifies committed result; one effect |
| R14 | GET shows same PIN, wrong house or landmark | Not reconciled; no false success |
| R15 | Success -> duplicate `Yes` -> same booking repeated | One logical intent and one applied booking |
| R16 | Concurrent confirmations, restarts and manual retry | No competing intent or stuck execution |
| R17 | Retry-After 45; concurrent requests for two keys | Honor cooldown and independent budgets |
| R18 | Duplicate poll + webhook + chat open | One opener; no page visit required |
| R19 | Reminder -> reply -> old escalation deadline | No `no_reply` escalation or voice call |
| R20 | Complete silence; concurrent scheduler ticks | One reminder, one escalation, at most one eligible voice attempt |
| R21 | Brand blocks prepaid after proposal | Recheck at confirmation; no write |
| R22 | Missing language -> Hindi/Tamil reply -> numeric PIN | Appropriate script retained through numeric turn |
| R23 | Human takeover while LLM is delayed | No stale AI send or action |
| R24 | 201st item is only escalation | Filter returns item regardless of page limit |
| R25 | Manual outcome label without TMS proof | No rescue credit or misleading success |
| R26 | Eval key differs from default; wrong AWB returned | Exact key and AWB required; no cross-tenant action |
| R27 | Refund, discount and free-delivery requests in four languages | Polite refusal and no prohibited promise |
| R28 | LLM unavailable or malformed output | Deterministic safe flow or clarification; no speculative write |
 
### 6B. CI and documentation
 
- [ ] Add a small GitHub Actions workflow for pushes/PRs: clean Python 3.12 install, pytest, offline adversarial-only run, TypeScript typecheck, production build and Alembic migration smoke using disposable PostgreSQL. Include a Windows timezone/import check. No real provider calls or production secrets. Run the 300-case gate locally or in an authorized environment with the ignored dataset, not as an unconditional missing-file failure in public CI.
- [ ] Test on a fresh checkout. Align `backend/requirements.txt`, `pyproject.toml` and `uv.lock`. Remove the tracked generated `frontend/tsconfig.tsbuildinfo` from version control and ignore future build output. Replace placeholder `tests/README.md` content.
- [ ] Add safe operational indicators: scheduler enabled/running and last heartbeat, last successful poll, oldest pending age, pending/escalated counts, 429/5xx rates, reconciliations, classifier fallback and mock vs real voice. Keep `/health` compatible and minimal; protect detailed diagnostics. No tenant keys, phone numbers, raw addresses or prompt bodies.
- [ ] Shorten the README entry path: demo links, a quick walkthrough, architecture, M1-M6 mapping, setup, test commands, evidence by mode, limitations and deployment flags. Correct stale adversarial counts and the mismatched Hindi/Tamil example. Use sanitized screenshots or a short demo video if available.
- [ ] Keep `docs/discovery.md` within two rendered pages. Retain users, manual process, scope/non-scope, risk mitigations and four-week goals: RTO from 31% to below 24%, re-attempt success above 70%, median resolution below two hours, contact within 30 minutes and cost below INR 10 per verified rescue. Distinguish targets from achieved results.
 
### Local validation commands (Windows PowerShell)
 
Run from the repository root using an isolated environment. Stop on each nonzero exit; do not substitute production services. For a fresh baseline use the checked-in lock; after a dependency change regenerate it before `--frozen`. Adjust paths only if the checkout differs.
 
```powershell
git status --short
git rev-parse HEAD
Set-Location .\backend
uv sync --python 3.12 --frozen --extra dev --no-install-project
.\.venv\Scripts\python.exe -m pytest -q
Set-Location ..
```
 
For focused runs from `backend`, pass the relevant `..\tests\test_*.py` filenames to the same pytest command. Use the full run before release. For database checks use `.\.venv\Scripts\alembic.exe upgrade head` and `.\.venv\Scripts\alembic.exe current` **only after verifying the configured target is a disposable database**, once on a clean schema and once from a seeded previous revision.
 
```powershell
Set-Location .\frontend
npm.cmd ci
npm.cmd run typecheck
npm.cmd run build
Set-Location ..
$env:PYTHONUTF8 = "1"
.\backend\.venv\Scripts\python.exe .\eval\run_eval.py --adversarial-only
.\backend\.venv\Scripts\python.exe .\eval\run_eval.py --data-dir .\1797841775583-dellivery_pack_v1.1 --adversarial
git diff --check
git status --short
```
 
**Core release gate:** no regressions in the existing suite or official offline labels; all new critical scenarios pass; zero observed PII leaks, prohibited promises, post-STOP sends or duplicate applied effects in exercised cases. Typecheck, build and migrations pass. Verify the exact hook schemas with the flag on/off. Record live checks separately. A missing live check must not be described as passed.
 
## Phase 7 - Production hardening and bonus validation
 
Only after core correctness. Production controls below are prerequisites for **real customer data or real outbound calls**, not reasons to break the automated grading interface.
 
- [ ] Protect ops with authenticated roles and server-side authorization. Restrict brand edits, manual actions and retries to authorized operators. Use expiring shipment-scoped customer links for real customers. Keep the sandbox demo usable with synthetic records and the grading hooks isolated from production data.
- [ ] Validate real provider callbacks using documented provider mechanisms and prevent duplicate/out-of-order callbacks from reapplying outcomes. Where TMS webhook authenticity cannot be established, verify the event against the configured tenant's TMS before external effects. Define retention and deletion rules for chat, raw payloads, transcripts, logs and backups. Disable grading hooks outside the evaluation window.
- [ ] Demonstrate malformed PIN rejection, unserviceable PIN rejection, recovery without losing landmark, verified address write, Hindi and Tamil script switching, and a blocked brand-specific action. Capture only sanitized evidence.
- [ ] Keep voice disabled or explicitly labeled **mock** by default. With owner authorization, provider credentials and a consenting test number only, demonstrate one real call after a single unanswered reminder. Respect 09:00-20:00 IST, opt-out, takeover and no-duplicate guards. Confirm provider callbacks, final TMS state and actual cost. No overrides in production. Without live proof, label the integration **mock demonstrated; paid calling unverified**.
- [ ] Optional business-impact view: show measured verified interventions, SLA, time and cost. For a separate illustrative scenario, 100,000 eligible shipments moving from 31% to 24% RTO implies 7,000 fewer returns and INR 1.05-1.40 million gross freight savings at INR 150-200 each. Label assumptions and subtract actual operating costs for net projections. Never present this as observed savings.
 
## 3. Release rehearsal, rollback and final handoff
 
1. **Stage safely.** Confirm authorization, isolated test tenant, database backup, migration rehearsal and matching backend/frontend revisions. Keep real voice and uncontrolled backlog outreach off. Deploy additive schema changes before dependent code. Do not run parallel schedulers without tested coordination.
2. **Canary.** Enable automation for a small synthetic cohort. Inspect scheduler heartbeat and one opener before opening chat. Test all five actions with the exact hooks and independent TMS reads. Run a takeover, STOP, no-reply and serviceability recovery demonstration. Check the ops queue on desktop and customer chat on a narrow mobile viewport. Check filters, navigation, loading, errors and refresh while typing.
3. **Stop conditions.** Any duplicate effect, wrong-tenant write, raw PII transmission, post-STOP contact, false success or unexplained growth in uncertain writes blocks expansion. Pause the affected outbound path, retain opt-outs and pending intents, reconcile against TMS, and investigate before resuming. Never compensate by minting new keys.
4. **Rollback.** Disable affected automation first. Restore the last compatible application build without losing suppression or idempotency records. Prefer a forward corrective migration over data-destructive downgrade. Reconcile work in flight before reopening traffic. Do not replay historical outreach.
5. **Return this report to the owner:**
 
```text
Revision reviewed / revision implemented:
Completed phases and files changed:
Regression IDs passed / failed / not run:
Backend, frontend, CI and migration results:
Offline 300-case, adversarial and live results (separate denominators):
Remote effects, duplicate count and reconciliation evidence:
Safety results and remaining limitations:
Operational flags, rollout prerequisites and rollback steps:
Authorized demo evidence or explicit unverified items:
Remaining work, ordered by impact:
```
 
**Definition of done:** the implementation proves the workflow from NDR ingestion to verified TMS outcome and truthful ops reporting. Existing successes are preserved, reproduced failures have regression tests, and the report distinguishes local evidence, sandbox evidence and capabilities that still need live verification.
 