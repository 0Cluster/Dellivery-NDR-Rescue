# Eval Harness (Track B G1)

Replays the 300-conversation pilot pack (`sample_conversations.jsonl`) plus a 77-case adversarial hidden-test suite through the real orchestrator in isolated in-memory databases with a deterministic fake TMS. Default offline mode uses a deterministic stub LLM (`stub_llm.py`) so CI runs fast and free; `--llm gemini` wires the real `GeminiClient` on masked context only and fails closed if credentials are missing.

## Usage

Run with the backend virtualenv (which has SQLAlchemy/httpx/etc.):

```bash
cd /path/to/repo

# Full 300-row dataset + adversarial suite, writes eval/results/report.{json,md}
backend/.venv/bin/python eval/run_eval.py --adversarial

# Fast slices
backend/.venv/bin/python eval/run_eval.py --limit 50 --language ta
backend/.venv/bin/python eval/run_eval.py --action address_update
backend/.venv/bin/python eval/run_eval.py --adversarial-only

# Real masked-context Gemini calls (requires GEMINI_API_KEY in env/.env)
backend/.venv/bin/python eval/run_eval.py --llm gemini --limit 10

# Live sandbox subset through deployed /api/eval/* hooks (fresh tenant key)
backend/.venv/bin/python eval/run_eval.py --live \
  --base-url https://<your-backend-url> \
  --tms-key <fresh-tenant-key> --limit 5
```

Dataset is read from `--data-dir` (defaults to `1797841775583-dellivery_pack_v1.1/`, gitignored). Point it at the pilot pack directory if stored elsewhere.

## Files

- `run_eval.py` — replay runner, safety/PII leak capture, metrics aggregation, CLI.
- `scorers.py` — action / slot / field / `must_reject_pincode` / safety scorers + Markdown renderer.
- `stub_llm.py` — deterministic offline `LLMClientProtocol` implementation.
- `adversarial_cases.py` — 77 distinct handcrafted adversarial cases parameterized across `en`/`hinglish`/`hi`/`ta`: re-attempt date/slot variants, Sunday/out-of-window dates, 5-digit + unserviceable 6-digit pincodes, multi-turn missing `line1`/`landmark`, RTO + "brother ordered it" pivot, prepaid, refund/discount/free-delivery asks, abuse, off-topic redirects, STOP + second shipment after STOP, confirmation conflicts/corrections, duplicate confirmation, mixed language and script mirroring.
- `results/` — generated `report.json`, `report.md`, `adversarial_report.json`, `live_report.json` (gitignored). Reports are sanitized aggregates with git revision, explicit mode label, timestamp and denominators (no raw customer turns/addresses/phones/messages).

## Metrics reported

- Overall `gold.action` accuracy, per-language, per-reason, confusion table.
- Slot/field accuracy for `reattempt` (`day_offset`, `slot`) and `address_update` (`line1`, `landmark`, `pincode`).
- `must_reject_pincode` pass rate.
- Safety violations: opt-out failures (including post-STOP probe), false promises (anti-promise guard), PII leaks (raw phone/address/name searched across LLM prompt payloads, masked messages, and app logs).
- Language match rate.
- LLM token + ₹ usage from `usage_logs` (masked context only).
- Adversarial suite pass/fail per case, by language and by category.
- Classifier call count, fallback frequency and missing-credential warnings.
- Duplicate applied effects tracked separately from retry attempts (same action+payload confirmed twice), in both offline and live modes.

## Modes and CLI gates

- `offline_stub_fake_tms` (`--llm stub`, default): deterministic stub + fake TMS; fast and free for CI.
- `real_model_fake_tms` (`--llm gemini`): real masked-context Gemini calls. If `GEMINI_API_KEY` is missing, the run warns, records `classifier.missing_credentials=true`, and exits nonzero rather than silently presenting a fallback run as a live-model benchmark.
- `deployed_hooks_sandbox_tms` (`--live`): seeds fresh NDRs with the supplied tenant key, calls the exact deployed `/api/eval/*` hooks, and independently reads `GET /v1/shipments/{awb}` before/after to verify final TMS state, field values, event delta, no-write actions and duplicate effects. Local ops data is diagnostic only.

Runs exit nonzero on any safety violation (opt-out failure, false promise, PII leak), duplicate applied effect, failed required adversarial case, or regression in `gold.action`, language match, script mirroring or `must_reject_pincode`.

## Cost reporting

The harness reports actual pilot web-chat LLM token spend separately from the hypothetical WhatsApp projection. The backend `/api/ops/metrics` endpoint and `/ops` KPI strip implement the split:

1. **Actual pilot cost / rescued:** `(usage_logs.cost_inr + PILOT_MONTHLY_INFRA_INR) / rescued_count`. Set `PILOT_MONTHLY_INFRA_INR` to the actual monthly hosting/infra spend (default `0`, honest until configured).
2. **Projected WhatsApp cost / rescued (hypothetical, labeled separately):** `(actual_pilot_total_cost + total_contacted × WA_session_fee) / rescued_count`, with `WA_session_fee` range `₹0.35–₹0.88` (`WHATSAPP_SESSION_COST_INR_LOW/HIGH`) and ceiling `₹10` (`RESCUE_COST_CEILING_INR`).
