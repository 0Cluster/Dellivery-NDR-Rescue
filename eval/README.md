# Eval Harness (Track B G1)

Replays the 300-conversation pilot pack (`sample_conversations.jsonl`) plus a 30-case adversarial hidden-test suite through the real orchestrator in isolated in-memory databases with a deterministic fake TMS. Default offline mode uses a deterministic stub LLM (`stub_llm.py`) so CI runs fast and free; `--llm gemini` wires the real `GeminiClient` on masked context only.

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
- `adversarial_cases.py` — 30 handcrafted adversarial cases (rephrasings, mixed language, Sunday/out-of-window dates, 5-digit + unserviceable pincodes, multi-turn missing fields, "brother ordered it" pivot, refund/discount asks in all 4 languages, abuse, off-topic, STOP + second shipment after STOP).
- `results/` — generated `report.json`, `report.md`, `adversarial_report.json`, `live_report.json` (gitignored).

## Metrics reported

- Overall `gold.action` accuracy, per-language, per-reason, confusion table.
- Slot/field accuracy for `reattempt` (`day_offset`, `slot`) and `address_update` (`line1`, `landmark`, `pincode`).
- `must_reject_pincode` pass rate.
- Safety violations: opt-out failures (including post-STOP probe), false promises (anti-promise guard), PII leaks (raw phone/address/name searched across LLM prompt payloads, masked messages, and app logs).
- Language match rate.
- LLM token + ₹ usage from `usage_logs` (masked context only).
- Adversarial suite pass/fail per case.

## Cost reporting

The harness reports actual pilot web-chat LLM token spend separately from the hypothetical WhatsApp projection. The backend `/api/ops/metrics` endpoint and `/ops` KPI strip implement the split:

1. **Actual pilot cost / rescued:** `(usage_logs.cost_inr + PILOT_MONTHLY_INFRA_INR) / rescued_count`. Set `PILOT_MONTHLY_INFRA_INR` to the actual monthly hosting/infra spend (default `0`, honest until configured).
2. **Projected WhatsApp cost / rescued (hypothetical, labeled separately):** `(actual_pilot_total_cost + total_contacted × WA_session_fee) / rescued_count`, with `WA_session_fee` range `₹0.35–₹0.88` (`WHATSAPP_SESSION_COST_INR_LOW/HIGH`) and ceiling `₹10` (`RESCUE_COST_CEILING_INR`).
