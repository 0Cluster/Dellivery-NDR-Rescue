from __future__ import annotations

from datetime import timedelta

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.date_utils import today_ist
from app.db import get_db_session
from app.eval_routes import get_eval_crypto, get_eval_llm_client, get_eval_tms_client
from app.main import create_app
from app.models import Conversation, PendingWrite, Shipment
from app.security import CryptoBox, key_fingerprint
from app.tms_client import PerKeyRateLimiter, TMSClient


async def test_eval_hooks_contract_scoped_key_and_dropped_write_reconciliation(
    db_session: AsyncSession, monkeypatch
):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    get_settings.cache_clear()

    seen_auth_headers: list[str] = []
    seen_idem_keys: list[str] = []
    write_persisted = False

    async def fake_sleep(_: float) -> None:
        return None

    def tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_persisted
        seen_auth_headers.append(request.headers.get("Authorization", ""))
        if request.method == "GET" and request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "ndr_id": "NDR_EVAL_1",
                            "awb": "AWB_EVAL_1",
                            "brand": "Snitch",
                            "reason_code": "COD_NOT_READY",
                            "cod_amount": 999,
                            "customer": {"name": "Amit", "phone": "9876500001", "preferred_language": "en"},
                            "address": {"line1": "10 Main St", "city": "Mumbai", "pincode": "400001"},
                        }
                    ],
                    "next_page": None,
                },
            )
        if request.method == "POST" and request.url.path == "/v1/shipments/AWB_EVAL_1/payment-mode":
            seen_idem_keys.append(request.headers["Idempotency-Key"])
            write_persisted = True
            # Simulate dropped response after server-side commit!
            raise httpx.ReadTimeout("dropped", request=request)
        if request.method == "GET" and request.url.path == "/v1/shipments/AWB_EVAL_1":
            return httpx.Response(
                200,
                json={
                    "awb": "AWB_EVAL_1",
                    "status": "NDR",
                    "payment_mode": "PREPAID_PENDING" if write_persisted else "COD",
                    "payment_link": (
                        "https://pay.dellivery.example/AWB_EVAL_1" if write_persisted else None
                    ),
                    "timeline": [],
                },
            )
        return httpx.Response(404)

    test_tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(tms_handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    test_crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_eval_tms_client] = lambda: test_tms
    app.dependency_overrides[get_eval_llm_client] = lambda: None
    app.dependency_overrides[get_eval_crypto] = lambda: test_crypto

    async with test_tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval-test"
        ) as client:
            start = await client.post(
                "/api/eval/conversations",
                json={"awb": "AWB_EVAL_1", "tms_api_key": "tenant-eval-secret-key"},
            )
            assert start.status_code == 200
            start_json = start.json()
            assert "conversation_id" in start_json
            assert isinstance(start_json["messages"], list) and len(start_json["messages"]) == 1
            assert "text" in start_json["messages"][0]

            conv_id = start_json["conversation_id"]
            r1 = await client.post(
                f"/api/eval/conversations/{conv_id}/messages",
                json={"text": "Send me a UPI link, I will pay online"},
            )
            assert r1.status_code == 200
            assert len(r1.json()["messages"]) == 1

            r2 = await client.post(
                f"/api/eval/conversations/{conv_id}/messages",
                json={"text": "Yes, correct"},
            )
            assert r2.status_code == 200
            assert "prepaid" in r2.json()["messages"][0]["text"].lower()

    # ALWAYS used the request's tms_api_key, never a global env key
    assert all(h == "Bearer tenant-eval-secret-key" for h in seen_auth_headers)
    # Reused the exact same Idempotency-Key across retry
    assert len(seen_idem_keys) == 2
    assert len(set(seen_idem_keys)) == 1


async def test_eval_hooks_reattempt_dropped_response_reconciles_real_next_attempt_shape(
    db_session: AsyncSession, monkeypatch
):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    get_settings.cache_clear()

    today = today_ist()
    if (today + timedelta(days=1)).weekday() == 6:
        phrase, target_date, target_slot = "Please deliver today evening", today, "evening"
    else:
        phrase, target_date, target_slot = (
            "Please deliver tomorrow morning",
            today + timedelta(days=1),
            "morning",
        )

    seen_idem_keys: list[str] = []
    write_persisted = False

    async def fake_sleep(_: float) -> None:
        return None

    def tms_handler(request: httpx.Request) -> httpx.Response:
        nonlocal write_persisted
        if request.method == "GET" and request.url.path == "/v1/ndr":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": "NDR_EVAL_REATTEMPT",
                            "awb": "AWB_EVAL_REATTEMPT",
                            "brand": "Bewakoof",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "cod_amount": 499,
                            "customer": {
                                "name": "Asha",
                                "phone": "9876500099",
                                "preferred_language": "en",
                            },
                            "address": {
                                "line1": "Old Lane",
                                "city": "Mumbai",
                                "pincode": "400001",
                            },
                        }
                    ],
                    "next_page": None,
                },
            )
        if request.method == "POST" and request.url.path.endswith(
            "/v1/shipments/AWB_EVAL_REATTEMPT/reattempt"
        ):
            seen_idem_keys.append(request.headers["Idempotency-Key"])
            write_persisted = True
            raise httpx.ReadTimeout("dropped response after commit", request=request)
        if request.method == "GET" and request.url.path == "/v1/shipments/AWB_EVAL_REATTEMPT":
            return httpx.Response(
                200,
                json={
                    "awb": "AWB_EVAL_REATTEMPT",
                    "status": "REATTEMPT_SCHEDULED" if write_persisted else "NDR",
                    "next_attempt": (
                        {"date": target_date.isoformat(), "slot": target_slot}
                        if write_persisted
                        else None
                    ),
                    "timeline": (
                        [
                            {
                                "at": "2026-12-24T00:00:00Z",
                                "event": "REATTEMPT_SCHEDULED",
                                "detail": f"{target_date.isoformat()} {target_slot}",
                            }
                        ]
                        if write_persisted
                        else []
                    ),
                },
            )
        return httpx.Response(404)

    test_tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(tms_handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    test_crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))
    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_eval_tms_client] = lambda: test_tms
    app.dependency_overrides[get_eval_llm_client] = lambda: None
    app.dependency_overrides[get_eval_crypto] = lambda: test_crypto

    async with test_tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval-test"
        ) as client:
            start = await client.post(
                "/api/eval/conversations",
                json={"awb": "AWB_EVAL_REATTEMPT", "tms_api_key": "tenant-reattempt-key"},
            )
            assert start.status_code == 200
            cid = start.json()["conversation_id"]
            r1 = await client.post(
                f"/api/eval/conversations/{cid}/messages", json={"text": phrase}
            )
            r1.raise_for_status()
            assert r1.json()["messages"]
            r2 = await client.post(
                f"/api/eval/conversations/{cid}/messages", json={"text": "Yes, correct"}
            )
            r2.raise_for_status()
            reply = r2.json()["messages"][0]["text"].lower()
            assert "done" in reply or "re-attempt" in reply

    assert write_persisted is True
    assert len(seen_idem_keys) == 2 and len(set(seen_idem_keys)) == 1

    rows = (await db_session.execute(select(PendingWrite))).scalars().all()
    assert len(rows) == 1
    assert rows[0].action == "reattempt"
    assert rows[0].status == "reconciled"
    assert rows[0].idempotency_key == seen_idem_keys[0]


async def test_eval_start_binds_unowned_shipment_and_rejects_cross_tenant(
    db_session: AsyncSession, monkeypatch
):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
    get_settings.cache_clear()

    async def fake_sleep(_: float) -> None:
        return None

    def tms_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/ndr":
            requested_awb = request.url.params.get("awb") or ""
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "ndr_id": f"NDR_{requested_awb}",
                            "awb": requested_awb,
                            "brand": "Bewakoof",
                            "reason_code": "CUSTOMER_NOT_REACHABLE",
                            "cod_amount": 499,
                            "customer": {
                                "name": "Asha",
                                "phone": "9876500111",
                                "preferred_language": "en",
                            },
                            "address": {
                                "line1": "Old Lane",
                                "city": "Mumbai",
                                "pincode": "400001",
                            },
                        }
                    ],
                    "next_page": None,
                },
            )
        return httpx.Response(404)

    test_tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(tms_handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=fake_sleep,
        max_retries=1,
    )
    test_crypto = CryptoBox(Fernet.generate_key().decode("utf-8"))

    bind_awb = "AWB_TENANT_BIND"
    db_session.add(
        Shipment(
            awb=bind_awb,
            ndr_id=f"NDR_{bind_awb}",
            brand="Bewakoof",
            reason_code="CUSTOMER_NOT_REACHABLE",
            cod_amount=499,
            status="open",
            tms_tenant_ref=None,
        )
    )
    conv_awb = "AWB_TENANT_CONV"
    db_session.add(
        Shipment(
            awb=conv_awb,
            ndr_id=f"NDR_{conv_awb}",
            brand="Bewakoof",
            reason_code="CUSTOMER_NOT_REACHABLE",
            cod_amount=499,
            status="open",
            tms_tenant_ref=None,
        )
    )
    db_session.add(
        Conversation(
            awb=conv_awb,
            channel="eval",
            state="open",
            language="en",
            collected_json={},
            tms_api_key_enc=test_crypto.encrypt("tenant-a-key"),
        )
    )
    await db_session.commit()

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_eval_tms_client] = lambda: test_tms
    app.dependency_overrides[get_eval_llm_client] = lambda: None
    app.dependency_overrides[get_eval_crypto] = lambda: test_crypto

    async with test_tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval-test"
        ) as client:
            # First eval tenant binds an unowned (webhook-origin) shipment.
            r1 = await client.post(
                "/api/eval/conversations",
                json={"awb": bind_awb, "tms_api_key": "tenant-a-key"},
            )
            assert r1.status_code == 200
            shipment = await db_session.get(Shipment, bind_awb)
            assert shipment is not None
            assert shipment.tms_tenant_ref == key_fingerprint("tenant-a-key")

            # Another tenant cannot reuse it.
            r2 = await client.post(
                "/api/eval/conversations",
                json={"awb": bind_awb, "tms_api_key": "tenant-b-key"},
            )
            assert r2.status_code == 409

            # Existing conversation bound to tenant A's key blocks tenant B,
            # and the unowned shipment remains unbound on rejection.
            r3 = await client.post(
                "/api/eval/conversations",
                json={"awb": conv_awb, "tms_api_key": "tenant-b-key"},
            )
            assert r3.status_code == 409
            conv_shipment = await db_session.get(Shipment, conv_awb)
            assert conv_shipment is not None and conv_shipment.tms_tenant_ref is None


async def test_eval_hooks_disabled_returns_404(db_session: AsyncSession, monkeypatch):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", "false")
    get_settings.cache_clear()
    try:
        app = create_app()

        async def override_db():
            yield db_session

        app.dependency_overrides[get_db_session] = override_db
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://eval-test"
        ) as client:
            resp = await client.post(
                "/api/eval/conversations",
                json={"awb": "AWB1", "tms_api_key": "k1"},
            )
            assert resp.status_code == 404
    finally:
        monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
        get_settings.cache_clear()
