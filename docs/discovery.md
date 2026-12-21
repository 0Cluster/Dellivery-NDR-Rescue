# Dellivery NDR Rescue — Discovery Note (Pilot)

**Role:** Forward Deployed Engineer (5-Day Placement) · **Sponsor:** Ritu Malhotra (Head of Last-Mile Ops)  
**Stakeholders:** Fatima (NDR Desk Lead), Karan (TMS Engineering)

## 1. Problem & Baseline
About **18% of COD shipments fail** on the first delivery attempt (NDR). Dellivery's 40-person Gurugram desk calls customers manually from spreadsheets, reaching **~35%**—often after RTO is already marked. Every RTO costs the brand **₹150–₹200** in two-way freight, causing brand churn.

Pilot dataset snapshot (2,000 events, 10 brands, 10 cities, COD ₹199–₹1,649):
- `CUSTOMER_NOT_REACHABLE` 37.9% (757) · `ADDRESS_ISSUE` 23.1% (462) · `FUTURE_DELIVERY_REQUESTED` 13.5% (270) · `CUSTOMER_REFUSED` 13.3% (266) · `COD_NOT_READY` 12.3% (245).
- **30.6% lack `preferred_language`**; customers reply in English, Roman Hinglish, Hindi (Devanagari), and Tamil.

## 2. Users & Needs
| User | Today | Pilot Need |
|---|---|---|
| **COD Customer** | Missed call/doorstep attempt | Fast chat in their language to pick a slot, fix address, pay online, or refuse/opt out |
| **NDR Desk (40 agents)** | Manual spreadsheet dialing | Live queue, full timeline, instant human takeover for edge cases |
| **Ops Head & Lead** | Poor visibility into reach/cost | Contact, rescue, and TTR metrics; **< ₹10** rescue cost; zero brand-policy slips |
| **TMS & Couriers** | Legacy API (30 rpm, 5xx, drops) | Rate-limited, idempotent writes; IST non-Sunday slots; no double-booking |
| **D2C Brands (10)** | High RTOs; past 10% discount bills | Higher rescue rate with **zero** unauthorized refunds, discounts, or waivers |

## 3. Process: Today vs. Pilot
- **Today:** NDR logged → spreadsheet export → manual calls → ~65% unreached before RTO cutoff → manual TMS edits risk missed or duplicate runs.
- **Pilot:** Paginated TMS polling (primary; webhook drops events) → chat opener within **30 min** → local extraction & PII masking → confirmation → idempotent TMS write-back with mandatory reconciliation → 1 reminder if silent → ops escalation & takeover.

## 4. Success Metrics (4-Week Pilot)
| Metric | Baseline | Target |
|---|---|---|
| RTO rate (pilot brands) | 31% | **< 24%** |
| Outreach latency | Hours / post-RTO | **< 30 min** |
| Reach rate | ~35% | **≥ 75%** |
| Re-attempt success | — | **> 70%** |
| Median time to resolve | Hours / days | **< 2 hours** |
| Cost / rescued shipment | Manual calling | **< ₹10** (projected)* |
| Safety violations | Ad-hoc discounts | **0** promises, **0** PII leaks, **0** post-`STOP` sends |

\*Reporting separates **actual pilot cost** (web-chat LLM + infra) from a **hypothetical WhatsApp Business API projection** (India utility/service session estimate).

## 5. Scope & Explicit Non-Scope
**In Scope (Pilot MVP — Track A):**
- TMS client: per-key rate limit (≤25 rpm), `429`/`5xx` retries, pagination, polling + deduped webhook ingest, `action_intent_id` idempotency keys, mandatory `GET /v1/shipments/{awb}` reconciliation on dropped write responses.
- Multilingual agent (EN, Hinglish, Hindi, Tamil) for all 5 failure reasons: confirmation before writes, 1 reminder then ops handoff, polite close on abuse, redirect on off-topic, non-argumentative "not ordered" confirmation.
- Address flow: required pincode, 6-digit validation, preserving `line1`/`landmark` on invalid pincode, IST non-Sunday slots (today to +3 days).
- All 5 TMS writes (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) + full per-shipment timeline.
- Live ops console (5–10s polling, filters, takeover preventing AI collisions, KPIs) + WhatsApp-style web chat.
- Safety: local address extraction before masking PII from LLM/logs, anti-promise guard, permanent customer-level `STOP` (`phone_hmac`).

**Out of Scope (Pilot MVP):**
- Issuing refunds, discounts, coupons, or free-delivery waivers; brand ERP/OMS/payment-gateway integrations; live Meta WhatsApp onboarding; outbound voice calls, proactive pincode-serviceability UI badges, and brand-config editor (Tracks B/C after MVP gate).

## 6. Key Risks & Mitigations
| Risk | Mitigation |
|---|---|
| **Dropped TMS write → double-booking** | Unique `action_intent_id` per confirmed action in `pending_writes`; reuse exact `Idempotency-Key` on retry; mandatory `GET /v1/shipments/{awb}` reconciliation; escalate if unresolved |
| **PII leak to LLM / logs** | Extract address fields locally → persist → mask phone, name, address before any LLM call or log |
| **Unauthorized promises** | System policy + post-LLM multilingual filter blocking discounts, refunds, and free delivery |
| **Messaging after `STOP`** | Customer-level `customer_opt_outs` table keyed by `phone_hmac`, checked before every outbound send across all shipments |
| **Human + AI collision** | Atomic DB re-check of `human_takeover` and `customer_opt_outs` right before emitting any AI reply or reminder |
| **Language/script mismatch** | 4 explicit openers (EN/Hinglish/HI/TA), LLM intent on masked text, deterministic validators, adversarial evals |
| **Webhook drops & 30 rpm cap** | Poll paginated feed as source of truth; dedupe webhooks by `ndr_id`; per-key 25 rpm limiter |
