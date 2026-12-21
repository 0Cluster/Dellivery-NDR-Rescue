from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import Conversation, Shipment, TimelineEvent
from app.orchestrator import handle_customer_message, start_conversation
from app.pincode_service import (
    PincodeServiceCache,
    clear_pincode_cache,
    lookup_pincode_serviceability,
)
from app.security import CryptoBox, compute_phone_hmac
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER


@pytest.fixture
def pincode_serviceability_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENABLE_PINCODE_SERVICEABILITY", "true")
    get_settings.cache_clear()
    clear_pincode_cache()
    yield
    get_settings.cache_clear()
    clear_pincode_cache()


@pytest.fixture
def pincode_serviceability_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENABLE_PINCODE_SERVICEABILITY", "false")
    get_settings.cache_clear()
    clear_pincode_cache()
    yield
    get_settings.cache_clear()
    clear_pincode_cache()


def _make_shipment(
    awb: str,
    ndr_id: str,
    *,
    reason_code: str = "ADDRESS_ISSUE",
    phone: str = "9876543210",
    city: str = "Bengaluru",
    crypto: CryptoBox | None = None,
) -> Shipment:
    return Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand="Bewakoof",
        reason_code=reason_code,
        cod_amount=599,
        customer_name="Rohan Verma",
        customer_phone_enc=crypto.encrypt(phone) if crypto else None,
        phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
        preferred_language="en",
        address_json={"line1": "99 Old Street", "city": city, "pincode": "560001"},
        status="open",
    )


def _make_tms(
    calls: list[dict[str, Any]],
    pincode_payloads: dict[str, dict[str, Any]] | None = None,
    *,
    pincode_status: int = 200,
    max_retries: int = 3,
) -> TMSClient:
    payloads = pincode_payloads or {}

    def handler(request: httpx.Request) -> httpx.Response:
        body: dict[str, Any] = {}
        if request.content:
            try:
                parsed = json.loads(request.content)
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:  # noqa: BLE001
                body = {}
        calls.append(
            {
                "method": request.method,
                "path": request.url.path,
                "idempotency_key": request.headers.get("Idempotency-Key"),
                "body": body,
            }
        )
        if request.method == "GET" and request.url.path.startswith("/v1/pincodes/"):
            if pincode_status != 200:
                return httpx.Response(pincode_status, json={"error": "flaky"})
            pin = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json=payloads.get(
                    pin, {"pincode": pin, "valid": True, "serviceable": True}
                ),
            )
        if request.method == "GET":
            return httpx.Response(200, json={"status": "NDR", "timeline": []})
        return httpx.Response(200, json={"ok": True})

    return TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        max_retries=max_retries,
        retry_base_seconds=0.0,
        retry_max_seconds=0.0,
    )


async def _timeline_events(session: AsyncSession, awb: str) -> list[TimelineEvent]:
    return list(
        (
            await session.execute(
                select(TimelineEvent).where(TimelineEvent.awb == awb)
            )
        ).scalars().all()
    )


async def test_malformed_5_digit_pincode_rejects_locally_without_tms_pincode_call(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_enabled,
):
    shipment = _make_shipment("PIN_BAD5", "NDR_PIN_BAD5", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _make_tms(calls) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 40002",
            tms_client=tms,
            api_key="k-pin",
            llm_client=None,
            crypto=crypto_box,
        )

    assert turn.state == "collecting_address"
    assert "40002" in turn.messages[0]["text"]
    assert not calls  # No wasted TMS pincode lookup for malformed format.
    addr = conv.collected_json["address"]
    assert addr["line1"] == "Flat 302, Shanti Apartments, Sector 21"
    assert addr["landmark"] == "SBI ATM"
    assert "pincode" not in addr
    assert conv.collected_json["expected_field"] == "pincode"
    events = await _timeline_events(db_session, shipment.awb)
    types = [e.event_type for e in events]
    assert "validation_failed_pincode" in types
    assert "pincode_serviceability_checked" not in types


async def test_serviceable_pincode_checked_before_confirmation_and_write_logged(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_enabled,
):
    shipment = _make_shipment("PIN_OK", "NDR_PIN_OK", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin-ok", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    payloads = {"560038": {"pincode": "560038", "valid": True, "serviceable": True}}
    async with _make_tms(calls, payloads) as tms:
        t1 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
            tms_client=tms,
            api_key="k-pin-ok",
            llm_client=None,
            crypto=crypto_box,
        )
        assert t1.state == "confirming"
        assert "560038" in t1.messages[0]["text"]
        pincode_gets = [
            c for c in calls if c["method"] == "GET" and c["path"] == "/v1/pincodes/560038"
        ]
        assert len(pincode_gets) == 1

        events = await _timeline_events(db_session, shipment.awb)
        lookup_events = [
            e for e in events if e.event_type == "pincode_serviceability_checked"
        ]
        assert len(lookup_events) == 1
        meta = lookup_events[0].metadata_json
        assert meta["pincode"] == "560038"
        assert meta["serviceable"] is True
        assert meta["cached"] is False
        assert meta["checked_at"]
        assert meta["lookup_failed"] is False

        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Yes, correct",
            tms_client=tms,
            api_key="k-pin-ok",
            llm_client=None,
            crypto=crypto_box,
        )
        assert t2.state == "resolved"
        assert t2.outcome == "address_update"

    paths = [(c["method"], c["path"]) for c in calls]
    pincode_idx = paths.index(("GET", "/v1/pincodes/560038"))
    address_idx = paths.index(("POST", "/v1/shipments/PIN_OK/address"))
    assert pincode_idx < address_idx


async def test_unserviceable_6_digit_pincode_rejected_preserves_fields_then_recovers(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_enabled,
):
    shipment = _make_shipment("PIN_UNSERV", "NDR_PIN_UNSERV", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin-bad", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    payloads = {
        "999999": {"pincode": "999999", "valid": True, "serviceable": False},
        "560038": {"pincode": "560038", "valid": True, "serviceable": True},
    }
    async with _make_tms(calls, payloads) as tms:
        t1 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 999999",
            tms_client=tms,
            api_key="k-pin-bad",
            llm_client=None,
            crypto=crypto_box,
        )
        assert t1.state == "collecting_address"
        msg = t1.messages[0]["text"]
        assert "999999" in msg
        assert "RTO" in msg
        assert "original address" in msg.lower()
        addr = conv.collected_json["address"]
        assert addr["line1"] == "Flat 302, Shanti Apartments, Sector 21"
        assert addr["landmark"] == "SBI ATM"
        assert "pincode" not in addr
        assert conv.collected_json["expected_field"] == "pincode"
        assert not [c for c in calls if c["method"] == "POST"]

        events = await _timeline_events(db_session, shipment.awb)
        lookup_events = [
            e for e in events if e.event_type == "pincode_serviceability_checked"
        ]
        assert len(lookup_events) == 1
        assert lookup_events[0].metadata_json["serviceable"] is False
        assert lookup_events[0].metadata_json["cached"] is False

        # Recovery: customer supplies another pincode; line1/landmark stay intact.
        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Sorry, 560038 is right",
            tms_client=tms,
            api_key="k-pin-bad",
            llm_client=None,
            crypto=crypto_box,
        )
        assert t2.state == "confirming"
        assert "Flat 302" in t2.messages[0]["text"]
        assert "SBI ATM" in t2.messages[0]["text"]
        assert "560038" in t2.messages[0]["text"]
        assert conv.collected_json["pending_action"]["payload"]["pincode"] == "560038"

        t3 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Yes, correct",
            tms_client=tms,
            api_key="k-pin-bad",
            llm_client=None,
            crypto=crypto_box,
        )
        assert t3.state == "resolved"
        assert t3.outcome == "address_update"

    get_pins = [
        c["path"] for c in calls if c["method"] == "GET" and c["path"].startswith("/v1/pincodes/")
    ]
    assert get_pins == ["/v1/pincodes/999999", "/v1/pincodes/560038"]
    posts = [c for c in calls if c["method"] == "POST"]
    assert len(posts) == 1
    assert posts[0]["body"]["pincode"] == "560038"
    assert posts[0]["body"]["line1"] == "Flat 302, Shanti Apartments, Sector 21"
    assert posts[0]["body"]["landmark"] == "SBI ATM"


async def test_city_pincode_mismatch_warning_from_tms_metadata(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_enabled,
):
    shipment = _make_shipment(
        "PIN_CITY", "NDR_PIN_CITY", city="Bengaluru", crypto=crypto_box
    )
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin-city", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    payloads = {
        "400001": {
            "pincode": "400001",
            "valid": True,
            "serviceable": True,
            "city": "Mumbai",
            "state": "Maharashtra",
        }
    }
    async with _make_tms(calls, payloads) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 400001",
            tms_client=tms,
            api_key="k-pin-city",
            llm_client=None,
            crypto=crypto_box,
        )

    assert turn.state == "confirming"
    msg = turn.messages[0]["text"]
    assert "Mumbai" in msg
    assert "Bengaluru" in msg
    events = await _timeline_events(db_session, shipment.awb)
    mismatch = [e for e in events if e.event_type == "pincode_city_mismatch"]
    assert len(mismatch) == 1
    meta = mismatch[0].metadata_json
    assert meta["pincode"] == "400001"
    assert meta["returned_city"] == "Mumbai"
    assert meta["shipment_city"] == "Bengaluru"


async def test_pincode_lookup_failure_fails_open_and_logs_timeline(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_enabled,
):
    shipment = _make_shipment("PIN_FLAKY", "NDR_PIN_FLAKY", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin-flaky", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _make_tms(calls, pincode_status=500, max_retries=0) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
            tms_client=tms,
            api_key="k-pin-flaky",
            llm_client=None,
            crypto=crypto_box,
        )

    assert turn.state == "confirming"
    events = await _timeline_events(db_session, shipment.awb)
    lookup = [e for e in events if e.event_type == "pincode_serviceability_checked"]
    assert len(lookup) == 1
    meta = lookup[0].metadata_json
    assert meta["serviceable"] is None
    assert meta["cached"] is False
    assert meta["checked_at"]
    assert meta["lookup_failed"] is True


async def test_pincode_serviceability_flag_off_makes_no_extra_tms_call(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    pincode_serviceability_disabled,
):
    shipment = _make_shipment("PIN_OFF", "NDR_PIN_OFF", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(
        db_session, shipment, tms_api_key="k-pin-off", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    payloads = {"999999": {"pincode": "999999", "valid": True, "serviceable": False}}
    async with _make_tms(calls, payloads) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 999999",
            tms_client=tms,
            api_key="k-pin-off",
            llm_client=None,
            crypto=crypto_box,
        )

    assert turn.state == "confirming"
    assert not calls


async def test_pincode_lookup_cache_is_per_key_and_respects_ttl():
    class FakeClock:
        def __init__(self) -> None:
            self.now = 100.0

        def __call__(self) -> float:
            return self.now

    clock = FakeClock()
    cache = PincodeServiceCache(clock_fn=clock)
    calls: list[dict[str, Any]] = []
    async with _make_tms(calls) as tms:
        r1 = await lookup_pincode_serviceability(
            tms, "tenant-key-a", "560038", ttl_seconds=10, cache=cache
        )
        assert r1.serviceable is True
        assert r1.cached is False
        assert len(calls) == 1

        r2 = await lookup_pincode_serviceability(
            tms, "tenant-key-a", "560038", ttl_seconds=10, cache=cache
        )
        assert r2.serviceable is True
        assert r2.cached is True
        assert r2.checked_at == r1.checked_at
        assert len(calls) == 1

        # Cache is scoped per key fingerprint (different sandbox tenants).
        r3 = await lookup_pincode_serviceability(
            tms, "tenant-key-b", "560038", ttl_seconds=10, cache=cache
        )
        assert r3.cached is False
        assert len(calls) == 2

        # Expired entry performs a fresh lookup.
        clock.now += 11.0
        r4 = await lookup_pincode_serviceability(
            tms, "tenant-key-a", "560038", ttl_seconds=10, cache=cache
        )
        assert r4.cached is False
        assert len(calls) == 3

        # Malformed pincode never hits TMS.
        r5 = await lookup_pincode_serviceability(
            tms, "tenant-key-a", "40002", ttl_seconds=10, cache=cache
        )
        assert r5.valid is False
        assert r5.serviceable is False
        assert len(calls) == 3
