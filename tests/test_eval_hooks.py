from __future__ import annotations

import httpx
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db_session
from app.eval_routes import get_eval_crypto, get_eval_llm_client, get_eval_tms_client
from app.main import create_app
from app.security import CryptoBox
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
                    "status": "prepaid_requested",
                    "payment_mode": "prepaid" if write_persisted else "COD",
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
