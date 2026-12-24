from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, PendingWrite, Shipment, TimelineEvent
from app.tms_client import PerKeyRateLimiter, TMSClient
from app.write_executor import execute_confirmed_action, retry_pending_write


async def _seed_shipment(session: AsyncSession, awb: str = "DLV100", ndr_id: str = "NDR100") -> Shipment:
    shipment = Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand="Bewakoof",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=499,
        status="open",
    )
    session.add(shipment)
    await session.commit()
    return shipment


async def test_dropped_response_reuses_key_reconciles_and_writes_once(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLV200", ndr_id="NDR200")

    # Simulated TMS state: write succeeds server-side, response ALWAYS dropped!
    tms_writes: dict[str, dict] = {}
    seen_keys: list[str] = []
    get_shipment_calls = 0

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_shipment_calls
        if request.method == "POST" and request.url.path == "/v1/shipments/DLV200/reattempt":
            idem_key = request.headers["Idempotency-Key"]
            seen_keys.append(idem_key)
            if idem_key not in tms_writes:
                tms_writes[idem_key] = {"date": "2026-12-22", "slot": "afternoon"}
            # Drop the response every time even though the TMS persisted the write!
            raise httpx.ReadTimeout("connection lost after server commit", request=request)

        if request.method == "GET" and request.url.path == "/v1/shipments/DLV200":
            get_shipment_calls += 1
            return httpx.Response(
                200,
                json={
                    "awb": "DLV200",
                    "status": "reattempt_scheduled",
                    "reattempt": {"date": "2026-12-22", "slot": "afternoon"},
                    "timeline": [{"event": "reattempt_scheduled", "date": "2026-12-22", "slot": "afternoon"}],
                },
            )
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=2,
    )

    async with client:
        result = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV200",
            ndr_id="NDR200",
            action="reattempt",
            payload={"date": "2026-12-22", "slot": "afternoon", "note": "confirmed"},
            api_key="tenant-key-1",
        )

    assert result is not None
    assert result.outcome == "reconciled"
    assert result.reconciled is True
    assert result.confirmed is True
    # Every retry reused the EXACT same Idempotency-Key
    assert len(seen_keys) == 3
    assert len(set(seen_keys)) == 1
    assert seen_keys[0] == result.idempotency_key
    # TMS persisted exactly ONE logical write
    assert len(tms_writes) == 1
    # Mandatory GET /v1/shipments/{awb} reconciliation executed
    assert get_shipment_calls == 1

    pw = await db_session.get(PendingWrite, result.action_intent_id)
    assert pw is not None and pw.status == "reconciled"
    shipment = await db_session.get(Shipment, "DLV200")
    assert shipment is not None and shipment.status == "reattempt_scheduled"
    assert shipment.last_reconciled_at is not None

    events = (
        await db_session.execute(
            select(TimelineEvent.event_type).where(TimelineEvent.awb == "DLV200")
        )
    ).scalars().all()
    assert "tms_write_started" in events
    assert "tms_write_reconciled" in events


_REAL_SANDBOX_WRITES = [
    pytest.param(
        "reattempt",
        {"date": "2026-12-24", "slot": "morning", "note": "confirmed"},
        lambda awb: {
            "awb": awb,
            "brand": "Wakefit",
            "status": "REATTEMPT_SCHEDULED",
            "payment_mode": "COD",
            "cod_amount": 399,
            "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
            "next_attempt": {"date": "2026-12-24", "slot": "morning"},
            "opted_out": False,
            "timeline": [
                {"at": "2026-12-23T15:33:18.499Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"},
                {"at": "2026-12-23T15:33:19.144Z", "event": "REATTEMPT_SCHEDULED", "detail": "2026-12-24 morning: confirmed"},
            ],
        },
        id="reattempt-next_attempt",
    ),
    pytest.param(
        "address",
        {
            "line1": "42 Test Lane",
            "landmark": "Near Park",
            "city": "Mumbai",
            "pincode": "400013",
        },
        lambda awb: {
            "awb": awb,
            "brand": "Wakefit",
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 399,
            "address": {
                "line1": "42 Test Lane",
                "landmark": "Near Park",
                "city": "Mumbai",
                "pincode": "400013",
            },
            "next_attempt": None,
            "opted_out": False,
            "timeline": [
                {"at": "2026-12-23T15:33:35.270Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"},
                {"at": "2026-12-23T15:33:35.344Z", "event": "ADDRESS_UPDATED", "detail": "42 Test Lane, 400013"},
            ],
        },
        id="address-updated",
    ),
    pytest.param(
        "payment_mode",
        {"mode": "prepaid"},
        lambda awb: {
            "awb": awb,
            "brand": "Wakefit",
            "status": "NDR",
            "payment_mode": "PREPAID_PENDING",
            "payment_link": f"https://pay.dellivery.example/{awb}",
            "cod_amount": 399,
            "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
            "next_attempt": None,
            "opted_out": False,
            "timeline": [
                {"at": "2026-12-23T15:33:35.590Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"},
                {"at": "2026-12-23T15:33:35.645Z", "event": "PAYMENT_LINK_SENT", "detail": f"https://pay.dellivery.example/{awb}"},
            ],
        },
        id="payment-prepaid_pending",
    ),
    pytest.param(
        "rto",
        {"reason": "customer_refused"},
        lambda awb: {
            "awb": awb,
            "brand": "Wakefit",
            "status": "RTO_CONFIRMED",
            "payment_mode": "COD",
            "cod_amount": 399,
            "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
            "next_attempt": None,
            "opted_out": False,
            "timeline": [
                {"at": "2026-12-23T15:33:35.921Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"},
                {"at": "2026-12-23T15:33:35.999Z", "event": "RTO_CONFIRMED", "detail": "customer_refused"},
            ],
        },
        id="rto-confirmed",
    ),
    pytest.param(
        "opt_out",
        {},
        lambda awb: {
            "awb": awb,
            "brand": "Wakefit",
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 399,
            "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
            "next_attempt": None,
            "opted_out": True,
            "timeline": [
                {"at": "2026-12-23T15:33:36.255Z", "event": "DELIVERY_FAILED", "detail": "CUSTOMER_NOT_REACHABLE"},
                {"at": "2026-12-23T15:33:36.335Z", "event": "CUSTOMER_OPTED_OUT", "detail": ""},
            ],
        },
        id="opt-out",
    ),
]


@pytest.mark.parametrize("action,payload,shipment_builder", _REAL_SANDBOX_WRITES)
async def test_real_sandbox_shapes_reconcile_after_dropped_response(
    db_session: AsyncSession, action: str, payload: dict, shipment_builder
):
    awb = f"DLVREAL_{action.upper()}"
    ndr_id = f"NDRREAL_{action.upper()}"
    await _seed_shipment(db_session, awb=awb, ndr_id=ndr_id)

    async def fake_sleep(_: float) -> None:
        return None

    seen_keys: list[str] = []
    get_calls = 0
    shipment_state = shipment_builder(awb)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_calls
        if request.method == "POST":
            seen_keys.append(request.headers["Idempotency-Key"])
            # Server applied the write, but the response is lost on every attempt.
            raise httpx.ReadTimeout("dropped", request=request)
        if request.method == "GET" and request.url.path == f"/v1/shipments/{awb}":
            get_calls += 1
            return httpx.Response(200, json=shipment_state)
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    async with client:
        result = await execute_confirmed_action(
            db_session,
            client,
            awb=awb,
            ndr_id=ndr_id,
            action=action,
            payload=payload,
            api_key="tenant-key-1",
        )

    assert result is not None
    assert result.outcome == "reconciled", (action, result)
    assert result.reconciled is True and result.confirmed is True
    assert len(seen_keys) == 2 and len(set(seen_keys)) == 1
    assert seen_keys[0] == result.idempotency_key
    assert get_calls == 1

    pw = await db_session.get(PendingWrite, result.action_intent_id)
    assert pw is not None and pw.status == "reconciled"
    shipment = await db_session.get(Shipment, awb)
    assert shipment is not None and shipment.last_reconciled_at is not None


async def test_real_sandbox_reattempt_reconciliation_rejects_wrong_slot(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLVREAL_BADSLOT", ndr_id="NDRREAL_BADSLOT")

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("dropped", request=request)
        return httpx.Response(
            200,
            json={
                "awb": "DLVREAL_BADSLOT",
                "status": "REATTEMPT_SCHEDULED",
                "next_attempt": {"date": "2026-12-24", "slot": "evening"},
                "timeline": [],
            },
        )

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    async with client:
        res = await execute_confirmed_action(
            db_session,
            client,
            awb="DLVREAL_BADSLOT",
            ndr_id="NDRREAL_BADSLOT",
            action="reattempt",
            payload={"date": "2026-12-24", "slot": "morning", "note": "confirmed"},
            api_key="tenant-key-1",
        )
    assert res is not None
    assert res.outcome == "escalated"
    assert res.confirmed is False


async def test_two_distinct_confirmed_actions_with_identical_payload_get_distinct_keys(
    db_session: AsyncSession,
):
    await _seed_shipment(db_session, awb="DLV201", ndr_id="NDR201")
    recorded_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_keys.append(request.headers["Idempotency-Key"])
        return httpx.Response(200, json={"ok": True})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    payload = {"date": "2026-12-22", "slot": "afternoon", "note": "confirmed"}
    async with client:
        r1 = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV201",
            ndr_id="NDR201",
            action="reattempt",
            payload=payload,
            api_key="tenant-key-1",
        )
        r2 = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV201",
            ndr_id="NDR201",
            action="reattempt",
            payload=payload,
            api_key="tenant-key-1",
        )

    assert r1 is not None and r2 is not None
    assert r1.action_intent_id != r2.action_intent_id
    assert r1.idempotency_key != r2.idempotency_key
    assert recorded_keys == [r1.idempotency_key, r2.idempotency_key]


async def test_unresolved_ambiguous_write_escalates_without_replacement_key(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLV202", ndr_id="NDR202")
    seen_keys: list[str] = []

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen_keys.append(request.headers["Idempotency-Key"])
            return httpx.Response(504, json={"error": "gateway_timeout"})
        if request.method == "GET":
            # Shipment still looks open — cannot confirm write landed
            return httpx.Response(200, json={"awb": "DLV202", "status": "open", "timeline": []})
        return httpx.Response(404)

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    async with client:
        res = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV202",
            ndr_id="NDR202",
            action="reattempt",
            payload={"date": "2026-12-22", "slot": "morning", "note": "confirmed"},
            api_key="tenant-key-1",
        )

    assert res is not None
    assert res.outcome == "escalated"
    assert res.confirmed is False

    # Only ONE pending_writes row (no replacement action created!)
    rows = (await db_session.execute(select(PendingWrite))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "escalated"
    assert len(set(seen_keys)) == 1

    # Manual ops retry reuses the EXACT SAME original idempotency key
    def succeed_handler(request: httpx.Request) -> httpx.Response:
        seen_keys.append(request.headers["Idempotency-Key"])
        return httpx.Response(200, json={"ok": True})

    retry_client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(succeed_handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with retry_client:
        retried = await retry_pending_write(
            db_session, retry_client, res.action_intent_id, api_key="tenant-key-1"
        )
    assert retried.outcome == "succeeded"
    assert retried.idempotency_key == res.idempotency_key
    assert len(set(seen_keys)) == 1


async def test_atomic_conversation_state_guard_prevents_double_action_intent(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLV203", ndr_id="NDR203")
    conv = Conversation(id="conv-1", awb="DLV203", state="confirming", language="en")
    db_session.add(conv)
    await db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with client:
        first = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV203",
            ndr_id="NDR203",
            action="payment_mode",
            payload={"mode": "prepaid"},
            api_key="tenant-key-1",
            conversation_id="conv-1",
            expected_conversation_state="confirming",
        )
        second = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV203",
            ndr_id="NDR203",
            action="payment_mode",
            payload={"mode": "prepaid"},
            api_key="tenant-key-1",
            conversation_id="conv-1",
            expected_conversation_state="confirming",
        )

    assert first is not None and first.confirmed is True
    assert second is None
    rows = (await db_session.execute(select(PendingWrite))).scalars().all()
    assert len(rows) == 1


async def test_r14_address_reconciliation_rejects_same_pincode_wrong_landmark(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLV_R14", ndr_id="NDR_R14")

    async def fake_sleep(_: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            raise httpx.ReadTimeout("dropped", request=request)
        return httpx.Response(
            200,
            json={
                "awb": "DLV_R14",
                "status": "address_updated",
                "address": {
                    "line1": "Flat 302, Shanti Apartments",
                    "landmark": "WRONG OLD LANDMARK",
                    "city": "Bengaluru",
                    "pincode": "560038",
                },
                "timeline": [{"event": "address_updated", "pincode": "560038"}],
            },
        )

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    async with client:
        res = await execute_confirmed_action(
            db_session,
            client,
            awb="DLV_R14",
            ndr_id="NDR_R14",
            action="address",
            payload={
                "line1": "Flat 302, Shanti Apartments",
                "landmark": "SBI ATM",
                "city": "Bengaluru",
                "pincode": "560038",
            },
            api_key="tenant-key-1",
        )
    assert res is not None
    assert res.outcome == "escalated"
    assert res.confirmed is False


async def test_r16_ops_retry_finalizes_escalated_conversation_and_recovery(db_session: AsyncSession):
    await _seed_shipment(db_session, awb="DLV_R16", ndr_id="NDR_R16")
    conv = Conversation(id="conv-r16", awb="DLV_R16", state="escalated", outcome="escalated", language="en")
    pw = PendingWrite(
        action_intent_id="intent-r16",
        idempotency_key="ndr-intent-r16",
        awb="DLV_R16",
        ndr_id="NDR_R16",
        conversation_id="conv-r16",
        action="reattempt",
        payload_json={"date": "2026-12-24", "slot": "morning", "note": "confirmed"},
        status="escalated",
        attempts=2,
    )
    db_session.add_all([conv, pw])
    await db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with client:
        res = await retry_pending_write(db_session, client, "intent-r16", api_key="tenant-key-1")
    assert res.outcome == "succeeded"
    await db_session.refresh(conv)
    assert conv.state == "resolved"
    assert conv.outcome == "reattempt"
    assert conv.resolved_at is not None
