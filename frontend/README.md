# Dellivery NDR Rescue — Frontend

React + Vite + TypeScript + Tailwind CSS app powering:
- **`/ops`** — Live Gurugram ops console (6s polling paused on input focus/scroll, filters, KPI bar, split-pane transcript with Ops vs Masked-to-LLM toggle, human takeover + manual ops reply, per-shipment timeline, manual retry for escalated writes). Responsive below `lg`: master-detail queue/detail flow, bottom-sheet filters and shipment actions, mobile Chat/Timeline/Writes/Voice tabs, horizontal snap KPI strip, and mobile Brand Config master-detail.
- **`/chat/:awb`** — Mobile-friendly WhatsApp-style customer web chat (5s polling, IST timestamps, opt-out & specialist banners, `100dvh` layout with safe-area composer).

*(For seeding test NDRs during local development, use `scripts/seed_sandbox_ndr.py`.)*

## Local Development

```bash
npm install
npm run dev        # http://localhost:5173 (proxies /api and /health to :8000)
```

## Checks & Production Build

```bash
npm run typecheck
npm run build            # outputs to dist/ (CI verifies parity with backend/app/static)
npm run build:railway    # outputs directly to ../backend/app/static for the single Railway service
```

Production is served same-origin by FastAPI on Railway, so leave `VITE_API_BASE_URL` empty (the default). Set it only when deploying the frontend separately from the API.
