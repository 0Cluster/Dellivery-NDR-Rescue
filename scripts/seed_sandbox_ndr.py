"""Dev-only CLI utility to seed fresh NDRs in the Dellivery TMS sandbox.

Not part of the core UI deliverable.
Usage:
    TMS_API_KEY=<key> python scripts/seed_sandbox_ndr.py --count 4
"""
from __future__ import annotations

import argparse
import os
import sys

import httpx

DEFAULT_BASE_URL = os.getenv("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net")
SAMPLES = [
    ("CUSTOMER_NOT_REACHABLE", "en", "Kavya Sharma"),
    ("ADDRESS_ISSUE", "hi", "Amit Kumar"),
    ("COD_NOT_READY", "hinglish", "Rohan Verma"),
    ("CUSTOMER_REFUSED", "ta", "Priya Nair"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed fresh NDRs in the TMS sandbox")
    parser.add_argument("--api-key", default=os.getenv("TMS_API_KEY", ""))
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--count", type=int, default=4)
    args = parser.parse_args()

    if not args.api_key:
        print("Error: pass --api-key or set TMS_API_KEY", file=sys.stderr)
        return 1

    headers = {"Authorization": f"Bearer {args.api_key}"}
    with httpx.Client(base_url=args.base_url.rstrip("/"), timeout=15.0) as client:
        for i in range(args.count):
            reason, lang, name = SAMPLES[i % len(SAMPLES)]
            resp = client.post(
                "/v1/sandbox/ndr",
                headers=headers,
                json={"reason_code": reason, "language": lang, "customer_name": name},
            )
            resp.raise_for_status()
            data = resp.json()
            print(f"[{i+1}/{args.count}] awb={data.get('awb')} reason={reason} lang={lang}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
