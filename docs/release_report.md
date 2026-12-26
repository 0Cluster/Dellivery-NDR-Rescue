# Remediation Release Report (Phase 6 Handoff)

## Revisions

- **Baseline reviewed:** `237a53501ba3317e330677c8e0283568768a8d8a`
- **Implemented remediation:** Phases 0–6 on `main`, latest feature commit `5d3b881` plus Phase 6 handoff commit `c5329fe` (CI green on both).
- **Final real-sandbox remediation (2026-12-24):** commits `a2b77b0` and `3870d67` on public `main`; CI run `51553681447` green; deployed live subset `9/9` actions and `9/9` independent TMS verification (details below).
- **Single-origin Railway UI+API deployment (2026-12-26):** commits `725d5d8` and `c2c3ad0` on public `main`; CI run `51927998065` green; Railway deployment `8859534679` success; `/`, `/ops`, `/chat/:awb`, hashed assets, `/health`, `/api/ops/*`, `/docs` verified on a single Railway domain; backend suite `153 passed`.
- **Dataset:** original 300-conversation gold pack under `1797841775583-dellivery_pack_v1.1/` was not modified or committed.

## Completed phases and files changed

| Phase | Outcome | Key files |
|---|---|---|
| 0 | Baseline, Windows timezone dependency, shared test fixtures | `backend/pyproject.toml`, `backend/requirements*.txt`, `backend/uv.lock`, `tests/conftest.py` |
| 1 | Safety precedence, STOP permanence, PII allowlist/sanitization | `backend/app/orchestrator.py`, `safety.py`, `extractors.py`, `llm_client.py`, `security.py`, `ops_routes.py` |
| 2 | Conversation state, partial re-attempt draft, confirmation/slot validation | `backend/app/orchestrator.py`, `date_utils.py`, `templates.py`, `tests/test_orchestrator.py` |
| 3 | Shared TMS client/rate limiter, Retry-After, strict reconciliation, recovery | `backend/app/tms_client.py`, `write_executor.py`, `main.py`, `tests/test_tms_client.py`, `tests/test_write_executor.py` |
| 4 | Forward migration, race-safe conversation creation, bounded loops, timer semantics | `backend/alembic/versions/0003_remediation_fields.py`, `models.py`, `ingestion.py`, `scheduler.py`, `main.py` |
| 5 | SQL filters/cursor pagination, verified-rescue metrics, structured Ops TMS actions | `backend/app/ops_routes.py`, `frontend/src/components/OpsDetailPane.tsx`, `frontend/src/pages/OpsPage.tsx`, `frontend/src/api.ts`, `frontend/src/types.ts`, `tests/test_ops_and_chat.py` |
| 6 | Eval modes/gates, 77-case adversarial matrix, sanitized reports, independent live TMS verification, CI, docs | `eval/adversarial_cases.py`, `eval/run_eval.py`, `eval/scorers.py`, `tests/test_eval_gates.py`, `.github/workflows/ci.yml`, `eval/README.md`, `README.md`, `plan.md` |
| Final (2026-12-24) | Real-sandbox reconciliation shapes (`next_attempt`, `PREPAID_PENDING`), live feed mapping (`/v1/ndr` + `Retry-After` pagination), `--ids`, tenant binding/409 guards, persisted `no_promise`/`redirect` outcomes | `backend/app/write_executor.py`, `backend/app/eval_routes.py`, `backend/app/orchestrator.py`, `eval/run_eval.py`, `tests/test_write_executor.py`, `tests/test_eval_hooks.py`, `tests/test_eval_gates.py`, `tests/test_orchestrator.py`, `README.md`, `plan.md` |

Bonus Track C features (pincode serviceability, native HI/TA script mirroring, voice fallback behind `ENABLE_VOICE_FALLBACK`) remain isolated behind their existing flags and feature booleans in `/health`.

## Required regression matrix (R01–R28)

All IDs were exercised offline in the final suite (`148 passed`), except where noted.

| ID | Status | Evidence / note |
|---|---|---|
| R01 | Passed | `test_r01_stop_during_human_takeover_...` |
| R02 | Passed | `test_r02_stop_combined_with_abuse_...` |
| R03 | Passed | repeated STOP + future-shipment suppression (`test_customer_level_stop_...`, `test_r01_...`), voice opt-out test; no multi-process scheduler load test |
| R04 | Passed | `test_address_extraction_runs_before_masking_...`, phone variant parametrization, Gemini allowlist test |
| R05 / R06 | Passed | `test_r05_r06_split_reattempt_turns_...` |
| R07 / R08 | Passed | `test_r07_r08_conflicting_yes_and_slot_correction_...` |
| R09 | Passed | `test_r09_r11_r15_...` plus adversarial `Kal nahi, parso shaam ko` |
| R10 | Passed | `test_rto_pivot_to_reattempt_when_brother_ordered` + adversarial 4-language brother pivot |
| R11 | Passed | `test_r09_r11_r15_...`, Sunday/out-of-window adversarial matrix |
| R12 | Passed | `test_smoke_address_update_with_invalid_pincode_recovery` (4 languages), pincode serviceability recovery tests, adversarial malformed/unserviceable matrix |
| R13 | Passed | `test_dropped_response_reuses_key_reconciles_and_writes_once`, `test_r13_timeout_followed_by_409_...` |
| R14 | Passed | `test_r14_address_reconciliation_rejects_same_pincode_wrong_landmark` |
| R15 | Passed | `test_r09_r11_r15_...`, adversarial duplicate confirmation (`duplicate_effects=0`) |
| R16 | Passed | `test_r16_ops_retry_finalizes...`, `test_atomic_conversation_state_guard...` |
| R17 | Passed | `test_r17_retry_after_45_honored_and_shared_across_requests`, per-key limiter test |
| R18 | Passed | `test_r18_proactive_opener_and_awb_collision_detection` |
| R19 | Passed | `test_r19_reply_after_reminder_prevents_no_reply_escalation` |
| R20 | Passed | `test_reminder_scheduler_sends_once_then_escalates`, smoke no-reply matrix, voice background batch; atomic claim covered, multi-worker concurrency not load-tested |
| R21 | Passed | `test_confirmation_time_brand_recheck_blocks_newly_disabled_action` |
| R22 | Passed | `test_r22_numeric_pincode_preserves_hindi_and_tamil_language` |
| R23 | Passed | `test_human_takeover_mid_flight_suppresses_ai_reply` |
| R24 | Passed | `test_r24_sql_filters_and_cursor_pagination_find_item_201` |
| R25 | Passed | `test_r25_manual_outcome_without_tms_write_rejected_and_metrics_stay_zero` |
| R26 | Passed | `test_r26_get_ndr_by_awb_never_returns_mismatched_awb`, eval hook scoped-key contract test |
| R27 | Passed | anti-promise guard tests, smoke no-promise matrix (4 languages), adversarial refund/discount/free-delivery matrix (4 languages) |
| R28 | Passed | `test_r28_llm_unavailable_falls_back_without_speculative_write`, `test_gemini_client_malformed_or_failed_response_returns_none` |

## Backend, frontend, CI and migration results

- **Backend pytest:** **148 passed** in local offline SQLite/MockTransport suite after final remediation (Python 3.14 local venv; CI uses Python 3.12). The earlier Phase 6 handoff baseline was `137 passed`.
- **Frontend:** `npm run typecheck` and `npm run build` passed; production bundle rebuilt (`assets/index-oDLhaWj5.js`).
- **CI:** GitHub Actions run `51100047317` passed for `5d3b881`, run `51102374498` passed for Phase 6 handoff commit `c5329fe`, run `51552684124` passed for `a2b77b0`, and run `51553681447` passed for `3870d67` (pytest, offline adversarial gate, disposable PostgreSQL Alembic `upgrade head`/`current`, Windows `Asia/Kolkata` check, frontend typecheck/build).
- **Migrations:** CI disposable PostgreSQL rehearsal passed on `0001→0003`; no destructive downgrade was attempted.

## Offline and live results (separate denominators)

| Mode | Scope | Result |
|---|---|---|
| `offline_stub_fake_tms` | Original 300 gold rows | **300/300** action accuracy; language match 300/300; script mirror 300/300; `must_reject_pincode` 11/11; safety 0/0/0; duplicate effects 0 |
| `offline_stub_fake_tms` | Adversarial matrix | **77/77** distinct cases across all 4 languages; safety 0/0/0; duplicate effects 0 |
| `real_model_fake_tms` | Live masked-context Gemini eval | **Not run** (no authorized paid Gemini credential used for a full run); missing credentials now warn, mark `classifier.missing_credentials=true`, and fail closed. Earlier 17 HI/TA transcripts were generated in a prior authorized sandbox call and reviewed in `eval/transcripts_review.md`. |
| `deployed_hooks_sandbox_tms` | Deployed `/api/eval/*` + fresh TMS tenant | **Passed on final deployment `3870d67` (2026-12-24):** `eval/run_eval.py --live --ids CONV002,CONV126,CONV011,CONV004,CONV185,CONV003,CONV010,CONV050,CONV204` on fresh tenant `live-eval-subset-9c-2026-12-24` covering all 9 actions and all 4 languages → **9/9 gold actions matched**, **9/9 independently TMS-verified** from before/after `GET /v1/shipments/{awb}`, **0 duplicate effects**, `no_reply` zero-write `scheduler_pending`. Earlier `scripts/simulate_eval.py` / fresh-tenant probes also passed 5 live flows incl. missing-phone STOP. Full 300-row live run not executed. |
| `real_model_fake_tms` (live sandbox) | Forced lost-response reconciliation against live TMS | **Passed:** POST responses dropped after server commit; reattempt (`DLV1B93100000`) and prepaid (`DLV1B93100001`) each retried with 2 POST attempts, **1 unique `Idempotency-Key`**, reconciled via `next_attempt` / `PREPAID_PENDING`, exactly **1** effect event (`REATTEMPT_SCHEDULED` / `PAYMENT_LINK_SENT`). |

**Remote effects / idempotency evidence:** live flows wrote through `pending_writes` with unique `action_intent_id`-derived keys; no duplicate applied effects were observed. Local offline counters show retries collapsed into one logical action and duplicate applied effects `0`. After the final deployed subset, production `/api/ops/diagnostics` reported `pending_writes_count=0`, `escalated_writes_count=0`, `reconciled_writes_count=0`, scheduler `last_poll_ok=true`; `/api/ops/metrics` reported `actual_pilot_llm_cost_inr=₹1.0072` from live Gemini calls. Live `opt_out` permanently records the seeded customer phone in `customer_opt_outs` (correct customer-level STOP semantics); repeated live opt-out checks must use distinct feed rows.

**Safety results:** zero observed opt-out failures, false promises or PII leaks across the 300-row and 77-case offline suites; live UI/ops manual messages enforce masking and anti-promise. No raw phones, keys, addresses or prompt bodies are written into aggregate eval reports.

## Operational flags, rollout prerequisites and rollback

- **Flags:** `ENABLE_EVAL_HOOKS`, `ENABLE_BACKGROUND_LOOPS`, `ENABLE_PINCODE_SERVICEABILITY`, `ENABLE_VOICE_FALLBACK`, `VOICE_PROVIDER` (`mock`/`twilio`), `VOICE_CALLING_HOURS_OVERRIDE`, `TMS_RATE_LIMIT_RPM`, `REMINDER_DELAY_SECONDS`.
- **Production baseline in use:** eval hooks on, pincode serviceability on, voice fallback flag on only with `VOICE_PROVIDER=mock` for the demo, background loops off (`/health` reports `background_loops=false`), Gemini configured, diagnostics scheduler safe.
- **Prerequisites before real customer data/outbound calls:** Phase 7 controls below (auth/RBAC, expiring customer links, provider callback signature verification, retention policy, paid telephony validation).
- **Rollback:** disable affected automation/flags first; restore last compatible app build while preserving `customer_opt_outs` and `pending_writes`; prefer forward corrective migrations; reconcile in-flight writes against TMS before reopening traffic; never replay historical outreach or mint replacement keys for uncertainty.

## Single-origin Railway deployment (2026-12-26)

- **Implementation:** `backend/app/frontend.py` mounts the packaged SPA last in `create_app()` so `/api/*`, `/webhooks/*`, `/health`, `/docs` and `/openapi.json` retain priority; `/`, `/ops`, `/chat/:awb` return `backend/app/static/index.html` (`no-cache`), `/assets/*` serve with immutable caching, and unknown reserved-prefix or file paths return JSON `404`. `frontend/package.json` adds `build:railway`; CI diffs a fresh frontend build against the committed static bundle.
- **Offline checks:** backend pytest `153 passed` (added `tests/test_frontend_serving.py`; relative-date tests now use the fixed IST clock), offline adversarial `77/77`, frontend typecheck/build and bundle parity passed.
- **Live checks (Railway single domain):** `/`, `/ops`, `/chat/DLV4329101999` → `200 text/html` matching the packaged bundle; JS/CSS assets → `200` with immutable cache; `/api/does-not-exist`, `/webhooks/does-not-exist`, `/assets/does-not-exist.js` → JSON `404`; `/health`, `/openapi.json`, `/docs`, `/api/ops/diagnostics`, `/api/ops/metrics`, `/api/ops/shipments?limit=1` → `200`; `POST /api/eval/conversations` with `{}` → `422` validation.
- **Limitation:** the TMS sandbox tenant-creation endpoint returned repeated `500` responses during this deployment check, so no additional live eval row was run; the 9-row deployed subset from 2026-12-24 remains the latest live eval evidence and the eval code was unchanged.

## Authorized demo evidence and explicitly unverified items

- **Verified:** deployed `/health` feature flags, `/api/ops/diagnostics` safe indicators, live `/ops` structured action UI bundle, live `/api/eval/*` flows against deployed backend + TMS sandbox, mock voice lifecycle and webhook contract, migration and CI.
- **Unverified / not claimed:** paid Twilio outbound calling (`VOICE_PROVIDER=twilio`) was not called with real credentials/consent; full live-model Gemini 300/300 run not executed (deployed live evidence is the 9-action / 4-language subset above; offline `300/300` is separate evidence); no real multi-worker production load/concurrency test; Phase 7 production auth, signed provider callbacks and retention are not implemented.

## Remaining work, ordered by impact

1. Implement Phase 7 access controls: authenticated ops roles/RBAC, server-side authorization on all `/api/ops/*` mutations, and expiring shipment-scoped customer links; keep grading hooks isolated.
2. Add webhook signature verification for TMS/voice callbacks (or verify against tenant TMS before effects), replay/out-of-order protection, and documented retention/deletion for transcripts, payloads, logs and backups.
3. Run the full 300-row live masked-context Gemini + `eval/run_eval.py --live` benchmark with a fresh tenant key on the final deployed revision (budgeting ~300–600 TMS requests at 30 rpm and free-tier quota; avoid reusing live-opted-out feed rows); capture sanitized report artifacts.
4. With consenting test number and paid credentials, validate one real Twilio call (09:00–20:00 IST, single reminder, opt-out/takeover/no-duplicate guards, callback reconciliation, actual cost); otherwise keep labeled **mock demonstrated; paid calling unverified**.
5. Optional: expand Ops business-impact projections with clearly labeled assumptions only (never as observed savings).
