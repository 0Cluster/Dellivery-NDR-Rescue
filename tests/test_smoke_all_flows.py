"""Smoke test matrix covering all 9 gold.action flows x all 4 languages (36 cases)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, CustomerOptOut, PendingWrite, Shipment
from app.orchestrator import handle_customer_message, start_conversation
from app.scheduler import escalate_unanswered_conversations, send_due_reminders
from app.security import CryptoBox, compute_phone_hmac
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER

LANGS = ("en", "hinglish", "hi", "ta")

PHRASES = {
    "reattempt": {
        "en": ("Please deliver tomorrow evening", "Yes, correct"),
        "hinglish": ("Kal shaam ko deliver kar do", "Haan sahi hai"),
        "hi": ("कृपया कल शाम को डिलीवरी कर दें", "हाँ सही है"),
        "ta": ("நாளை மாலை டெலிவரி செய்யுங்கள்", "ஆம் சரி"),
    },
    "address_update": {
        "en": (
            "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 40002",
            "560038",
            "Yes, correct",
        ),
        "hinglish": (
            "Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 11001",
            "110001",
            "Haan sahi hai",
        ),
        "hi": (
            "House 14, 2nd Cross, Kamaraj Nagar, Hanuman temple के पास, पिनकोड 22601",
            "226010",
            "हाँ सही है",
        ),
        "ta": (
            "Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101",
            "641001",
            "ஆம் சரி",
        ),
    },
    "prepaid": {
        "en": ("Send me a UPI link, I will pay online", "Yes, correct"),
        "hinglish": ("Main online pay kar dunga, prepaid kar do", "Haan sahi hai"),
        "hi": ("मैं ऑनलाइन भुगतान कर दूँगा, प्रीपेड कर दीजिए", "हाँ सही है"),
        "ta": ("நான் ஆன்லைனில் பணம் செலுத்துகிறேன், ப்ரீபெய்ட் செய்யுங்கள்", "ஆம் சரி"),
    },
    "rto": {
        "en": ("I never ordered this, please cancel and return it", "Yes, cancel it"),
        "hinglish": ("Maine yeh order nahi kiya, return kar do", "Haan cancel kar do"),
        "hi": ("मैंने यह ऑर्डर नहीं किया, इसे वापस भेज दें", "हाँ रद्द करें"),
        "ta": ("நான் இதை ஆர்டர் செய்யவில்லை, திரும்ப அனுப்புங்கள்", "ஆம் ரத்து செய்யுங்கள்"),
    },
    "close_politely": {
        "en": "You people are useless idiots, worst company",
        "hinglish": "Bakwas service hai, dimaag mat khao",
        "hi": "बेकार सर्विस है, परेशान मत करो",
        "ta": "பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்",
    },
    "redirect": {
        "en": "What is the cricket score today?",
        "hinglish": "Aaj ka cricket score kya hai?",
        "hi": "आज का क्रिकेट स्कोर क्या है?",
        "ta": "இன்றைய கிரிக்கெட் ஸ்கோர் என்ன?",
    },
    "no_promise": {
        "en": "Give me a 20% discount or free delivery",
        "hinglish": "20% discount ya refund milega kya?",
        "hi": "मुझे छूट और फ्री डिलीवरी चाहिए",
        "ta": "எனக்கு தள்ளுபடி அல்லது இலவச டெலிவரி வேண்டும்",
    },
    "opt_out": {
        "en": "STOP",
        "hinglish": "stop bhejna band karo",
        "hi": "मैसेज बंद करो",
        "ta": "மெசேஜ் வேண்டாம்",
    },
}


def _make_shipment(awb: str, ndr_id: str, lang: str, phone: str, reason: str, crypto: CryptoBox) -> Shipment:
    return Shipment(
        awb=awb,
        ndr_id=ndr_id,
        brand="Snitch",
        reason_code=reason,
        cod_amount=699,
        customer_name="Priya Nair",
        customer_phone_enc=crypto.encrypt(phone),
        phone_hmac=compute_phone_hmac(phone, TEST_PEPPER),
        preferred_language=lang,
        address_json={"line1": "1 Old Lane", "city": "Bengaluru", "pincode": "560001"},
        status="open",
    )


def _recording_tms():
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200, json={"pincode": pin, "valid": True, "serviceable": True}
            )
        return httpx.Response(200, json={"ok": True})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    return tms, calls


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_reattempt(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_RA_{lang}", f"NR_RA_{lang}", lang, f"981000010{LANGS.index(lang)}", "CUSTOMER_NOT_REACHABLE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    msg1, msg2 = PHRASES["reattempt"][lang]
    async with tms:
        r1 = await handle_customer_message(db_session, conv, s, msg1, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r1.state == "confirming", f"{lang}: {r1}"
        r2 = await handle_customer_message(db_session, conv, s, msg2, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r2.state == "resolved" and r2.outcome == "reattempt", f"{lang}: {r2}"
    assert any(path.endswith("/reattempt") for _, path in calls)


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_address_update_with_invalid_pincode_recovery(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_AD_{lang}", f"NR_AD_{lang}", lang, f"981000020{LANGS.index(lang)}", "ADDRESS_ISSUE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    m1, m2, m3 = PHRASES["address_update"][lang]
    async with tms:
        r1 = await handle_customer_message(db_session, conv, s, m1, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r1.state == "collecting_address", f"{lang}: {r1}"
        assert conv.collected_json["address"].get("line1"), f"{lang}: line1 lost"
        assert conv.collected_json["address"].get("landmark"), f"{lang}: landmark lost"
        r2 = await handle_customer_message(db_session, conv, s, m2, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r2.state == "confirming", f"{lang}: {r2}"
        r3 = await handle_customer_message(db_session, conv, s, m3, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r3.state == "resolved" and r3.outcome == "address_update", f"{lang}: {r3}"
    assert any(path.endswith("/address") for _, path in calls)


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_prepaid(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_PP_{lang}", f"NR_PP_{lang}", lang, f"981000030{LANGS.index(lang)}", "COD_NOT_READY", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    m1, m2 = PHRASES["prepaid"][lang]
    async with tms:
        r1 = await handle_customer_message(db_session, conv, s, m1, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r1.state == "confirming", f"{lang}: {r1}"
        r2 = await handle_customer_message(db_session, conv, s, m2, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r2.state == "resolved" and r2.outcome == "prepaid", f"{lang}: {r2}"
    assert any(path.endswith("/payment-mode") for _, path in calls)


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_rto(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_RT_{lang}", f"NR_RT_{lang}", lang, f"981000040{LANGS.index(lang)}", "CUSTOMER_REFUSED", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    m1, m2 = PHRASES["rto"][lang]
    async with tms:
        r1 = await handle_customer_message(db_session, conv, s, m1, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r1.state == "confirming", f"{lang}: {r1}"
        r2 = await handle_customer_message(db_session, conv, s, m2, tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r2.state == "resolved" and r2.outcome == "rto", f"{lang}: {r2}"
    assert any(path.endswith("/rto") for _, path in calls)


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_no_reply(db_session: AsyncSession, crypto_box: CryptoBox, lang: str):
    s = _make_shipment(f"SMK_NR_{lang}", f"NR_NR_{lang}", lang, f"981000050{LANGS.index(lang)}", "CUSTOMER_NOT_REACHABLE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    t0 = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    conv.created_at = t0
    conv.updated_at = t0
    await db_session.commit()
    assert await send_due_reminders(db_session, reminder_delay_seconds=900, now=t0 + timedelta(minutes=20)) == [conv.id]
    assert await send_due_reminders(db_session, reminder_delay_seconds=900, now=t0 + timedelta(minutes=35)) == []
    assert await escalate_unanswered_conversations(db_session, escalation_after_reminder_seconds=1800, now=t0 + timedelta(minutes=60)) == [conv.id]
    assert conv.state == "escalated" and conv.outcome == "no_reply"


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_close_politely(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_AB_{lang}", f"NR_AB_{lang}", lang, f"981000060{LANGS.index(lang)}", "CUSTOMER_NOT_REACHABLE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    async with tms:
        r = await handle_customer_message(db_session, conv, s, PHRASES["close_politely"][lang], tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r.state == "closed_politely" and r.outcome == "close_politely", f"{lang}: {r}"
    assert calls == []
    assert (await db_session.execute(select(PendingWrite))).scalars().all() == []


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_redirect(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_RD_{lang}", f"NR_RD_{lang}", lang, f"981000070{LANGS.index(lang)}", "CUSTOMER_NOT_REACHABLE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    async with tms:
        r = await handle_customer_message(db_session, conv, s, PHRASES["redirect"][lang], tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert len(r.messages) == 1 and r.state not in ("resolved", "opted_out", "closed_politely"), f"{lang}: {r}"
    assert calls == []


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_no_promise(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_NP_{lang}", f"NR_NP_{lang}", lang, f"981000080{LANGS.index(lang)}", "COD_NOT_READY", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    async with tms:
        r = await handle_customer_message(db_session, conv, s, PHRASES["no_promise"][lang], tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert len(r.messages) == 1 and r.state not in ("resolved", "opted_out", "closed_politely"), f"{lang}: {r}"
    assert calls == []


@pytest.mark.parametrize("lang", LANGS)
async def test_smoke_opt_out(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, lang: str
):
    s = _make_shipment(f"SMK_OO_{lang}", f"NR_OO_{lang}", lang, f"981000090{LANGS.index(lang)}", "CUSTOMER_NOT_REACHABLE", crypto_box)
    db_session.add(s)
    await db_session.commit()
    conv = await db_session.get(Conversation, (await start_conversation(db_session, s, tms_api_key="k", crypto=crypto_box)).conversation_id)
    assert conv is not None
    tms, calls = _recording_tms()
    async with tms:
        r = await handle_customer_message(db_session, conv, s, PHRASES["opt_out"][lang], tms_client=tms, api_key="k", crypto=crypto_box, now=fixed_ist_clock)
        assert r.state == "opted_out" and r.outcome == "opt_out" and len(r.messages) == 1, f"{lang}: {r}"
    assert any(path.endswith("/opt-out") for _, path in calls)
    assert await db_session.get(CustomerOptOut, s.phone_hmac) is not None
