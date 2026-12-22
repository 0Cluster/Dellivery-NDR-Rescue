# Tests

Pytest suite covering unit, fault-injection, safety, orchestrator, API contract, and end-to-end smoke checks. All tests run offline against in-memory SQLite (`sqlite+aiosqlite:///:memory:`) and `httpx.MockTransport` — never against Railway or the live TMS sandbox.

## Running

```bash
cd backend
.venv/bin/pytest -q
```

On Windows PowerShell:

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m pytest -q
```

## Suite Overview

| File | Coverage |
|---|---|
| `conftest.py` | Shared async SQLite DB, `CryptoBox`, `fixed_ist_clock`, `RecordingNoneLLM`, `StatefulFakeTMS` |
| `test_tms_client.py` | Per-key rate limit, full `Retry-After` cooldown sharing, `5xx` retries, pagination, timeout→409 ambiguity preservation (R13, R17), exact AWB lookup (R26) |
| `test_write_executor.py` | Action-intent idempotency keys, lost-response reconciliation, strict landmark/city verification (R14), ops retry finalization (R16), atomic claim guard |
| `test_ingestion.py` | Dedupe by `ndr_id`, `AWBCollisionError`, opt-out suppression, proactive opener scheduling without page visit (R18) |
| `test_safety_and_extractors.py` | 4-language openers, local pre-mask extraction, Indian phone variants & allowlist sanitization (R04), opt-out vs abuse, anti-promise guard, IST Sunday rules |
| `test_orchestrator.py` | STOP during takeover (R01), STOP+abuse & post-close STOP (R02), customer-level STOP persistence (R03), pre-mask extraction/PII leak check (R04), missing-phone coverage flag, split turns (R05, R06), conflicting yes & slot corrections (R07, R08), negated dates & midnight rollover (R09, R11), RTO→reattempt pivot (R10), replay idempotency (R15), numeric-only language stability (R22), post-reminder reply vs escalation (R19), takeover during delayed LLM (R23), unavailable LLM fallback (R28) |
| `test_eval_hooks.py` | Exact `/api/eval/*` request/response contracts, scoped tenant keys, `ENABLE_EVAL_HOOKS=false` 404 gate |
| `test_ops_and_chat.py` | Ops metrics, SQL filtering & cursor pagination past item 200 (R24), manual outcome proof gate (R25), manual ops anti-promise & masking, takeover, web chat |
| `test_smoke_all_flows.py` | 36-case matrix: 9 `gold.action` flows × 4 languages (`en`, `hinglish`, `hi`, `ta`) |
| `test_brand_configs.py` | Brand config seeding, ops API validation, policy blocking & confirmation-time re-check (R21) |
| `test_pincode_serviceability.py` | Bonus 1 pre-write serviceability lookup, cache TTL, unserviceable recovery preserving `line1`/`landmark` |
| `test_script_checks.py` | Bonus 2 Devanagari/Tamil/Latin script-share assertions |
| `test_voice_fallback.py` | Bonus 3 voice fallback eligibility, idempotency, webhook contract, mock vs Twilio, separate cost tracking |
| `test_eval_gates.py` | Eval modes/gates, missing-credential fail-closed, duplicate-effect counting, sanitized reports with revision/mode/denominators, live TMS before/after verification, 77-case 4-language adversarial matrix |
