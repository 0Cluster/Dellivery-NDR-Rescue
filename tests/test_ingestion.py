from __future__ import annotations

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_db_session
from app.ingestion import ingest_ndr_event, poll_open_ndrs
from app.main import create_app
from app.models import CustomerOptOut, Shipment, TimelineEvent
from app.security import CryptoBox, compute_phone_hmac, normalize_phone
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER


def _sample_event(awb: str = "DLV500", ndr_id: str = "NDR500", phone: str = "9876543210") -> dict:
    return {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand": "Mamaearth",
        "reason_code": "ADDRESS_ISSUE",
        "courier_remark": "Landmark missing",
        "attempt_no": 1,
        "attempted_at": "2026-12-21T10:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 699,
        "customer": {"name": "Asha", "phone": phone, "preferred_language": "hi"},
        "address": {"line1": "12 MG Road", "city": "Delhi", "pincode": "110016"},
        "items": [{"sku": "SKU1", "name": "Serum", "qty": 1}],
    }


def test_phone_normalization_and_hmac_consistency():
    assert normalize_phone("+91 98765-43210") == "9876543210"
    assert normalize_phone("09876543210") == "9876543210"
    assert compute_phone_hmac("+91 98765-43210", TEST_PEPPER) == compute_phone_hmac(
        "9876543210", TEST_PEPPER
    )


async def test_ingest_dedupes_and_suppresses_permanently_opted_out_customer(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    phone_hmac = compute_phone_hmac("9876543210", TEST_PEPPER)
    db_session.add(CustomerOptOut(phone_hmac=phone_hmac, source_awb="DLV001", tms_opt_out_synced=True))
    await db_session.commit()

    ev = _sample_event(awb="DLV501", ndr_id="NDR501", phone="+91 98765-43210")
    first = await ingest_ndr_event(
        db_session, ev, source="webhook", pepper=TEST_PEPPER, crypto=crypto_box
    )
    second = await ingest_ndr_event(
        db_session, ev, source="poll", pepper=TEST_PEPPER, crypto=crypto_box
    )

    assert first.inserted is True
    assert first.suppressed_opt_out is True
    assert second.duplicate is True
    assert second.inserted is False

    shipment = await db_session.get(Shipment, "DLV501")
    assert shipment is not None
    assert shipment.opted_out is True
    assert shipment.status == "opted_out"
    # Raw phone must NOT be stored plaintext
    assert shipment.customer_phone_enc is not None
    assert "9876543210" not in shipment.customer_phone_enc
    assert crypto_box.decrypt(shipment.customer_phone_enc) == "+91 98765-43210"

    events = (
        await db_session.execute(
            select(TimelineEvent.event_type).where(TimelineEvent.awb == "DLV501")
        )
    ).scalars().all()
    assert events == ["outreach_suppressed_opt_out"]


async def test_poll_open_ndrs_handles_pagination_and_duplicates(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    ev1 = _sample_event(awb="DLV601", ndr_id="NDR601", phone="9111111111")
    ev2 = _sample_event(awb="DLV602", ndr_id="NDR602", phone="9222222222")

    # Pre-seed ev1 via webhook so poll must treat it as duplicate
    await ingest_ndr_event(db_session, ev1, source="webhook", pepper=TEST_PEPPER, crypto=crypto_box)

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        if page == 1:
            return httpx.Response(200, json={"items": [ev1], "next_page": 2})
        return httpx.Response(200, json={"items": [ev2], "next_page": None})

    client = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with client:
        summary = await poll_open_ndrs(
            db_session, client, api_key="tenant-1", pepper=TEST_PEPPER, crypto=crypto_box
        )

    assert summary.fetched == 2
    assert summary.inserted == 1
    assert summary.duplicate == 1


async def test_health_and_webhook_endpoints(db_session: AsyncSession):
    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        h = await client.get("/health")
        assert h.status_code == 200
        assert h.json()["status"] == "ok"
        features = h.json()["features"]
        assert isinstance(features["pincode_serviceability"], bool)
        assert isinstance(features["eval_hooks"], bool)
        assert isinstance(features["voice_fallback"], bool)
        llm = h.json()["llm"]
        assert llm["provider"] == "gemini"
        assert llm["model"] == "gemini-3.5-flash-lite"

        payload = {"event": "ndr.created", "data": _sample_event(awb="DLV701", ndr_id="NDR701")}
        r1 = await client.post("/webhooks/tms", json=payload)
        assert r1.status_code == 200
        assert r1.json()["status"] == "ingested"

        r2 = await client.post("/webhooks/tms", json=payload)
        assert r2.status_code == 200
        assert r2.json()["status"] == "duplicate"


async def test_r18_proactive_opener_and_awb_collision_detection(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    from app.ingestion import AWBCollisionError
    from app.models import Conversation, Message
    from app.orchestrator import get_or_create_conversation
    from app.scheduler import send_pending_openers

    ev = _sample_event(awb="DLV_R18", ndr_id="NDR_R18", phone="9333333333")
    res = await ingest_ndr_event(
        db_session, ev, source="webhook", pepper=TEST_PEPPER, crypto=crypto_box
    )
    assert res.inserted is True
    s = await db_session.get(Shipment, "DLV_R18")
    assert s is not None and s.outreach_status == "pending"

    # Proactive opener runs WITHOUT waiting for any customer page visit
    sent_awbs = await send_pending_openers(db_session, tms_api_key="k1", crypto=crypto_box)
    assert sent_awbs == ["DLV_R18"]
    await db_session.refresh(s)
    assert s.outreach_status == "sent"
    assert s.first_opener_at is not None

    # Running opener sweep again + chat open must create NO second conversation or opener!
    assert await send_pending_openers(db_session, tms_api_key="k1", crypto=crypto_box) == []
    _, dup_turn = await get_or_create_conversation(db_session, s, channel="web_chat", crypto=crypto_box)
    assert dup_turn is None
    convs = (await db_session.execute(select(Conversation).where(Conversation.awb == "DLV_R18"))).scalars().all()
    assert len(convs) == 1
    msgs = (await db_session.execute(select(Message).where(Message.conversation_id == convs[0].id))).scalars().all()
    assert len(msgs) == 1

    # Different ndr_id for same AWB must surface AWBCollisionError explicitly!
    ev_collision = _sample_event(awb="DLV_R18", ndr_id="NDR_R18_DIFFERENT", phone="9333333333")
    import pytest

    with pytest.raises(AWBCollisionError):
        await ingest_ndr_event(
            db_session, ev_collision, source="poll", pepper=TEST_PEPPER, crypto=crypto_box
        )
