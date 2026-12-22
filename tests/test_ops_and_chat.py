from __future__ import annotations

import httpx
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_routes import get_chat_crypto, get_chat_llm_client, get_chat_tms_client
from app.db import get_db_session
from app.main import create_app
from app.models import Conversation, CustomerOptOut, Message, PendingWrite, Shipment, UsageLog
from app.ops_routes import get_ops_crypto, get_ops_tms_client
from app.security import CryptoBox, compute_phone_hmac
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER


async def test_ops_metrics_filters_takeover_and_manual_reply_guards(
    db_session: AsyncSession,
):
    crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))
    s1 = Shipment(
        awb="OPS1",
        ndr_id="NDRO1",
        brand="Snitch",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=499,
        phone_hmac=compute_phone_hmac("9000000011", TEST_PEPPER),
        preferred_language="en",
        address_json={"city": "Mumbai"},
        status="reattempt_scheduled",
    )
    s2 = Shipment(
        awb="OPS2",
        ndr_id="NDRO2",
        brand="Mamaearth",
        reason_code="ADDRESS_ISSUE",
        cod_amount=799,
        phone_hmac=compute_phone_hmac("9000000012", TEST_PEPPER),
        preferred_language="hi",
        address_json={"city": "Delhi"},
        status="opted_out",
        opted_out=True,
    )
    c1 = Conversation(
        id="c-ops-1",
        awb="OPS1",
        phone_hmac=s1.phone_hmac,
        state="resolved",
        language="en",
        outcome="reattempt",
        tms_api_key_enc=crypto.encrypt("tenant-key"),
    )
    c2 = Conversation(
        id="c-ops-2",
        awb="OPS2",
        phone_hmac=s2.phone_hmac,
        state="opted_out",
        language="hi",
        outcome="opt_out",
    )
    db_session.add_all(
        [
            s1,
            s2,
            c1,
            c2,
            Message(conversation_id="c-ops-1", sender="agent", text="Hi opener", masked_text="Hi opener"),
            Message(conversation_id="c-ops-2", sender="agent", text="Namaste opener", masked_text="Namaste opener"),
            CustomerOptOut(phone_hmac=s2.phone_hmac, source_awb="OPS2", tms_opt_out_synced=True),
            UsageLog(conversation_id="c-ops-1", provider="gemini", model="gemini-2.5-flash", input_tokens=100, output_tokens=20, cost_inr=0.02),
            PendingWrite(
                action_intent_id="intent-ok-1",
                idempotency_key="ndr-intent-ok-1",
                awb="OPS1",
                ndr_id="NDRO1",
                conversation_id="c-ops-1",
                action="reattempt",
                payload_json={"date": "2026-12-22", "slot": "morning", "note": "ok"},
                status="succeeded",
                attempts=1,
            ),
            PendingWrite(
                action_intent_id="intent-escalated-1",
                idempotency_key="ndr-intent-escalated-1",
                awb="OPS1",
                ndr_id="NDRO1",
                conversation_id="c-ops-1",
                action="reattempt",
                payload_json={"date": "2026-12-22", "slot": "morning", "note": "retry"},
                status="escalated",
                attempts=2,
            ),
        ]
    )
    await db_session.commit()

    seen_retry_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_retry_keys.append(request.headers["Idempotency-Key"])
        return httpx.Response(200, json={"ok": True})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_ops_crypto] = lambda: crypto
    app.dependency_overrides[get_ops_tms_client] = lambda: tms

    async with tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://ops-test"
        ) as client:
            # Metrics
            m = (await client.get("/api/ops/metrics")).json()
            assert m["total_shipments"] == 2
            assert m["total_contacted"] == 2
            assert m["rescued"] == 1
            assert m["rescued_pct"] == 50.0
            assert m["actual_pilot_llm_cost_inr"] == 0.02
            assert m["actual_pilot_infra_cost_inr"] == 0.0
            assert m["actual_pilot_total_cost_inr"] == 0.02
            assert m["actual_llm_cost_per_rescued_inr"] == 0.02
            assert m["actual_cost_per_rescued_inr"] == 0.02
            assert m["whatsapp_session_cost_range_inr"] == [0.35, 0.88]
            # 2 contacted conversations x hypothetical WA session each + actual total
            assert m["projected_whatsapp_cost_per_rescued_inr_low"] == 0.72
            assert m["projected_whatsapp_cost_per_rescued_inr_high"] == 1.78
            assert m["rescue_cost_ceiling_inr"] == 10.0
            assert m["projected_whatsapp_within_ceiling"] is True

            # Filters
            filtered = (await client.get("/api/ops/shipments?brand=Snitch&language=en")).json()
            assert filtered["count"] == 1
            assert filtered["items"][0]["awb"] == "OPS1"

            # Detail
            detail = (await client.get("/api/ops/shipments/OPS1")).json()
            assert detail["pending_writes"][0]["idempotency_key"] == "ndr-intent-escalated-1"

            # Manual ops reply MUST fail before takeover is enabled
            blocked = await client.post("/api/ops/conversations/c-ops-1/messages", json={"text": "Hi"})
            assert blocked.status_code == 409

            # Enable takeover -> ops message succeeds
            t = await client.post(
                "/api/ops/conversations/c-ops-1/takeover",
                json={"enabled": True, "actor": "fatima"},
            )
            assert t.status_code == 200 and t.json()["human_takeover"] is True

            ok_msg = await client.post(
                "/api/ops/conversations/c-ops-1/messages",
                json={"text": "Calling you shortly!", "actor": "fatima"},
            )
            assert ok_msg.status_code == 200 and ok_msg.json()["sender"] == "ops"

            # Even with takeover enabled, opted-out customer MUST remain blocked
            await client.post("/api/ops/conversations/c-ops-2/takeover", json={"enabled": True})
            opt_blocked = await client.post(
                "/api/ops/conversations/c-ops-2/messages",
                json={"text": "Can we retry?"},
            )
            assert opt_blocked.status_code == 409

            # Manual retry reuses ORIGINAL idempotency key
            retried = await client.post("/api/ops/writes/intent-escalated-1/retry")
            assert retried.status_code == 200
            assert retried.json()["outcome"] == "succeeded"
            assert seen_retry_keys == ["ndr-intent-escalated-1"]


async def test_customer_web_chat_uses_shared_orchestrator(db_session: AsyncSession, monkeypatch):
    monkeypatch.setenv("TMS_API_KEY", "dev-tms-key")
    from app.config import get_settings

    get_settings.cache_clear()
    crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))
    s = Shipment(
        awb="CHAT1",
        ndr_id="NDRC1",
        brand="boAt",
        reason_code="COD_NOT_READY",
        cod_amount=1299,
        customer_name="Priya",
        preferred_language="hinglish",
        address_json={"city": "Pune"},
        status="open",
    )
    db_session.add(s)
    await db_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_chat_tms_client] = lambda: tms
    app.dependency_overrides[get_chat_llm_client] = lambda: None
    app.dependency_overrides[get_chat_crypto] = lambda: crypto

    async with tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://chat-test"
        ) as client:
            init = (await client.get("/api/chat/CHAT1")).json()
            assert len(init["messages"]) == 1
            assert init["language"] == "hinglish"

            r1 = (
                await client.post(
                    "/api/chat/CHAT1/messages",
                    json={"text": "Cash nahi tha. Online pay kar sakta hoon kya?"},
                )
            ).json()
            assert r1["state"] == "confirming"

            r2 = (
                await client.post("/api/chat/CHAT1/messages", json={"text": "Haan sahi hai"})
            ).json()
            assert r2["state"] == "resolved"
            assert r2["outcome"] == "prepaid"


async def test_manual_ops_message_masks_pii_and_enforces_anti_promise(db_session: AsyncSession):
    crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))
    s = Shipment(
        awb="OPS_SAFE",
        ndr_id="NDR_OPS_SAFE",
        brand="Snitch",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=599,
        customer_name="Ananya Rao",
        phone_hmac=compute_phone_hmac("9876543210", TEST_PEPPER),
        customer_phone_enc=crypto.encrypt("+91 98765 43210"),
        preferred_language="en",
        address_json={"line1": "Flat 44 MG Road", "landmark": "Metro Gate", "city": "Bengaluru", "pincode": "560001"},
        status="open",
    )
    c = Conversation(
        id="c-ops-safe",
        awb="OPS_SAFE",
        phone_hmac=s.phone_hmac,
        state="open",
        language="en",
        human_takeover=True,
    )
    db_session.add_all([s, c])
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_ops_crypto] = lambda: crypto

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-safe"
    ) as client:
        # Affirmative discount promise must be rejected
        bad = await client.post(
            "/api/ops/conversations/c-ops-safe/messages",
            json={"text": "Sure, we can give you a 10% discount if you accept today."},
        )
        assert bad.status_code == 422

        # Polite refusal explaining policy must be allowed
        ok_refusal = await client.post(
            "/api/ops/conversations/c-ops-safe/messages",
            json={"text": "Sorry Ananya Rao, we cannot offer a discount. Call 987 654 3210 for Flat 44 MG Road."},
        )
        assert ok_refusal.status_code == 200

        detail = (await client.get("/api/ops/shipments/OPS_SAFE")).json()
        masked = detail["messages"][0]["masked_text"]
        assert "Ananya Rao" not in masked
        assert "987 654 3210" not in masked
        assert "Flat 44 MG Road" not in masked


async def test_r24_sql_filters_and_cursor_pagination_find_item_201(db_session: AsyncSession):
    from datetime import datetime, timedelta, timezone

    base_t = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    shipments = []
    convs = []
    for i in range(200):
        awb = f"BULK{i:04d}"
        shipments.append(
            Shipment(
                awb=awb,
                ndr_id=f"NRB{i:04d}",
                brand="Snitch",
                reason_code="CUSTOMER_NOT_REACHABLE",
                cod_amount=500,
                preferred_language="en",
                address_json={"city": "Mumbai"},
                status="open",
                updated_at=base_t - timedelta(minutes=i),
            )
        )
    # 201st (oldest) item is the sole escalated Tamil case!
    target = Shipment(
        awb="BULK_TA_ESC",
        ndr_id="NRB_TA_ESC",
        brand="Mamaearth",
        reason_code="ADDRESS_ISSUE",
        cod_amount=899,
        preferred_language="ta",
        address_json={"city": "Chennai"},
        status="open",
        updated_at=base_t - timedelta(minutes=500),
    )
    shipments.append(target)
    convs.append(
        Conversation(
            id="conv-ta-201",
            awb="BULK_TA_ESC",
            state="escalated",
            outcome="no_reply",
            language="ta",
            updated_at=base_t - timedelta(minutes=500),
        )
    )
    db_session.add_all(shipments + convs)
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-r24"
    ) as client:
        # Filter in SQL must find row 201 even when page limit=200
        res = (await client.get("/api/ops/shipments?language=ta&escalated=true&limit=200")).json()
        assert res["total_matching"] == 1
        assert res["count"] == 1
        assert res["items"][0]["awb"] == "BULK_TA_ESC"

        # Walk all 201 rows via cursor pagination with zero duplicates/omissions
        seen: list[str] = []
        cursor = None
        while True:
            url = f"/api/ops/shipments?limit=50" + (f"&cursor={cursor}" if cursor else "")
            page = (await client.get(url)).json()
            assert page["total_matching"] == 201
            seen.extend(i["awb"] for i in page["items"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        assert len(seen) == 201
        assert len(set(seen)) == 201
        assert "BULK_TA_ESC" in seen


async def test_r25_manual_outcome_without_tms_write_rejected_and_metrics_stay_zero(
    db_session: AsyncSession,
):
    s = Shipment(
        awb="OPS_R25",
        ndr_id="NDR_R25",
        brand="Bewakoof",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=499,
        preferred_language="en",
        address_json={"city": "Pune"},
        status="open",
    )
    c = Conversation(
        id="c-r25",
        awb="OPS_R25",
        state="open",
        language="en",
    )
    db_session.add_all([s, c])
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-r25"
    ) as client:
        # Attempt manual 'reattempt' closure without a confirmed TMS write -> 409!
        blocked = await client.post(
            "/api/ops/conversations/c-r25/resolve",
            json={"outcome": "reattempt"},
        )
        assert blocked.status_code == 409

        # Administrative closure is allowed, but contacted & rescued MUST remain zero!
        ok_admin = await client.post(
            "/api/ops/conversations/c-r25/resolve",
            json={"outcome": "ops_resolved"},
        )
        assert ok_admin.status_code == 200

        m = (await client.get("/api/ops/metrics")).json()
        assert m["total_contacted"] == 0
        assert m["rescued"] == 0
        assert m["rescued_pct"] == 0.0
        assert m["final_delivery_metrics"]["available"] is False
