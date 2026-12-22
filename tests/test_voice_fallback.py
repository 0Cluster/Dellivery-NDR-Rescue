from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db_session
from app.main import create_app
from app.models import (
    Conversation,
    CustomerOptOut,
    Message,
    PendingWrite,
    Shipment,
    TimelineEvent,
    VoiceCall,
)
from app.ops_routes import get_ops_crypto, get_ops_voice_provider
from app.security import CryptoBox, compute_phone_hmac
from app.templates import render_voice_script, voice_tts_language
from app.tms_client import PerKeyRateLimiter, TMSClient
from app.voice_routes import get_voice_crypto, get_voice_tms_client
from app.voice_service import (
    VoiceCallResult,
    VoiceFallbackError,
    handle_voice_webhook,
    is_within_calling_hours,
    trigger_due_voice_fallbacks,
    trigger_voice_fallback,
)

from tests.conftest import TEST_PEPPER

IN_HOURS = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)  # 09:30 IST
OUTSIDE_HOURS = datetime(2026, 12, 22, 15, 30, tzinfo=timezone.utc)  # 21:00 IST
REMINDER_AT = datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc)


@pytest.fixture
def voice_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENABLE_VOICE_FALLBACK", "true")
    monkeypatch.setenv("VOICE_CALLING_HOURS_OVERRIDE", "false")
    monkeypatch.setenv("VOICE_PROVIDER", "mock")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def voice_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ENABLE_VOICE_FALLBACK", "false")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class RecordingVoiceProvider:
    name = "mock"

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def place_call(self, **kwargs) -> VoiceCallResult:
        self.calls.append(kwargs)
        return VoiceCallResult(
            provider_call_id=f"prov-{len(self.calls)}",
            provider="mock",
        )


def _make_shipment(
    awb: str,
    ndr_id: str,
    crypto: CryptoBox,
    *,
    phone: str = "9876543210",
    brand: str = "Snitch",
    lang: str = "en",
) -> Shipment:
    return Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand=brand,
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=699,
        customer_name="Priya Nair",
        customer_phone_enc=crypto.encrypt(phone),
        phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
        preferred_language=lang,
        address_json={"line1": "1 Old Lane", "city": "Bengaluru", "pincode": "560001"},
        status="open",
    )


def _make_conversation(
    conv_id: str,
    shipment: Shipment,
    crypto: CryptoBox,
    *,
    lang: str = "en",
    state: str = "escalated",
    outcome: str | None = "no_reply",
    reminder_sent_at: datetime | None = REMINDER_AT,
    human_takeover: bool = False,
) -> Conversation:
    return Conversation(
        id=conv_id,
        awb=shipment.awb,
        phone_hmac=shipment.phone_hmac,
        channel="web_chat",
        tms_api_key_enc=crypto.encrypt("tenant-key"),
        state=state,
        language=lang,
        outcome=outcome,
        reminder_sent_at=reminder_sent_at,
        human_takeover=human_takeover,
    )


def _make_tms(handler_fn) -> TMSClient:
    async def _no_sleep(_: float) -> None:
        return None

    return TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler_fn),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
        sleep_fn=_no_sleep,
        max_retries=1,
        retry_base_seconds=0.0,
        retry_max_seconds=0.0,
    )


async def _timeline_types(session: AsyncSession, awb: str) -> list[str]:
    rows = (
        await session.execute(
            select(TimelineEvent)
            .where(TimelineEvent.awb == awb)
            .order_by(TimelineEvent.created_at)
        )
    ).scalars().all()
    return [r.event_type for r in rows]


async def test_voice_flag_disabled_blocks_trigger(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_disabled
):
    shipment = _make_shipment("V_OFF", "NDR_V_OFF", crypto_box)
    conv = _make_conversation("conv-v-off", shipment, crypto_box)
    db_session.add_all([shipment, conv])
    await db_session.commit()

    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_OFF",
            crypto=crypto_box,
            settings=get_settings(),
            now=IN_HOURS,
        )
    assert exc.value.code == "voice_fallback_disabled"

    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_ops_voice_provider] = lambda: RecordingVoiceProvider()
    app.dependency_overrides[get_ops_crypto] = lambda: crypto_box
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://voice-test"
    ) as client:
        resp = await client.post("/api/ops/shipments/V_OFF/voice-fallback")
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "voice_fallback_disabled"


async def test_voice_trigger_rules_reminder_optout_takeover_and_calling_hours(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()

    # 1. No reminder yet -> blocked.
    s_no_rem = _make_shipment("V_NOREM", "NDR_V_NOREM", crypto_box, phone="9000000101")
    c_no_rem = _make_conversation(
        "conv-norem", s_no_rem, crypto_box, reminder_sent_at=None
    )
    db_session.add_all([s_no_rem, c_no_rem])
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_NOREM",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert exc.value.code == "no_reminder_sent"

    # 2. Customer replied after the reminder -> blocked.
    s_rep = _make_shipment("V_REPL", "NDR_V_REPL", crypto_box, phone="9000000102")
    c_rep = _make_conversation("conv-repl", s_rep, crypto_box)
    db_session.add_all(
        [
            s_rep,
            c_rep,
            Message(
                conversation_id=c_rep.id,
                sender="customer",
                text="Please wait",
                created_at=datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc),
            ),
        ]
    )
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_REPL",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert exc.value.code == "reminder_answered"

    # 3. Customer permanently opted out -> blocked.
    s_opt = _make_shipment("V_OPT", "NDR_V_OPT", crypto_box, phone="9000000103")
    c_opt = _make_conversation("conv-opt", s_opt, crypto_box)
    db_session.add_all(
        [
            s_opt,
            c_opt,
            CustomerOptOut(
                phone_hmac=s_opt.phone_hmac, source_awb="OTHER", tms_opt_out_synced=True
            ),
        ]
    )
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_OPT",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert exc.value.code == "customer_opted_out"

    # 4. Human takeover active -> blocked.
    s_ht = _make_shipment("V_HT", "NDR_V_HT", crypto_box, phone="9000000104")
    c_ht = _make_conversation(
        "conv-ht", s_ht, crypto_box, human_takeover=True
    )
    db_session.add_all([s_ht, c_ht])
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_HT",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert exc.value.code == "human_takeover_active"

    # 5. IST calling hours: 09:30 IST allowed, 21:00 IST blocked (override off).
    assert is_within_calling_hours(IN_HOURS, settings) is True
    assert is_within_calling_hours(OUTSIDE_HOURS, settings) is False
    s_hours = _make_shipment("V_HOURS", "NDR_V_HOURS", crypto_box, phone="9000000105")
    c_hours = _make_conversation("conv-hours", s_hours, crypto_box)
    db_session.add_all([s_hours, c_hours])
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_HOURS",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=OUTSIDE_HOURS,
        )
    assert exc.value.code == "outside_calling_hours"
    assert provider.calls == []

    # 6. Demo override bypasses calling hours.
    override_settings = settings.model_copy(update={"voice_calling_hours_override": True})
    outcome = await trigger_voice_fallback(
        db_session,
        awb="V_HOURS",
        provider=provider,
        crypto=crypto_box,
        settings=override_settings,
        now=OUTSIDE_HOURS,
    )
    assert outcome.created is True
    assert len(provider.calls) == 1


async def test_voice_idempotent_single_call_per_ndr_and_multilingual_scripts(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()
    shipment = _make_shipment(
        "V_IDEM", "NDR_V_IDEM", crypto_box, phone="9000000201", brand="Wakefit", lang="hi"
    )
    conv = _make_conversation("conv-idem", shipment, crypto_box, lang="hi")
    db_session.add_all([shipment, conv])
    await db_session.commit()

    first = await trigger_voice_fallback(
        db_session,
        awb="V_IDEM",
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    assert first.created is True
    assert first.idempotent is False
    assert first.call.status == "initiated"
    assert first.call.idempotency_key == f"voice-{first.call.action_intent_id}"
    assert first.call.provider_call_id == "prov-1"
    # Hindi script: brand + last 4 only, no customer name/phone.
    script = first.call.script_text or ""
    assert "Wakefit" in script and "IDEM" in script
    assert "stop calling" in script.lower()
    assert "Priya" not in script and "9876543210" not in script

    second = await trigger_voice_fallback(
        db_session,
        awb="V_IDEM",
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    assert second.created is False
    assert second.idempotent is True
    assert second.call.action_intent_id == first.call.action_intent_id
    assert second.call.idempotency_key == first.call.idempotency_key
    assert len(provider.calls) == 1
    rows = (await db_session.execute(select(VoiceCall))).scalars().all()
    assert len(rows) == 1
    assert await _timeline_types(db_session, "V_IDEM") == ["voice_call_triggered"]

    # Scripts exist for all 4 languages with TTS locales and required content.
    assert voice_tts_language("en") == "en-IN"
    assert voice_tts_language("hi") == "hi-IN"
    assert voice_tts_language("ta") == "ta-IN"
    for lang in ("en", "hinglish", "hi", "ta"):
        text = render_voice_script(lang, brand="Wakefit", awb="DLV1234567890")
        assert "Wakefit" in text
        assert "7890" in text
        assert "stop calling" in text.lower()


async def test_voice_webhook_updates_status_summary_cost_and_timeline(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()
    shipment = _make_shipment("V_HOOK", "NDR_V_HOOK", crypto_box, phone="9000000301")
    conv = _make_conversation("conv-hook", shipment, crypto_box)
    db_session.add_all([shipment, conv])
    await db_session.commit()

    outcome = await trigger_voice_fallback(
        db_session,
        awb="V_HOOK",
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    call_id = outcome.call.id

    ringing = await handle_voice_webhook(
        db_session,
        {
            "voice_call_id": call_id,
            "provider_call_id": "prov-1",
            "status": "ringing",
        },
        settings=settings,
    )
    assert ringing["voice_call"]["status"] == "ringing"

    answered = await handle_voice_webhook(
        db_session,
        {
            "CallSid": "prov-1",
            "CallStatus": "completed",
            "CallDuration": "42",
            "Price": "-0.0500",
            "PriceUnit": "USD",
            "summary": "Customer listened to re-attempt options.",
            "outcome": "callback_requested",
        },
        settings=settings,
    )
    vc = answered["voice_call"]
    assert vc["status"] == "answered"
    assert vc["outcome"] == "callback_requested"
    assert vc["summary"] == "Customer listened to re-attempt options."
    assert vc["duration_sec"] == 42
    assert vc["cost_inr"] == pytest.approx(0.05 * settings.usd_to_inr, abs=1e-4)

    persisted = await db_session.get(VoiceCall, call_id)
    assert persisted is not None
    assert persisted.cost_inr == pytest.approx(0.05 * settings.usd_to_inr, abs=1e-4)

    events = (
        await db_session.execute(
            select(TimelineEvent)
            .where(TimelineEvent.awb == "V_HOOK")
            .order_by(TimelineEvent.created_at)
        )
    ).scalars().all()
    status_events = [e for e in events if e.event_type == "voice_call_status_updated"]
    assert len(status_events) == 2
    assert status_events[-1].metadata_json["status"] == "answered"
    assert status_events[-1].metadata_json["summary"] == "Customer listened to re-attempt options."
    assert status_events[-1].metadata_json["cost_inr"] == pytest.approx(
        0.05 * settings.usd_to_inr, abs=1e-4
    )
    assert status_events[-1].metadata_json["duration_sec"] == 42

    # Invalid raw status is rejected; unknown call id is 404-worthy.
    from app.voice_service import VoiceWebhookError

    with pytest.raises(VoiceWebhookError) as bad_status:
        await handle_voice_webhook(
            db_session,
            {"voice_call_id": call_id, "status": "teleporting"},
            settings=settings,
        )
    assert bad_status.value.status_code == 422

    with pytest.raises(VoiceWebhookError) as unknown:
        await handle_voice_webhook(
            db_session,
            {"voice_call_id": "does-not-exist", "status": "ringing"},
            settings=settings,
        )
    assert unknown.value.status_code == 404


async def test_voice_confirmed_slot_routes_through_pending_writes_and_reconciliation(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()
    shipment = _make_shipment("V_SLOT", "NDR_V_SLOT", crypto_box, phone="9000000401")
    conv = _make_conversation("conv-slot", shipment, crypto_box)
    db_session.add_all([shipment, conv])
    await db_session.commit()

    created = await trigger_voice_fallback(
        db_session,
        awb="V_SLOT",
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    call_id = created.call.id

    seen_write_keys: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/reattempt"):
            seen_write_keys.append(request.headers["Idempotency-Key"])
            # Simulate dropped response after server-side commit.
            raise httpx.ReadTimeout("dropped", request=request)
        if request.method == "GET" and request.url.path == "/v1/shipments/V_SLOT":
            return httpx.Response(
                200,
                json={
                    "awb": "V_SLOT",
                    "status": "reattempt_scheduled",
                    "reattempt": {"date": "2026-12-23", "slot": "morning"},
                    "timeline": [
                        {"type": "reattempt_scheduled", "idempotency_key": seen_write_keys[0]}
                    ],
                },
            )
        return httpx.Response(200, json={"ok": True})

    tms = _make_tms(handler)

    payload = {
        "voice_call_id": call_id,
        "provider_call_id": "prov-1",
        "status": "answered",
        "duration_sec": 33,
        "cost_inr": 2.75,
        "outcome": "reattempt_confirmed",
        "date": "2026-12-23",
        "slot": "morning",
        "summary": "Customer confirmed next-day morning re-attempt.",
    }
    async with tms:
        result = await handle_voice_webhook(
            db_session,
            payload,
            tms_client=tms,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )

    assert result["write"] is not None
    assert result["write"]["action"] == "reattempt"
    assert result["write"]["outcome"] == "reconciled"
    assert result["write"]["reconciled"] is True
    assert result["write"]["idempotency_key"] == f"ndr-{result['write']['action_intent_id']}"
    assert seen_write_keys
    assert set(seen_write_keys) == {result["write"]["idempotency_key"]}

    pending_rows = (
        await db_session.execute(select(PendingWrite).where(PendingWrite.awb == "V_SLOT"))
    ).scalars().all()
    assert len(pending_rows) == 1
    pending = pending_rows[0]
    assert pending.status == "reconciled"
    assert pending.payload_json == {
        "date": "2026-12-23",
        "slot": "morning",
        "note": "customer confirmed via voice fallback",
    }

    await db_session.refresh(conv)
    await db_session.refresh(shipment)
    call = await db_session.get(VoiceCall, call_id)
    assert call is not None
    assert call.outcome == "reattempt_confirmed"
    assert call.outcome_write_intent_id == pending.action_intent_id
    assert call.cost_inr == 2.75
    assert conv.state == "resolved"
    assert conv.outcome == "reattempt"
    assert shipment.status == "reattempt_scheduled"

    types = await _timeline_types(db_session, "V_SLOT")
    assert "voice_confirmed_action_executed" in types
    assert "tms_write_reconciled" in types

    # Repeated provider callback must not mint a second pending write.
    async with tms:
        replay = await handle_voice_webhook(
            db_session,
            payload,
            tms_client=tms,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert replay["write"]["idempotent_replay"] is True
    assert replay["write"]["action_intent_id"] == pending.action_intent_id
    rows_after = (
        await db_session.execute(select(PendingWrite).where(PendingWrite.awb == "V_SLOT"))
    ).scalars().all()
    assert len(rows_after) == 1


async def test_voice_stop_calling_writes_permanent_opt_out_and_blocks_calls(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()
    shipment = _make_shipment("V_STOP", "NDR_V_STOP", crypto_box, phone="9000000501")
    conv = _make_conversation("conv-stop", shipment, crypto_box)
    db_session.add_all([shipment, conv])
    await db_session.commit()

    created = await trigger_voice_fallback(
        db_session,
        awb="V_STOP",
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    call_id = created.call.id

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/opt-out"):
            return httpx.Response(200, json={"status": "opted_out"})
        return httpx.Response(200, json={"ok": True})

    tms = _make_tms(handler)
    async with tms:
        result = await handle_voice_webhook(
            db_session,
            {
                "voice_call_id": call_id,
                "status": "answered",
                "duration_sec": 12,
                "cost_inr": 1.5,
                "outcome": "stop_calling",
            },
            tms_client=tms,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )

    assert result["write"]["action"] == "opt_out"
    assert result["write"]["confirmed"] is True
    await db_session.refresh(conv)
    await db_session.refresh(shipment)
    call = await db_session.get(VoiceCall, call_id)
    assert call is not None and call.outcome == "stop_calling"
    assert conv.state == "opted_out"
    assert shipment.opted_out is True

    opt_row = await db_session.get(CustomerOptOut, shipment.phone_hmac)
    assert opt_row is not None
    assert opt_row.tms_opt_out_synced is True
    assert opt_row.source_awb == "V_STOP"
    types = await _timeline_types(db_session, "V_STOP")
    assert "voice_stop_calling_opt_out" in types

    # A future shipment for the same phone must not be called.
    other = _make_shipment("V_STOP2", "NDR_V_STOP2", crypto_box, phone="9000000501")
    other_conv = _make_conversation("conv-stop2", other, crypto_box)
    db_session.add_all([other, other_conv])
    await db_session.commit()
    with pytest.raises(VoiceFallbackError) as exc:
        await trigger_voice_fallback(
            db_session,
            awb="V_STOP2",
            provider=provider,
            crypto=crypto_box,
            settings=settings,
            now=IN_HOURS,
        )
    assert exc.value.code == "customer_opted_out"


async def test_voice_api_webhook_and_metrics_separate_actual_voice_cost(
    db_session: AsyncSession,
    crypto_box: CryptoBox,
    voice_enabled,
    monkeypatch: pytest.MonkeyPatch,
):
    import app.voice_service as voice_service

    monkeypatch.setattr(voice_service, "utcnow", lambda: IN_HOURS)
    settings = get_settings()
    provider = RecordingVoiceProvider()
    shipment = _make_shipment("V_API", "NDR_V_API", crypto_box, phone="9000000601")
    conv = _make_conversation("conv-api", shipment, crypto_box)
    # Another resolved conversation so cost-per-rescued metrics are populated.
    s_res = _make_shipment("V_RES", "NDR_V_RES", crypto_box, phone="9000000602")
    c_res = _make_conversation(
        "conv-res",
        s_res,
        crypto_box,
        state="resolved",
        outcome="reattempt",
        reminder_sent_at=None,
    )
    db_session.add_all([shipment, conv, s_res, c_res])
    # Seed real outbound openers + confirmed PendingWrite so evidence-backed metrics count them.
    db_session.add_all(
        [
            Message(conversation_id="conv-api", sender="agent", text="Opener", masked_text="Opener"),
            Message(conversation_id="conv-res", sender="agent", text="Opener", masked_text="Opener"),
            PendingWrite(
                action_intent_id="intent-v-res",
                idempotency_key="ndr-intent-v-res",
                awb="V_RES",
                ndr_id="NDR_V_RES",
                conversation_id="conv-res",
                action="reattempt",
                payload_json={"date": "2026-12-23", "slot": "morning", "note": "confirmed"},
                status="succeeded",
                attempts=1,
            ),
        ]
    )
    await db_session.commit()

    tms = _make_tms(lambda request: httpx.Response(200, json={"ok": True}))
    app = create_app()

    async def override_db():
        yield db_session

    app.dependency_overrides[get_db_session] = override_db
    app.dependency_overrides[get_ops_voice_provider] = lambda: provider
    app.dependency_overrides[get_ops_crypto] = lambda: crypto_box
    app.dependency_overrides[get_voice_crypto] = lambda: crypto_box
    app.dependency_overrides[get_voice_tms_client] = lambda: tms

    async with tms:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://voice-api"
        ) as client:
            # Trigger via /ops button endpoint.
            triggered = await client.post("/api/ops/shipments/V_API/voice-fallback")
            assert triggered.status_code == 200
            body = triggered.json()
            assert body["created"] is True
            assert body["idempotent"] is False
            call_id = body["voice_call"]["id"]

            replay = await client.post("/api/ops/shipments/V_API/voice-fallback")
            assert replay.status_code == 200
            assert replay.json()["created"] is False
            assert replay.json()["idempotent"] is True
            assert replay.json()["voice_call"]["action_intent_id"] == body["voice_call"]["action_intent_id"]
            assert len(provider.calls) == 1

            # Provider callback through real webhook endpoint.
            hook = await client.post(
                "/webhooks/voice",
                json={
                    "ProviderCallId": "prov-1",
                    "provider_call_id": "prov-1",
                    "status": "answered",
                    "duration_sec": 25,
                    "cost_inr": 2.5,
                    "outcome": "callback_requested",
                    "summary": "Wants a callback in the evening.",
                },
            )
            assert hook.status_code == 200
            hook_body = hook.json()
            assert hook_body["voice_call"]["id"] == call_id
            assert hook_body["voice_call"]["cost_inr"] == 2.5

            detail = (await client.get("/api/ops/shipments/V_API")).json()
            assert len(detail["voice_calls"]) == 1
            assert detail["voice_calls"][0]["outcome"] == "callback_requested"
            assert detail["voice_calls"][0]["cost_inr"] == 2.5
            assert any(
                ev["event_type"] == "voice_call_status_updated"
                for ev in detail["timeline"]
            )

            metrics = (await client.get("/api/ops/metrics")).json()
            assert metrics["actual_voice_calls_count"] == 1
            assert metrics["actual_pilot_voice_cost_inr"] == 2.5
            assert metrics["actual_voice_cost_per_call_inr"] == 2.5
            # Voice cost is actual pilot spend and is reported separately from WA projection.
            assert metrics["actual_pilot_total_cost_inr"] == 2.5
            assert metrics["whatsapp_session_cost_range_inr"] == [0.35, 0.88]
            assert "voice" in metrics["cost_scope_note"].lower()
            # Actual pilot (2.5) + hypothetical WA sessions (2 contacted * 0.35 low)
            # divided by 1 rescued shipment.
            assert metrics["projected_whatsapp_cost_per_rescued_inr_low"] == 3.2
            assert metrics["projected_whatsapp_cost_per_rescued_inr_high"] == 4.26

            # Triggering a non-eligible shipment returns the deterministic rule error.
            bad = await client.post("/api/ops/shipments/V_RES/voice-fallback")
            assert bad.status_code == 409
            assert bad.json()["detail"]["code"] == "no_reminder_sent"


async def test_voice_background_batch_triggers_only_eligible_conversations(
    db_session: AsyncSession, crypto_box: CryptoBox, voice_enabled
):
    settings = get_settings()
    provider = RecordingVoiceProvider()

    eligible = _make_shipment("V_BATCH1", "NDR_V_BATCH1", crypto_box, phone="9000000701")
    eligible_conv = _make_conversation("conv-batch1", eligible, crypto_box)
    takeover = _make_shipment("V_BATCH2", "NDR_V_BATCH2", crypto_box, phone="9000000702")
    takeover_conv = _make_conversation(
        "conv-batch2", takeover, crypto_box, human_takeover=True
    )
    resolved = _make_shipment("V_BATCH3", "NDR_V_BATCH3", crypto_box, phone="9000000703")
    resolved_conv = _make_conversation(
        "conv-batch3", resolved, crypto_box, state="resolved", outcome="reattempt"
    )
    db_session.add_all(
        [
            eligible,
            eligible_conv,
            takeover,
            takeover_conv,
            resolved,
            resolved_conv,
        ]
    )
    await db_session.commit()

    triggered = await trigger_due_voice_fallbacks(
        db_session,
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    assert [c.awb for c in triggered] == ["V_BATCH1"]
    assert len(provider.calls) == 1

    # Running again does not create a second call for the same NDR.
    again = await trigger_due_voice_fallbacks(
        db_session,
        provider=provider,
        crypto=crypto_box,
        settings=settings,
        now=IN_HOURS,
    )
    assert again == []
    assert len(provider.calls) == 1
    rows = (
        await db_session.execute(select(VoiceCall).where(VoiceCall.awb == "V_BATCH1"))
    ).scalars().all()
    assert len(rows) == 1
