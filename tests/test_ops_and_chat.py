from __future__ import annotations

import json

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_routes import get_chat_crypto, get_chat_llm_client, get_chat_tms_client
from app.config import get_settings
from app.date_utils import valid_reattempt_dates
from app.db import get_db_session
from app.main import create_app
from app.models import (
    Conversation,
    CustomerOptOut,
    Message,
    PendingWrite,
    Shipment,
    TimelineEvent,
    UsageLog,
)
from app.ops_routes import get_ops_crypto, get_ops_tms_client
from app.pincode_service import clear_pincode_cache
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
            UsageLog(conversation_id="c-ops-1", provider="gemini", model="gemini-3.5-flash-lite", input_tokens=100, output_tokens=20, cost_inr=0.02),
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


async def test_ops_status_filter_matches_visible_conversation_state(
    db_session: AsyncSession,
):
    rows: list[tuple[str, str | None]] = [
        ("S_UNCONTACTED", None),
        ("S_OPEN", "open"),
        ("S_ESC", "escalated"),
        ("S_RESOLVED", "resolved"),
        ("S_OPTED", "opted_out"),
        ("S_CLOSED", "closed_politely"),
    ]
    shipments: list[Shipment] = []
    conversations: list[Conversation] = []
    for idx, (awb, conv_state) in enumerate(rows):
        shipments.append(
            Shipment(
                awb=awb,
                ndr_id=f"NDR-{awb}",
                brand="Snitch",
                reason_code="CUSTOMER_NOT_REACHABLE",
                cod_amount=500,
                preferred_language="en",
                address_json={"city": "Mumbai"},
                # Deliberately keep raw TMS status "open" on every row so the
                # filter proves it uses the visible conversation state.
                status="open",
            )
        )
        if conv_state:
            conversations.append(
                Conversation(
                    id=f"conv-{idx}",
                    awb=awb,
                    state=conv_state,
                    language="en",
                    outcome="no_reply" if conv_state == "escalated" else None,
                )
            )
    db_session.add_all(shipments + conversations)
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-status-filter"
    ) as client:
        expected = {
            "uncontacted": ["S_UNCONTACTED"],
            "open": ["S_OPEN"],
            "escalated": ["S_ESC"],
            "resolved": ["S_RESOLVED"],
            "opted_out": ["S_OPTED"],
            "closed_politely": ["S_CLOSED"],
        }
        for status, awbs in expected.items():
            res = (
                await client.get(f"/api/ops/shipments?conversation_state={status}")
            ).json()
            assert res["total_matching"] == 1
            assert res["count"] == 1
            assert [item["awb"] for item in res["items"]] == awbs
            assert res["items"][0]["conversation_state"] == status

        # Legacy status filter still targets raw TMS shipment.status for old clients
        # and also accepts conversation-only states from recently cached bundles.
        legacy = (await client.get("/api/ops/shipments?status=open")).json()
        assert legacy["total_matching"] == len(rows)
        assert legacy["count"] == len(rows)
        cached = (await client.get("/api/ops/shipments?status=escalated")).json()
        assert cached["total_matching"] == 1
        assert cached["items"][0]["awb"] == "S_ESC"


async def test_ops_close_politely_filter_and_resolve_state(db_session: AsyncSession):
    old_shipment = Shipment(
        awb="S_CP_OLD",
        ndr_id="NDR-CP-OLD",
        brand="Snitch",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=500,
        preferred_language="en",
        address_json={"city": "Mumbai"},
        status="open",
    )
    new_shipment = Shipment(
        awb="S_CP_NEW",
        ndr_id="NDR-CP-NEW",
        brand="Snitch",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=500,
        preferred_language="en",
        address_json={"city": "Mumbai"},
        status="open",
    )
    db_session.add_all(
        [
            old_shipment,
            new_shipment,
            Conversation(
                id="conv-cp-old",
                awb="S_CP_OLD",
                state="resolved",
                outcome="close_politely",
                language="en",
            ),
            Conversation(
                id="conv-cp-new",
                awb="S_CP_NEW",
                state="open",
                language="en",
            ),
        ]
    )
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-close-politely"
    ) as client:
        resolved = await client.post(
            "/api/ops/conversations/conv-cp-new/resolve",
            json={"outcome": "close_politely"},
        )
        assert resolved.status_code == 200
        assert resolved.json()["state"] == "closed_politely"

        for path in (
            "/api/ops/shipments?conversation_state=closed_politely",
            "/api/ops/shipments?status=closed_politely",
        ):
            res = (await client.get(path)).json()
            assert res["total_matching"] == 2
            assert {item["awb"] for item in res["items"]} == {"S_CP_OLD", "S_CP_NEW"}


async def test_ops_no_reply_filter_matches_outcome(db_session: AsyncSession):
    shipments = [
        Shipment(
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand="Snitch",
            reason_code="CUSTOMER_NOT_REACHABLE",
            cod_amount=500,
            preferred_language="en",
            address_json={"city": "Mumbai"},
            status="open",
        )
        for awb in ("S_NR_ESC", "S_NR_RES", "S_OTHER")
    ]
    conversations = [
        Conversation(
            id="conv-nr-esc",
            awb="S_NR_ESC",
            state="escalated",
            outcome="no_reply",
            language="en",
        ),
        Conversation(
            id="conv-nr-res",
            awb="S_NR_RES",
            state="resolved",
            outcome="no_reply",
            language="en",
        ),
        Conversation(
            id="conv-other",
            awb="S_OTHER",
            state="resolved",
            outcome="ops_resolved",
            language="en",
        ),
    ]
    db_session.add_all(shipments + conversations)
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://ops-no-reply"
    ) as client:
        for path in (
            "/api/ops/shipments?conversation_state=no_reply",
            "/api/ops/shipments?status=no_reply",
        ):
            res = (await client.get(path)).json()
            assert res["total_matching"] == 2
            assert {item["awb"] for item in res["items"]} == {"S_NR_ESC", "S_NR_RES"}
            assert all(item["outcome"] == "no_reply" for item in res["items"])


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


async def test_ops_structured_actions_require_confirmation_takeover_and_record_validation(
    db_session: AsyncSession, monkeypatch
):
    monkeypatch.setenv("ENABLE_PINCODE_SERVICEABILITY", "true")
    get_settings.cache_clear()
    clear_pincode_cache()
    crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))

    reattempt_shipment = Shipment(
        awb="OPS_ACT_RE",
        ndr_id="NDR_ACT_RE",
        brand="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=499,
        preferred_language="en",
        address_json={"line1": "Old 1", "landmark": "Old LM", "city": "Mumbai", "pincode": "400001"},
        status="open",
    )
    reattempt_conv = Conversation(
        id="c-act-reattempt",
        awb=reattempt_shipment.awb,
        state="open",
        language="en",
        tms_api_key_enc=crypto.encrypt("ops-act-key-reattempt"),
    )
    address_shipment = Shipment(
        awb="OPS_ACT_ADDR",
        ndr_id="NDR_ACT_ADDR",
        brand="boAt",
        reason_code="ADDRESS_ISSUE",
        cod_amount=599,
        preferred_language="en",
        address_json={"line1": "Old 2", "landmark": "Old LM 2", "city": "Mumbai", "pincode": "400001"},
        status="open",
    )
    address_conv = Conversation(
        id="c-act-address",
        awb=address_shipment.awb,
        state="open",
        language="en",
        tms_api_key_enc=crypto.encrypt("ops-act-key-address"),
    )
    opted_out_shipment = Shipment(
        awb="OPS_ACT_STOP",
        ndr_id="NDR_ACT_STOP",
        brand="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=699,
        preferred_language="en",
        address_json={"city": "Mumbai"},
        status="open",
        phone_hmac=compute_phone_hmac("9000000099", TEST_PEPPER),
    )
    opted_out_conv = Conversation(
        id="c-act-stop",
        awb=opted_out_shipment.awb,
        state="open",
        language="en",
        tms_api_key_enc=crypto.encrypt("ops-act-key-stop"),
    )
    db_session.add_all(
        [
            reattempt_shipment,
            reattempt_conv,
            address_shipment,
            address_conv,
            opted_out_shipment,
            opted_out_conv,
            CustomerOptOut(
                phone_hmac=opted_out_shipment.phone_hmac,
                source_awb=opted_out_shipment.awb,
                tms_opt_out_synced=True,
            ),
        ]
    )
    await db_session.commit()

    writes: list[tuple[str, str | None, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path.startswith("/v1/pincodes/"):
            pincode = path.rsplit("/", 1)[-1]
            if pincode == "999999":
                return httpx.Response(200, json={"valid": True, "serviceable": False})
            return httpx.Response(
                200, json={"valid": True, "serviceable": True, "city": "Mumbai"}
            )
        if request.method == "POST" and path.startswith("/v1/shipments/"):
            writes.append(
                (
                    path,
                    request.headers.get("Idempotency-Key"),
                    json.loads(request.content.decode("utf-8")),
                )
            )
            return httpx.Response(200, json={"ok": True})
        if request.method == "GET" and path.startswith("/v1/shipments/"):
            return httpx.Response(
                200,
                json={
                    "awb": path.split("/")[3],
                    "status": "address_updated",
                    "payment_mode": "PREPAID",
                    "address": {"line1": "Flat 4", "landmark": "Metro Station", "city": "Mumbai", "pincode": "400001"},
                },
            )
        return httpx.Response(404, json={"error": "unexpected"})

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

    try:
        async with tms:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://ops-actions"
            ) as client:
                valid_date = valid_reattempt_dates()[0].isoformat()
                base_reattempt = {
                    "action": "reattempt",
                    "confirmed": True,
                    "date": valid_date,
                    "slot": "morning",
                }

                # Takeover is mandatory even for structured, confirmed actions.
                no_takeover = await client.post(
                    "/api/ops/conversations/c-act-reattempt/actions",
                    json=base_reattempt,
                )
                assert no_takeover.status_code == 409
                assert writes == []

                await client.post(
                    "/api/ops/conversations/c-act-reattempt/takeover",
                    json={"enabled": True, "actor": "fatima"},
                )

                # Explicit confirmation is mandatory.
                unconfirmed = await client.post(
                    "/api/ops/conversations/c-act-reattempt/actions",
                    json={**base_reattempt, "confirmed": False},
                )
                assert unconfirmed.status_code == 400

                # Unsupported/free-form action names are rejected.
                free_form = await client.post(
                    "/api/ops/conversations/c-act-reattempt/actions",
                    json={"action": "ops_resolved", "confirmed": True},
                )
                assert free_form.status_code == 422

                bad_date = await client.post(
                    "/api/ops/conversations/c-act-reattempt/actions",
                    json={**base_reattempt, "date": "1999-01-01"},
                )
                assert bad_date.status_code == 422

                reattempt_res = await client.post(
                    "/api/ops/conversations/c-act-reattempt/actions",
                    json=base_reattempt,
                )
                assert reattempt_res.status_code == 200
                reattempt_body = reattempt_res.json()
                assert reattempt_body["outcome"] == "succeeded"
                assert reattempt_body["confirmed"] is True
                assert reattempt_body["idempotency_key"] == f"ndr-{reattempt_body['action_intent_id']}"
                assert len(writes) == 1
                assert writes[0][0] == "/v1/shipments/OPS_ACT_RE/reattempt"
                assert writes[0][1] == reattempt_body["idempotency_key"]
                assert writes[0][2]["date"] == valid_date
                assert writes[0][2]["slot"] == "morning"
                await db_session.refresh(reattempt_shipment)
                await db_session.refresh(reattempt_conv)
                assert reattempt_shipment.status == "reattempt_scheduled"
                assert reattempt_conv.state == "resolved"
                assert reattempt_conv.outcome == "reattempt"

                # Opted-out customer cannot be manually written even with takeover.
                await client.post(
                    "/api/ops/conversations/c-act-stop/takeover",
                    json={"enabled": True, "actor": "fatima"},
                )
                stopped = await client.post(
                    "/api/ops/conversations/c-act-stop/actions",
                    json={**base_reattempt, "action": "rto", "reason": "refused"},
                )
                assert stopped.status_code == 409
                assert len(writes) == 1

                # Address action: validations + live pincode lookup before write.
                await client.post(
                    "/api/ops/conversations/c-act-address/takeover",
                    json={"enabled": True, "actor": "fatima"},
                )
                malformed_pin = await client.post(
                    "/api/ops/conversations/c-act-address/actions",
                    json={
                        "action": "address",
                        "confirmed": True,
                        "line1": "Flat 4",
                        "landmark": "Metro Station",
                        "city": "Mumbai",
                        "pincode": "123",
                    },
                )
                assert malformed_pin.status_code == 422
                unserviceable = await client.post(
                    "/api/ops/conversations/c-act-address/actions",
                    json={
                        "action": "address",
                        "confirmed": True,
                        "line1": "Flat 4",
                        "landmark": "Metro Station",
                        "city": "Mumbai",
                        "pincode": "999999",
                    },
                )
                assert unserviceable.status_code == 422
                assert "not serviceable" in unserviceable.json()["detail"].lower()
                assert len(writes) == 1

                address_res = await client.post(
                    "/api/ops/conversations/c-act-address/actions",
                    json={
                        "action": "address",
                        "confirmed": True,
                        "line1": "Flat 4",
                        "landmark": "Metro Station",
                        "city": "Mumbai",
                        "pincode": "400001",
                    },
                )
                assert address_res.status_code == 200
                assert address_res.json()["outcome"] == "succeeded"
                assert len(writes) == 2
                assert writes[1][0] == "/v1/shipments/OPS_ACT_ADDR/address"
                assert writes[1][2] == {
                    "line1": "Flat 4",
                    "landmark": "Metro Station",
                    "city": "Mumbai",
                    "pincode": "400001",
                }
                await db_session.refresh(address_shipment)
                assert address_shipment.status == "address_updated"
                assert address_shipment.address_json["pincode"] == "400001"

                # Pincode lookup evidence is recorded without leaking full address fields.
                events = (
                    await db_session.execute(
                        select(TimelineEvent).where(
                            TimelineEvent.awb == address_shipment.awb,
                            TimelineEvent.event_type == "pincode_serviceability_checked",
                        )
                    )
                ).scalars().all()
                assert len(events) == 2
                assert all(e.metadata_json.get("source") == "ops_action" for e in events)
                assert all("line1" not in e.metadata_json for e in events)
                assert {e.metadata_json.get("serviceable") for e in events} == {False, True}

                # RTO requires a reason.
                await client.post(
                    "/api/ops/conversations/c-act-address/takeover",
                    json={"enabled": True, "actor": "fatima"},
                )
                blank_rto = await client.post(
                    "/api/ops/conversations/c-act-address/actions",
                    json={"action": "rto", "confirmed": True, "reason": " "},
                )
                assert blank_rto.status_code == 422
    finally:
        clear_pincode_cache()
        get_settings.cache_clear()
