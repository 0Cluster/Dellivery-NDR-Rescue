from __future__ import annotations

import json
from typing import Any

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.brand_configs import seed_brand_configs
from app.db import get_db_session
from app.llm_client import GeminiClient, LLMDecision
from app.main import create_app
from app.models import (
    BrandConfig,
    Conversation,
    Shipment,
    TimelineEvent,
)
from app.orchestrator import handle_customer_message, start_conversation
from app.security import CryptoBox, compute_phone_hmac
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER


class RecordingMockLLM:
    def __init__(self, decision: LLMDecision | None = None):
        self.decision = decision
        self.contexts: list[dict[str, Any]] = []

    async def classify(self, masked_context: dict[str, Any]) -> LLMDecision | None:
        self.contexts.append(json.loads(json.dumps(masked_context)))
        return self.decision


def _make_shipment(
    awb: str,
    ndr_id: str,
    *,
    brand: str,
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    phone: str = "9876543210",
    lang: str | None = "en",
    crypto: CryptoBox | None = None,
) -> Shipment:
    return Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand=brand,
        reason_code=reason_code,
        cod_amount=599,
        customer_name="Rohan Verma",
        customer_phone_enc=crypto.encrypt(phone) if crypto else None,
        phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
        preferred_language=lang,
        address_json={"line1": "99 Old Street", "city": "Bengaluru", "pincode": "560001"},
        status="open",
    )


def _recording_tms(calls: list[dict[str, Any]]) -> TMSClient:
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
        if request.method == "GET":
            return httpx.Response(200, json={"status": "NDR", "timeline": []})
        return httpx.Response(200, json={"ok": True})

    return TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )


async def test_brand_configs_seeded_idempotently_for_all_ten_brands(
    db_session: AsyncSession,
):
    rows = (await db_session.execute(select(BrandConfig))).scalars().all()
    assert len(rows) == 10
    by_brand = {r.brand: r for r in rows}

    assert "Wakefit" in by_brand
    assert "payment_mode" not in by_brand["Wakefit"].allowed_actions_json
    assert "opt_out" in by_brand["Wakefit"].allowed_actions_json
    assert "prepaid" in (by_brand["Wakefit"].escalation_note or "").lower()

    snitch = by_brand["Snitch"]
    assert snitch.tone == "casual_friendly"
    assert set(snitch.languages_json) == {"en", "hinglish"}
    assert by_brand["Mamaearth"].tone == "warm_empathetic"

    inserted_again = await seed_brand_configs(db_session)
    assert inserted_again == 0
    assert (
        await db_session.execute(select(BrandConfig))
    ).scalars().all().__len__() == 10


async def test_brand_config_ops_api_list_get_and_validated_update(
    db_session: AsyncSession,
):
    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://brand-api-test"
    ) as client:
        listing = await client.get("/api/ops/brand-configs")
        assert listing.status_code == 200
        data = listing.json()
        assert data["count"] == 10
        assert "payment_mode" in data["actions"]
        assert data["languages"] == ["en", "hinglish", "hi", "ta"]

        detail = await client.get("/api/ops/brand-configs/snitch")
        assert detail.status_code == 200
        assert detail.json()["tone"] == "casual_friendly"

        updated = await client.put(
            "/api/ops/brand-configs/Snitch",
            json={
                "tone": "premium_friendly",
                "allowed_actions": ["reattempt", "address", "rto", "prepaid"],
                "languages": ["en", "hinglish", "hi"],
                "escalation_note": "Escalate offline exchanges to ops.",
            },
        )
        assert updated.status_code == 200
        body = updated.json()
        assert body["brand"] == "Snitch"
        assert body["tone"] == "premium_friendly"
        assert set(body["allowed_actions"]) == {
            "reattempt",
            "address",
            "rto",
            "payment_mode",
            "opt_out",
        }
        assert body["languages"] == ["en", "hinglish", "hi"]
        assert body["escalation_note"] == "Escalate offline exchanges to ops."

        # Persisted and case-insensitive lookup
        refetched = await client.get("/api/ops/brand-configs/SNITCH")
        assert refetched.status_code == 200
        assert refetched.json()["tone"] == "premium_friendly"

        # Invalid action / language / empty fields rejected
        bad_action = await client.put(
            "/api/ops/brand-configs/Snitch",
            json={
                "tone": "casual",
                "allowed_actions": ["launch_rocket"],
                "languages": ["en"],
            },
        )
        assert bad_action.status_code == 422
        bad_lang = await client.put(
            "/api/ops/brand-configs/Snitch",
            json={
                "tone": "casual",
                "allowed_actions": ["reattempt"],
                "languages": ["klingon"],
            },
        )
        assert bad_lang.status_code == 422
        empty_lang = await client.put(
            "/api/ops/brand-configs/Snitch",
            json={"tone": "casual", "allowed_actions": ["reattempt"], "languages": []},
        )
        assert empty_lang.status_code == 422

        missing = await client.get("/api/ops/brand-configs/DoesNotExist")
        assert missing.status_code == 404


async def test_wakefit_prepaid_action_blocked_cleanly_without_tms_write(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment(
        "BRAND_WAKE1",
        "NDR_WAKE1",
        brand="Wakefit",
        reason_code="COD_NOT_READY",
        crypto=crypto_box,
    )
    db_session.add(shipment)
    await db_session.commit()

    llm = RecordingMockLLM(LLMDecision(intent="prepaid", language="en"))
    start = await start_conversation(
        db_session, shipment, tms_api_key="k1", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _recording_tms(calls) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "I did not have cash, can I pay online?",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )

    assert turn.state == "open"
    assert turn.messages and "Wakefit" in turn.messages[0]["text"]
    assert not [c for c in calls if c["method"] == "POST"]
    assert conv.outcome is None
    assert "pending_action" not in (conv.collected_json or {})

    events = (
        await db_session.execute(
            select(TimelineEvent).where(TimelineEvent.awb == shipment.awb)
        )
    ).scalars().all()
    blocked = [e for e in events if e.event_type == "action_blocked_by_brand_config"]
    assert len(blocked) == 1
    assert blocked[0].metadata_json["action"] == "payment_mode"
    assert blocked[0].metadata_json["brand"] == "Wakefit"
    assert "prepaid" in (blocked[0].metadata_json["escalation_note"] or "").lower()


async def test_confirmation_time_brand_recheck_blocks_newly_disabled_action(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment(
        "BRAND_CONF1",
        "NDR_CONF1",
        brand="Bewakoof",
        reason_code="COD_NOT_READY",
        crypto=crypto_box,
    )
    db_session.add(shipment)
    await db_session.commit()

    llm = RecordingMockLLM(LLMDecision(intent="prepaid", language="en"))
    start = await start_conversation(
        db_session, shipment, tms_api_key="k1", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _recording_tms(calls) as tms:
        t1 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "I did not have cash, can I pay online?",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
        assert t1.state == "confirming"
        assert conv.collected_json["pending_action"]["action"] == "payment_mode"

        # Simulate ops disabling prepaid after the confirmation prompt was sent.
        cfg = (
            await db_session.execute(
                select(BrandConfig).where(BrandConfig.brand == "Bewakoof")
            )
        ).scalars().one()
        cfg.allowed_actions_json = ["reattempt", "address", "rto", "opt_out"]
        await db_session.commit()

        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Yes, correct",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )

    assert t2.state == "open"
    assert t2.messages and "Bewakoof" in t2.messages[0]["text"]
    assert not [c for c in calls if c["method"] == "POST"]
    assert conv.outcome is None
    assert "pending_action" not in (conv.collected_json or {})

    events = (
        await db_session.execute(
            select(TimelineEvent.event_type).where(TimelineEvent.awb == shipment.awb)
        )
    ).scalars().all()
    assert "action_blocked_by_brand_config" in events


async def test_stop_opt_out_always_allowed_even_if_brand_config_omits_it(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    cfg = (
        await db_session.execute(
            select(BrandConfig).where(BrandConfig.brand == "Wakefit")
        )
    ).scalars().one()
    cfg.allowed_actions_json = []
    await db_session.commit()

    shipment = _make_shipment(
        "BRAND_STOP1",
        "NDR_STOP1",
        brand="Wakefit",
        crypto=crypto_box,
    )
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(
        db_session, shipment, tms_api_key="k1", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _recording_tms(calls) as tms:
        turn = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "STOP",
            tms_client=tms,
            api_key="k1",
            llm_client=RecordingMockLLM(),
            crypto=crypto_box,
        )

    assert turn.outcome == "opt_out"
    posts = [c for c in calls if c["method"] == "POST"]
    assert len(posts) == 1
    assert posts[0]["path"].endswith("/opt-out")


async def test_brand_config_injected_into_masked_llm_context_and_gemini_prompt(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment(
        "BRAND_PROMPT1",
        "NDR_PROMPT1",
        brand="Mamaearth",
        crypto=crypto_box,
    )
    db_session.add(shipment)
    await db_session.commit()

    llm = RecordingMockLLM(LLMDecision(intent="reattempt", language="en"))
    start = await start_conversation(
        db_session, shipment, tms_api_key="k1", crypto=crypto_box
    )
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    calls: list[dict[str, Any]] = []
    async with _recording_tms(calls) as tms:
        await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Please deliver tomorrow evening",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )

    assert llm.contexts
    ctx = llm.contexts[-1]
    brand_ctx = ctx["brand_config"]
    assert brand_ctx["tone"] == "warm_empathetic"
    assert set(brand_ctx["languages"]) == {"en", "hinglish", "hi", "ta"}
    assert "payment_mode" in brand_ctx["allowed_actions"]
    assert "care desk" in (brand_ctx["escalation_note"] or "").lower()

    blob = json.dumps(ctx, ensure_ascii=False)
    assert "9876543210" not in blob
    assert "Rohan Verma" not in blob
    assert "99 Old Street" not in blob

    # Verify Gemini system prompt receives brand tone/language/action guidance.
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "intent": "reattempt",
                                            "language": "en",
                                            "day_offset": 1,
                                            "slot": "evening",
                                            "reply_text": None,
                                        }
                                    )
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20},
            },
        )

    client = GeminiClient(
        api_key="fake-key",
        model="gemini-3.5-flash-lite",
        transport=httpx.MockTransport(handler),
    )
    decision = await client.classify(
        {
            "masked_message": "deliver tomorrow",
            "brand_config": {
                "brand": "Snitch",
                "tone": "casual_friendly",
                "languages": ["en", "hinglish"],
                "allowed_actions": ["reattempt", "address", "rto", "opt_out"],
            },
        }
    )
    assert decision is not None
    system_text = captured["body"]["systemInstruction"]["parts"][0]["text"]
    assert "casual_friendly" in system_text
    assert "en, hinglish" in system_text
    assert "reattempt" in system_text
