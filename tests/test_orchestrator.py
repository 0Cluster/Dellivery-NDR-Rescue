from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm_client import LLMDecision
from app.models import Conversation, CustomerOptOut, Message, PendingWrite, Shipment, TimelineEvent, UsageLog
from app.orchestrator import handle_customer_message, start_conversation
from app.scheduler import escalate_unanswered_conversations, send_due_reminders
from app.security import CryptoBox, compute_phone_hmac
from app.tms_client import PerKeyRateLimiter, TMSClient

from tests.conftest import TEST_PEPPER


class RecordingMockLLM:
    def __init__(self, decision: LLMDecision | None = None, on_call=None):
        self.decision = decision
        self.contexts: list[dict] = []
        self.on_call = on_call

    async def classify(self, masked_context: dict) -> LLMDecision | None:
        self.contexts.append(masked_context)
        if self.on_call:
            await self.on_call()
        return self.decision


def _make_shipment(
    awb: str,
    ndr_id: str,
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    *,
    phone: str = "9876543210",
    lang: str | None = "en",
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
        preferred_language=lang,
        address_json={"line1": "99 Old Street", "city": "Bengaluru", "pincode": "560001"},
        status="open",
    )


def _ok_tms() -> TMSClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.startswith("/v1/pincodes/"):
            pin = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200, json={"pincode": pin, "valid": True, "serviceable": True}
            )
        return httpx.Response(200, json={"ok": True})

    return TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )


async def test_address_extraction_runs_before_masking_and_zero_pii_hits_llm(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment("DLV_ADDR", "NDR_ADDR", "ADDRESS_ISSUE", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    llm = RecordingMockLLM(
        LLMDecision(
            intent="address_update",
            language="en",
            input_tokens=100,
            output_tokens=20,
            cost_inr=0.00688,
        )
    )
    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        # Turn 1: bad 5-digit pincode (must reject, preserve line1 & landmark!)
        t1 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "My address is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 40002",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
        assert t1.state == "collecting_address"
        assert "40002" in t1.messages[0]["text"]
        assert conv.collected_json["address"]["line1"] == "Flat 302, Shanti Apartments, Sector 21"
        assert conv.collected_json["address"]["landmark"] == "SBI ATM"

        # Turn 2: valid 6-digit pincode + stray phone number -> LLM must see ZERO raw PII!
        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Sorry, 560038 is right. Rohan Verma here, call 9876543210",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
        assert t2.state == "confirming"
        assert "560038" in t2.messages[0]["text"]
        assert "Flat 302" in t2.messages[0]["text"]

        # Verify ZERO raw PII ever reached LLM
        assert len(llm.contexts) == 1
        blob = str(llm.contexts[0])
        for secret in ("Rohan Verma", "9876543210", "Flat 302", "Shanti Apartments", "SBI ATM", "560038"):
            assert secret not in blob

        # Turn 3: confirm -> executes TMS write-back!
        t3 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Yes, correct",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
        assert t3.state == "resolved"
        assert t3.outcome == "address_update"
        assert t3.write_result is not None and t3.write_result.confirmed is True

    # Usage log persisted for honest pilot cost reporting
    logs = (await db_session.execute(select(UsageLog))).scalars().all()
    assert len(logs) == 1


async def test_tms_address_rejection_preserves_line1_and_landmark(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment("DLV_REJ", "NDR_REJ", "ADDRESS_ISSUE", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"error": "pincode_unserviceable"})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with tms:
        await handle_customer_message(
            db_session,
            conv,
            shipment,
            "House 14, 2nd Cross, Kamaraj Nagar, landmark Hanuman temple, pin 999999",
            tms_client=tms,
            api_key="k1",
            crypto=crypto_box,
        )
        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Yes, correct",
            tms_client=tms,
            api_key="k1",
            crypto=crypto_box,
        )
    assert t2.state == "collecting_address"
    assert conv.collected_json["address"]["line1"] == "House 14, 2nd Cross, Kamaraj Nagar"
    assert conv.collected_json["address"]["landmark"] == "Hanuman temple"
    assert "pincode" not in conv.collected_json["address"]
    assert conv.collected_json["expected_field"] == "pincode"


async def test_customer_level_stop_blocks_current_and_future_shipments(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    s1 = _make_shipment("DLV_S1", "NDR_S1", phone="9876543210", crypto=crypto_box)
    s2 = _make_shipment("DLV_S2", "NDR_S2", phone="+91 98765-43210", crypto=crypto_box)
    db_session.add_all([s1, s2])
    await db_session.commit()

    opt_out_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal opt_out_calls
        if request.url.path.endswith("/opt-out"):
            opt_out_calls += 1
        return httpx.Response(200, json={"ok": True})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    start1 = await start_conversation(db_session, s1, tms_api_key="k1", crypto=crypto_box)
    conv1 = await db_session.get(Conversation, start1.conversation_id)
    assert conv1 is not None

    async with tms:
        res = await handle_customer_message(
            db_session, conv1, s1, "stop bhejna band karo", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res.state == "opted_out"
        assert res.outcome == "opt_out"
        assert len(res.messages) == 1
        assert opt_out_calls == 1

        # Second message on same conversation must produce ZERO replies
        res2 = await handle_customer_message(
            db_session, conv1, s1, "hello?", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res2.messages == []
        assert res2.suppressed is True

    # Permanent customer opt-out row exists keyed by phone_hmac
    opt_row = await db_session.get(CustomerOptOut, s1.phone_hmac)
    assert opt_row is not None and opt_row.tms_opt_out_synced is True

    # Future shipment for same phone (different formatting!) MUST be suppressed at opener!
    start2 = await start_conversation(db_session, s2, tms_api_key="k1", crypto=crypto_box)
    assert start2.suppressed is True
    assert start2.messages == []
    assert start2.state == "opted_out"


async def test_rto_pivot_to_reattempt_when_brother_ordered(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime
):
    shipment = _make_shipment("DLV_PIV", "NDR_PIV", "CUSTOMER_REFUSED", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        t1 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "I never ordered this. Cancel it.",
            tms_client=tms,
            api_key="k1",
            now=fixed_ist_clock,
        )
        assert t1.state == "confirming"
        assert conv.collected_json["pending_action"]["action"] == "rto"

        # Customer pivots instead of confirming RTO
        t2 = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Oh wait, my brother ordered it. Deliver tomorrow evening please.",
            tms_client=tms,
            api_key="k1",
            now=fixed_ist_clock,
        )
        assert t2.state == "confirming"
        assert conv.collected_json["pending_action"]["action"] == "reattempt"
        assert conv.collected_json["pending_action"]["payload"]["slot"] == "evening"


async def test_human_takeover_mid_flight_suppresses_ai_reply(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment("DLV_HT", "NDR_HT", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async def enable_takeover_during_llm():
        conv.human_takeover = True
        await db_session.commit()

    llm = RecordingMockLLM(
        LLMDecision(intent="off_topic", language="en"),
        on_call=enable_takeover_during_llm,
    )
    async with _ok_tms() as tms:
        res = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "What is the cricket score?",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
    assert res.messages == []
    agent_msgs = (
        await db_session.execute(
            select(Message).where(Message.conversation_id == conv.id, Message.sender == "agent")
        )
    ).scalars().all()
    # Only the initial opener exists — NO concurrent AI reply emitted!
    assert len(agent_msgs) == 1


async def test_abuse_writes_nothing_and_closes_politely(db_session: AsyncSession, crypto_box: CryptoBox):
    shipment = _make_shipment("DLV_AB", "NDR_AB", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        res = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "You people are useless idiots, stop wasting my time",
            tms_client=tms,
            api_key="k1",
        )
    assert res.state == "closed_politely"
    assert res.outcome == "close_politely"
    assert (await db_session.execute(select(PendingWrite))).scalars().all() == []


async def test_reminder_scheduler_sends_once_then_escalates(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    s1 = _make_shipment("DLV_R1", "NDR_R1", phone="9000000001", crypto=crypto_box)
    s2 = _make_shipment("DLV_R2", "NDR_R2", phone="9000000002", crypto=crypto_box)
    db_session.add_all([s1, s2])
    await db_session.commit()

    t0 = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
    start1 = await start_conversation(db_session, s1, tms_api_key="k1", crypto=crypto_box)
    start2 = await start_conversation(db_session, s2, tms_api_key="k1", crypto=crypto_box)

    c1 = await db_session.get(Conversation, start1.conversation_id)
    c2 = await db_session.get(Conversation, start2.conversation_id)
    assert c1 is not None and c2 is not None
    c1.created_at = t0
    c1.updated_at = t0
    c2.created_at = t0
    c2.updated_at = t0
    c2.human_takeover = True  # Must be skipped!
    await db_session.commit()

    # After 20 minutes -> exactly 1 reminder for c1, none for c2
    first = await send_due_reminders(db_session, reminder_delay_seconds=900, now=t0 + timedelta(minutes=20))
    assert first == [c1.id]

    # Running again -> NO second reminder!
    second = await send_due_reminders(db_session, reminder_delay_seconds=900, now=t0 + timedelta(minutes=40))
    assert second == []

    # After escalation delay -> c1 escalated as no_reply
    escalated = await escalate_unanswered_conversations(
        db_session, escalation_after_reminder_seconds=1800, now=t0 + timedelta(minutes=60)
    )
    assert escalated == [c1.id]
    assert c1.state == "escalated"
    assert c1.outcome == "no_reply"

    ev_types = (
        await db_session.execute(select(TimelineEvent.event_type).where(TimelineEvent.awb == "DLV_R1"))
    ).scalars().all()
    assert ev_types.count("reminder_sent") == 1
    assert "escalated_no_reply" in ev_types


async def test_r01_stop_during_human_takeover_suppresses_and_syncs_tms_without_ai_ack(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment("DLV_STHT", "NDR_STHT", phone="9876543210", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    opt_out_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal opt_out_calls
        if request.url.path.endswith("/opt-out"):
            opt_out_calls += 1
        return httpx.Response(200, json={"ok": True})

    tms = TMSClient(
        base_url="https://tms.test",
        transport=httpx.MockTransport(handler),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None
    conv.human_takeover = True
    await db_session.commit()

    async with tms:
        res = await handle_customer_message(
            db_session, conv, shipment, "STOP", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res.state == "opted_out"
        assert res.outcome == "opt_out"
        # Takeover guard blocks AI acknowledgment message
        assert res.messages == []
        assert opt_out_calls == 1

        # Repeated STOP creates no second effect
        res2 = await handle_customer_message(
            db_session, conv, shipment, "STOP", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res2.state == "opted_out"
        assert res2.messages == []
        assert opt_out_calls == 1

    opt_row = await db_session.get(CustomerOptOut, shipment.phone_hmac)
    assert opt_row is not None and opt_row.tms_opt_out_synced is True


async def test_r02_stop_combined_with_abuse_wins_and_stop_after_closed_politely(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    s1 = _make_shipment("DLV_R02", "NDR_R02", phone="9123456789", crypto=crypto_box)
    s2 = _make_shipment("DLV_R02B", "NDR_R02B", phone="9123456780", crypto=crypto_box)
    db_session.add_all([s1, s2])
    await db_session.commit()

    start1 = await start_conversation(db_session, s1, tms_api_key="k1", crypto=crypto_box)
    c1 = await db_session.get(Conversation, start1.conversation_id)
    start2 = await start_conversation(db_session, s2, tms_api_key="k1", crypto=crypto_box)
    c2 = await db_session.get(Conversation, start2.conversation_id)
    assert c1 is not None and c2 is not None

    async with _ok_tms() as tms:
        res = await handle_customer_message(
            db_session, c1, s1, "Stop messaging me, idiots", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res.state == "opted_out"
        assert res.outcome == "opt_out"

        # Closed politely followed by STOP must still execute opt_out
        await handle_customer_message(
            db_session, c2, s2, "You people are useless idiots", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert c2.state == "closed_politely"
        res2 = await handle_customer_message(
            db_session, c2, s2, "STOP", tms_client=tms, api_key="k1", crypto=crypto_box
        )
        assert res2.state == "opted_out"
        assert res2.outcome == "opt_out"

    assert await db_session.get(CustomerOptOut, s1.phone_hmac) is not None
    assert await db_session.get(CustomerOptOut, s2.phone_hmac) is not None


async def test_stop_with_missing_phone_flags_incomplete_coverage(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    s = Shipment(
        awb="DLV_NOPH",
        ndr_id="NDR_NOPH",
        brand="Bewakoof",
        reason_code="CUSTOMER_NOT_REACHABLE",
        cod_amount=499,
        customer_name="Anon",
        customer_phone_enc=None,
        phone_hmac=None,
        preferred_language="en",
        address_json={"city": "Mumbai"},
        status="open",
    )
    db_session.add(s)
    await db_session.commit()
    start = await start_conversation(db_session, s, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        res = await handle_customer_message(
            db_session, conv, s, "STOP", tms_client=tms, api_key="k1", crypto=crypto_box
        )
    assert res.state == "opted_out"
    assert s.opted_out is True
    # Must NOT synthesize any CustomerOptOut row for missing phone
    assert (await db_session.execute(select(CustomerOptOut))).scalars().all() == []
    ev = (
        await db_session.execute(
            select(TimelineEvent).where(
                TimelineEvent.awb == "DLV_NOPH",
                TimelineEvent.event_type == "customer_opt_out_executed",
            )
        )
    ).scalars().first()
    assert ev is not None
    assert ev.metadata_json.get("customer_level_coverage") == "incomplete_missing_phone"


async def test_r05_r06_split_reattempt_turns_preserve_date_and_slot(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, stateful_fake_tms
):
    s1 = _make_shipment("DLV_R05", "NDR_R05", crypto=crypto_box)
    s2 = _make_shipment("DLV_R06", "NDR_R06", crypto=crypto_box)
    db_session.add_all([s1, s2])
    await db_session.commit()
    stateful_fake_tms.seed("DLV_R05")
    stateful_fake_tms.seed("DLV_R06")

    tms = TMSClient(
        base_url="https://tms.test",
        transport=stateful_fake_tms.transport(),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )

    # R05: Tomorrow -> Evening -> Yes
    start1 = await start_conversation(db_session, s1, tms_api_key="k1", crypto=crypto_box)
    c1 = await db_session.get(Conversation, start1.conversation_id)
    assert c1 is not None

    # R06: Evening -> Tomorrow -> Yes
    start2 = await start_conversation(db_session, s2, tms_api_key="k1", crypto=crypto_box)
    c2 = await db_session.get(Conversation, start2.conversation_id)
    assert c2 is not None

    async with tms:
        t1 = await handle_customer_message(db_session, c1, s1, "Tomorrow", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert t1.state == "open"
        assert c1.collected_json["pending_reattempt"] == {"date": "2026-12-24", "slot": None}
        assert c1.collected_json["expected_field"] == "slot"

        t2 = await handle_customer_message(db_session, c1, s1, "Evening", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert t2.state == "confirming"
        assert c1.collected_json["pending_action"]["payload"]["date"] == "2026-12-24"
        assert c1.collected_json["pending_action"]["payload"]["slot"] == "evening"

        t3 = await handle_customer_message(db_session, c1, s1, "Yes", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert t3.state == "resolved"
        assert t3.outcome == "reattempt"

        # R06 reverse order
        u1 = await handle_customer_message(db_session, c2, s2, "Evening", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert u1.state == "open"
        assert c2.collected_json["pending_reattempt"] == {"date": None, "slot": "evening"}
        assert c2.collected_json["expected_field"] == "date"

        u2 = await handle_customer_message(db_session, c2, s2, "Tomorrow", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert u2.state == "confirming"
        assert c2.collected_json["pending_action"]["payload"]["date"] == "2026-12-24"
        assert c2.collected_json["pending_action"]["payload"]["slot"] == "evening"

        u3 = await handle_customer_message(db_session, c2, s2, "Yes", tms_client=tms, api_key="k1", now=fixed_ist_clock)
        assert u3.state == "resolved"
        assert u3.outcome == "reattempt"

    assert len(stateful_fake_tms.applied_effects) == 2


async def test_r07_r08_conflicting_yes_and_slot_correction_never_auto_book(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, stateful_fake_tms
):
    s = _make_shipment("DLV_R07", "NDR_R07", crypto=crypto_box)
    db_session.add(s)
    await db_session.commit()
    stateful_fake_tms.seed("DLV_R07")

    tms = TMSClient(
        base_url="https://tms.test",
        transport=stateful_fake_tms.transport(),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    start = await start_conversation(db_session, s, tms_api_key="k1", crypto=crypto_box)
    c = await db_session.get(Conversation, start.conversation_id)
    assert c is not None

    # Mock classifier erroneously returning confirm on conflicting input
    bad_llm = RecordingMockLLM(LLMDecision(intent="confirm", language="en"))

    async with tms:
        await handle_customer_message(
            db_session, c, s, "Tomorrow morning", tms_client=tms, api_key="k1", now=fixed_ist_clock
        )
        assert c.state == "confirming"

        # R07: "Yes, cancel it" must NOT execute reattempt!
        r_conflict = await handle_customer_message(
            db_session,
            c,
            s,
            "Yes, cancel it",
            tms_client=tms,
            api_key="k1",
            llm_client=bad_llm,
            now=fixed_ist_clock,
        )
        assert r_conflict.state != "resolved"
        assert len(stateful_fake_tms.applied_effects) == 0

        # Restore morning proposal and test R08 correction: "Haan, lekin shaam ko"
        await handle_customer_message(
            db_session, c, s, "Tomorrow morning", tms_client=tms, api_key="k1", now=fixed_ist_clock
        )
        r_corr = await handle_customer_message(
            db_session,
            c,
            s,
            "Haan, lekin shaam ko",
            tms_client=tms,
            api_key="k1",
            llm_client=bad_llm,
            now=fixed_ist_clock,
        )
        assert r_corr.state == "confirming"
        assert c.collected_json["pending_action"]["payload"]["slot"] == "evening"
        assert len(stateful_fake_tms.applied_effects) == 0


async def test_r09_r11_r15_negated_date_midnight_expiry_and_replay_idempotency(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, stateful_fake_tms
):
    s = _make_shipment("DLV_R11", "NDR_R11", crypto=crypto_box)
    db_session.add(s)
    await db_session.commit()
    stateful_fake_tms.seed("DLV_R11")

    tms = TMSClient(
        base_url="https://tms.test",
        transport=stateful_fake_tms.transport(),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    start = await start_conversation(db_session, s, tms_api_key="k1", crypto=crypto_box)
    c = await db_session.get(Conversation, start.conversation_id)
    assert c is not None

    async with tms:
        # R09: "Kal nahi, parso shaam ko" -> +2 days (2026-12-25) evening
        r_neg = await handle_customer_message(
            db_session, c, s, "Kal nahi, parso shaam ko", tms_client=tms, api_key="k1", now=fixed_ist_clock
        )
        assert r_neg.state == "confirming"
        assert c.collected_json["pending_action"]["payload"]["date"] == "2026-12-25"
        assert c.collected_json["pending_action"]["payload"]["slot"] == "evening"

        # R11: Midnight rollover -> proposed date (2026-12-25) is now yesterday when clock advances to 2026-12-26!
        next_day = fixed_ist_clock + timedelta(days=3)
        r_expired = await handle_customer_message(
            db_session, c, s, "Yes", tms_client=tms, api_key="k1", now=next_day
        )
        assert r_expired.state != "resolved"
        assert len(stateful_fake_tms.applied_effects) == 0

        # Propose valid date (2026-12-26) and confirm
        await handle_customer_message(
            db_session, c, s, "Today evening", tms_client=tms, api_key="k1", now=next_day
        )
        r_ok = await handle_customer_message(
            db_session, c, s, "Yes", tms_client=tms, api_key="k1", now=next_day
        )
        assert r_ok.state == "resolved"
        assert len(stateful_fake_tms.applied_effects) == 1

        # R15: Replaying "Yes" or same booking creates NO new PendingWrite!
        r_replay = await handle_customer_message(
            db_session, c, s, "Yes", tms_client=tms, api_key="k1", now=next_day
        )
        assert r_replay.state == "resolved"
        assert len(stateful_fake_tms.applied_effects) == 1


async def test_r22_numeric_pincode_preserves_hindi_and_tamil_language(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    from app.extractors import detect_language

    assert detect_language("560038", fallback="hi") == "hi"
    assert detect_language("641012", fallback="ta") == "ta"
    assert detect_language("40002", fallback="hinglish") == "hinglish"
    assert detect_language("999999", fallback="ta") == "ta"


async def test_r19_reply_after_reminder_prevents_no_reply_escalation(
    db_session: AsyncSession, crypto_box: CryptoBox, fixed_ist_clock: datetime, stateful_fake_tms
):
    s = _make_shipment("DLV_R19", "NDR_R19", crypto=crypto_box)
    db_session.add(s)
    await db_session.commit()
    stateful_fake_tms.seed("DLV_R19")

    t0 = fixed_ist_clock.astimezone(timezone.utc)
    start = await start_conversation(db_session, s, tms_api_key="k1", crypto=crypto_box)
    c = await db_session.get(Conversation, start.conversation_id)
    assert c is not None
    c.created_at = t0
    c.updated_at = t0
    await db_session.commit()

    # Send the single reminder at t0 + 20m
    rem = await send_due_reminders(db_session, reminder_delay_seconds=900, now=t0 + timedelta(minutes=20))
    assert rem == [c.id]

    # Customer replies "Tomorrow morning" at t0 + 25m -> confirming state
    tms = TMSClient(
        base_url="https://tms.test",
        transport=stateful_fake_tms.transport(),
        rate_limiter=PerKeyRateLimiter(max_requests_per_minute=1000),
    )
    async with tms:
        r1 = await handle_customer_message(
            db_session,
            c,
            s,
            "Tomorrow morning",
            tms_client=tms,
            api_key="k1",
            now=fixed_ist_clock + timedelta(minutes=25),
        )
    assert r1.state == "confirming"

    # Past escalation deadline (t0 + 90m) -> MUST NOT escalate to no_reply!
    esc = await escalate_unanswered_conversations(
        db_session, escalation_after_reminder_seconds=1800, now=t0 + timedelta(minutes=90)
    )
    assert esc == []
    await db_session.refresh(c)
    assert c.state == "confirming"
    assert c.outcome is None


async def test_r28_llm_unavailable_falls_back_without_speculative_write(
    db_session: AsyncSession, crypto_box: CryptoBox, recording_none_llm
):
    shipment = _make_shipment("DLV_R28", "NDR_R28", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()

    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        res = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Please deliver tomorrow morning",
            tms_client=tms,
            api_key="k1",
            llm_client=recording_none_llm,
            crypto=crypto_box,
        )
    # Classifier was consulted with masked context but returned None; the safe
    # deterministic fallback must not write anything or falsely resolve the action.
    assert len(recording_none_llm.contexts) == 1
    assert res.state in ("open", "confirming", "collecting_address")
    assert res.write_result is None
    assert (await db_session.execute(select(PendingWrite))).scalars().all() == []


async def test_no_promise_and_redirect_persist_outcome_for_ops_and_eval(
    db_session: AsyncSession, crypto_box: CryptoBox
):
    shipment = _make_shipment("DLV_OUTCOME", "NDR_OUTCOME", crypto=crypto_box)
    db_session.add(shipment)
    await db_session.commit()
    start = await start_conversation(db_session, shipment, tms_api_key="k1", crypto=crypto_box)
    conv = await db_session.get(Conversation, start.conversation_id)
    assert conv is not None

    async with _ok_tms() as tms:
        no_promise = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "Pehle refund do phir lunga",
            tms_client=tms,
            api_key="k1",
            crypto=crypto_box,
        )
    assert no_promise.outcome == "no_promise"
    await db_session.refresh(conv)
    assert conv.outcome == "no_promise"

    llm = RecordingMockLLM(LLMDecision(intent="off_topic", language="en"))
    async with _ok_tms() as tms:
        redirect = await handle_customer_message(
            db_session,
            conv,
            shipment,
            "What is the cricket score?",
            tms_client=tms,
            api_key="k1",
            llm_client=llm,
            crypto=crypto_box,
        )
    assert redirect.outcome == "redirect"
    await db_session.refresh(conv)
    assert conv.outcome == "redirect"
    assert (await db_session.execute(select(PendingWrite))).scalars().all() == []
