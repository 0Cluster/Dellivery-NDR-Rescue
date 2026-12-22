from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

# Ensure backend/app is importable regardless of pytest working directory
_BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.db import build_engine, build_sessionmaker, init_db  # noqa: E402
from app.security import CryptoBox  # noqa: E402

TEST_PEPPER = "test-pepper-secret-0123456789abcdef"
IST = ZoneInfo("Asia/Kolkata")


class RecordingNoneLLM:
    """Test classifier that records masked outbound context and always returns None."""

    def __init__(self) -> None:
        self.contexts: list[dict[str, Any]] = []

    async def classify(self, masked_context: dict[str, Any]) -> None:
        self.contexts.append(masked_context)
        return None


@dataclass
class StatefulFakeTMS:
    """Stateful fake TMS separating HTTP attempts, idempotency keys, and applied effects."""

    shipments: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)
    idempotency_keys: list[str] = field(default_factory=list)
    applied_effects: list[dict[str, Any]] = field(default_factory=list)
    _seen_keys: dict[str, dict[str, Any]] = field(default_factory=dict)

    def seed(self, awb: str, **overrides: Any) -> dict[str, Any]:
        doc: dict[str, Any] = {
            "awb": awb,
            "status": "ndr_open",
            "payment_mode": "COD",
            "opted_out": False,
            "address": {"line1": "Old 1", "landmark": "Old LM", "city": "Mumbai", "pincode": "400001"},
            "timeline": [],
        }
        doc.update(overrides)
        self.shipments[awb] = doc
        return doc

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            method = request.method
            idem = request.headers.get("Idempotency-Key")
            auth = request.headers.get("Authorization")
            body = None
            if request.content:
                import json

                try:
                    body = json.loads(request.content.decode("utf-8"))
                except ValueError:
                    body = None
            self.requests.append(
                {
                    "method": method,
                    "path": path,
                    "auth": auth,
                    "idempotency_key": idem,
                    "body": body,
                }
            )
            if method == "GET" and path.startswith("/v1/shipments/"):
                awb = path.split("/")[3]
                doc = self.shipments.get(awb)
                if doc is None:
                    return httpx.Response(404, json={"error": "not_found"})
                return httpx.Response(200, json=doc)

            if method == "POST" and path.startswith("/v1/shipments/"):
                parts = path.split("/")
                awb, suffix = parts[3], parts[4]
                if idem:
                    self.idempotency_keys.append(idem)
                    if idem in self._seen_keys:
                        return httpx.Response(200, json=self._seen_keys[idem])
                doc = self.shipments.setdefault(
                    awb,
                    {"awb": awb, "status": "ndr_open", "payment_mode": "COD", "opted_out": False, "timeline": []},
                )
                payload = body or {}
                if suffix == "reattempt":
                    doc["status"] = "reattempt_scheduled"
                    doc["reattempt"] = {"date": payload.get("date"), "slot": payload.get("slot")}
                elif suffix == "address":
                    doc["status"] = "address_updated"
                    doc["address"] = dict(payload)
                elif suffix == "payment-mode":
                    doc["payment_mode"] = str(payload.get("mode") or "prepaid").upper()
                    doc["status"] = "prepaid_requested"
                elif suffix == "rto":
                    doc["status"] = "rto_confirmed"
                    doc["rto_reason"] = payload.get("reason")
                elif suffix == "opt-out":
                    doc["status"] = "opted_out"
                    doc["opted_out"] = True
                ev = {"type": suffix, "idempotency_key": idem, "payload": payload}
                doc.setdefault("timeline", []).append(ev)
                self.applied_effects.append({"awb": awb, "suffix": suffix, "idempotency_key": idem, "payload": payload})
                resp_data = {"ok": True, "awb": awb, "action": suffix}
                if idem:
                    self._seen_keys[idem] = resp_data
                return httpx.Response(200, json=resp_data)

            return httpx.Response(404, json={"error": "unhandled_path"})

        return httpx.MockTransport(handler)


@pytest.fixture
def fixed_ist_clock() -> datetime:
    """Wednesday 2026-12-23 11:00 IST (Thu=+1, Fri=+2, Sat=+3, Sun=+4)."""
    return datetime(2026, 12, 23, 11, 0, tzinfo=IST)


@pytest.fixture
def recording_none_llm() -> RecordingNoneLLM:
    return RecordingNoneLLM()


@pytest.fixture
def stateful_fake_tms() -> StatefulFakeTMS:
    return StatefulFakeTMS()


@pytest_asyncio.fixture
async def crypto_box() -> CryptoBox:
    return CryptoBox(Fernet.generate_key().decode("utf-8"))


@pytest_asyncio.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    engine = build_engine("sqlite+aiosqlite:///:memory:")
    await init_db(engine)
    session_factory = build_sessionmaker(engine)
    async with session_factory() as session:
        yield session
    await engine.dispose()
