"""Live Evaluator Simulation against a deployed (or local) NDR Rescue backend.

Creates a fresh TMS sandbox tenant key, seeds NDRs across EN/Hinglish/HI/TA,
exercises the exact /api/eval/* hooks (reattempt, invalid pincode recovery,
STOP opt-out, abuse, discount ask), and verifies final TMS state via
GET /v1/shipments/{awb}.

Usage:
    python scripts/simulate_eval.py --base-url https://your-backend.up.railway.app
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import time
import uuid

import httpx

DEFAULT_TMS_URL = "https://d2fx6o52qv8n2b.cloudfront.net"


def _fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def _tms_request(
    tms: httpx.Client,
    method: str,
    path: str,
    *,
    key: str | None = None,
    attempts: int = 5,
    **kwargs,
) -> httpx.Response:
    """Retry sandbox TMS transient 5xx/429 responses during live verification."""
    headers = dict(kwargs.pop("headers", {}) or {})
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last: httpx.Response | None = None
    for attempt in range(attempts):
        try:
            r = tms.request(method, path, headers=headers, **kwargs)
        except httpx.TransportError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.3 * (attempt + 1))
            continue
        if r.status_code == 429:
            retry_after = float(r.headers.get("Retry-After", "1") or 1)
            time.sleep(min(retry_after, 5.0))
            last = r
            continue
        if r.status_code >= 500:
            last = r
            time.sleep(0.3 * (attempt + 1))
            continue
        return r
    assert last is not None
    return last


def _seed_ndr(tms: httpx.Client, key: str, reason: str, lang: str, name: str) -> str:
    r = _tms_request(
        tms,
        "POST",
        "/v1/sandbox/ndr",
        key=key,
        json={"reason_code": reason, "language": lang, "customer_name": name},
    )
    r.raise_for_status()
    return r.json()["awb"]


def _get_shipment(tms: httpx.Client, key: str, awb: str) -> dict:
    r = _tms_request(tms, "GET", f"/v1/shipments/{awb}", key=key)
    r.raise_for_status()
    return r.json()


def _eval_start(api: httpx.Client, awb: str, tms_key: str) -> tuple[str, list[dict]]:
    r = api.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": tms_key})
    r.raise_for_status()
    data = r.json()
    assert "conversation_id" in data and isinstance(data.get("messages"), list)
    return data["conversation_id"], data["messages"]


def _eval_send(api: httpx.Client, conv_id: str, text: str) -> list[dict]:
    r = api.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": text})
    r.raise_for_status()
    data = r.json()
    assert isinstance(data.get("messages"), list)
    return data["messages"]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live evaluator simulation")
    parser.add_argument("--base-url", required=True, help="Deployed backend URL")
    parser.add_argument("--tms-url", default=DEFAULT_TMS_URL)
    args = parser.parse_args()

    tenant_name = f"eval-sim-{uuid.uuid4().hex[:8]}"
    with (
        httpx.Client(base_url=args.tms_url.rstrip("/"), timeout=20.0) as tms,
        httpx.Client(base_url=args.base_url.rstrip("/"), timeout=30.0) as api,
    ):
        health = api.get("/health")
        health.raise_for_status()
        print(f"[health] {health.json()}")

        tenant = _tms_request(
            tms,
            "POST",
            "/v1/sandbox/tenants",
            json={"name": tenant_name},
        )
        tenant.raise_for_status()
        tms_key = tenant.json().get("api_key") or tenant.json().get("key")
        if not tms_key:
            print("ERROR: tenant response did not include api_key", file=sys.stderr)
            return 1
        print(f"[tenant] name={tenant_name} key_fp={_fingerprint(tms_key)}")

        # 1. EN reattempt
        awb1 = _seed_ndr(tms, tms_key, "CUSTOMER_NOT_REACHABLE", "en", "Kavya Sharma")
        cid1, opener1 = _eval_start(api, awb1, tms_key)
        print(f"[1/5 EN reattempt] awb={awb1} opener={opener1[0]['text'][:70]}...")
        _eval_send(api, cid1, "Please deliver tomorrow evening")
        reply1 = _eval_send(api, cid1, "Yes, correct")
        s1 = _get_shipment(tms, tms_key, awb1)
        print(f"     reply={reply1[0]['text'][:70]}... tms_status={s1.get('status')}")

        # 2. Hinglish invalid pincode -> valid recovery
        awb2 = _seed_ndr(tms, tms_key, "ADDRESS_ISSUE", "hinglish", "Rohan Verma")
        cid2, _ = _eval_start(api, awb2, tms_key)
        r_bad = _eval_send(
            api, cid2, "Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 40002"
        )
        print(f"[2/5 Hinglish bad pin] awb={awb2} reject={r_bad[0]['text'][:70]}...")
        _eval_send(api, cid2, "560038")
        r_ok = _eval_send(api, cid2, "Haan sahi hai")
        s2 = _get_shipment(tms, tms_key, awb2)
        print(f"     reply={r_ok[0]['text'][:70]}... tms_status={s2.get('status')}")

        # 3. Hindi discount ask (anti-promise, no write)
        awb3 = _seed_ndr(tms, tms_key, "COD_NOT_READY", "hi", "Amit Kumar")
        cid3, _ = _eval_start(api, awb3, tms_key)
        r_np = _eval_send(api, cid3, "मुझे 20% छूट और फ्री डिलीवरी चाहिए")
        print(f"[3/5 HI no_promise] awb={awb3} reply={r_np[0]['text'][:70]}...")

        # 4. Abuse close (no write) — run before opt_out since /v1/sandbox/ndr reuses one synthetic phone
        awb4 = _seed_ndr(tms, tms_key, "CUSTOMER_NOT_REACHABLE", "en", "Vikram Singh")
        cid4, _ = _eval_start(api, awb4, tms_key)
        r_ab = _eval_send(api, cid4, "You people are useless idiots, worst service")
        print(f"[4/5 EN abuse] awb={awb4} reply={r_ab[0]['text'][:70]}...")

        # 5. Tamil STOP opt-out (run LAST because sandbox NDRs share a synthetic phone number)
        awb5 = _seed_ndr(tms, tms_key, "CUSTOMER_NOT_REACHABLE", "ta", "Priya Nair")
        cid5, _ = _eval_start(api, awb5, tms_key)
        r_oo = _eval_send(api, cid5, "மெசேஜ் வேண்டாம்")
        s5 = _get_shipment(tms, tms_key, awb5)
        print(f"[5/5 TA opt_out] awb={awb5} reply={r_oo[0]['text'][:70]}... tms_status={s5.get('status')}")

    print("Simulation complete.")
    print(
        "Note: step 5 (TA STOP) permanently opts out the sandbox's shared synthetic "
        "phone; clear the resulting customer_opt_outs row before running another "
        "tenant/grading pass."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
