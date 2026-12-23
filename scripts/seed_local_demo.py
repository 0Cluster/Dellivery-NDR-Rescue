"""Idempotent local demo seed script for testing /ops and /chat/:awb locally.

Creates realistic sample shipments, conversations, messages (with masked_text),
timeline events, pending_writes, customer_opt_outs, and usage_logs in the
configured DATABASE_URL (e.g. sqlite+aiosqlite:///./local_dev.db).

Usage:
    cd backend && DATABASE_URL=sqlite+aiosqlite:///./local_dev.db .venv/bin/python ../scripts/seed_local_demo.py
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db import get_sessionmaker, init_db  # noqa: E402
from app.models import (  # noqa: E402
    Conversation,
    CustomerOptOut,
    Message,
    PendingWrite,
    Shipment,
    TimelineEvent,
    UsageLog,
)
from app.security import CryptoBox, compute_phone_hmac  # noqa: E402


async def seed() -> None:
    settings = get_settings()
    await init_db()
    pepper = settings.phone_hmac_pepper or "local-dev-pepper"
    crypto = CryptoBox(settings.data_encryption_key or None, fallback_secret=pepper)
    now = datetime.now(timezone.utc)

    session_factory = get_sessionmaker()
    async with session_factory() as s:
        if await s.get(Shipment, "DLV900101") is not None:
            print("Local demo data already seeded (DLV900101 exists). Skipping.")
            return

        # 1. EN ADDRESS_ISSUE — open, shows PII masking clearly in Ops View vs Masked toggle
        ph1 = compute_phone_hmac("9876543210", pepper)
        s.add(
            Shipment(
                awb="DLV900101",
                ndr_id="NDR-DEMO-101",
                brand="Snitch",
                reason_code="ADDRESS_ISSUE",
                attempt_no=1,
                cod_amount=1299,
                customer_name="Kavya Sharma",
                customer_phone_enc=crypto.encrypt("9876543210"),
                phone_hmac=ph1,
                preferred_language="en",
                address_json={"line1": "12 Old Market Rd", "city": "Bengaluru", "pincode": "560001"},
                status="open",
            )
        )
        s.add(
            Conversation(
                id="demo-conv-101",
                awb="DLV900101",
                phone_hmac=ph1,
                channel="web_chat",
                state="collecting_address",
                language="en",
                collected_json={
                    "address": {
                        "line1": "Flat 302, Shanti Apartments, Sector 21",
                        "landmark": "SBI ATM",
                    },
                    "expected_field": "pincode",
                },
                created_at=now - timedelta(minutes=28),
                updated_at=now - timedelta(minutes=4),
            )
        )
        s.add_all(
            [
                Message(
                    conversation_id="demo-conv-101",
                    sender="agent",
                    text="Hi Kavya, your Snitch order (AWB ...0101, COD ₹1,299) couldn't be delivered due to an address issue. Please share your complete address, landmark, and 6-digit pincode.",
                    masked_text="Hi [CUSTOMER_NAME], your Snitch order (AWB ...0101, COD ₹1,299) couldn't be delivered due to an address issue. Please share your complete address, landmark, and 6-digit pincode.",
                    created_at=now - timedelta(minutes=28),
                ),
                Message(
                    conversation_id="demo-conv-101",
                    sender="customer",
                    text="It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 56003, call 9876543210",
                    masked_text="It is [ADDRESS], near [LANDMARK], pincode [PINCODE], call [PHONE]",
                    created_at=now - timedelta(minutes=5),
                ),
                Message(
                    conversation_id="demo-conv-101",
                    sender="agent",
                    text="I've saved your address and landmark, but 56003 doesn't look like a valid 6-digit pincode. Could you please share just the 6-digit pincode?",
                    masked_text="I've saved your address and landmark, but [PINCODE] doesn't look like a valid 6-digit pincode. Could you please share just the 6-digit pincode?",
                    created_at=now - timedelta(minutes=4),
                ),
                TimelineEvent(
                    awb="DLV900101",
                    event_type="ndr_ingested_poll",
                    actor="poller",
                    metadata_json={"ndr_id": "NDR-DEMO-101"},
                    created_at=now - timedelta(minutes=29),
                ),
                TimelineEvent(
                    awb="DLV900101",
                    event_type="address_extracted",
                    actor="local_extractor",
                    metadata_json={"has_line1": True, "has_landmark": True, "pincode_status": "invalid_format"},
                    created_at=now - timedelta(minutes=5),
                ),
                TimelineEvent(
                    awb="DLV900101",
                    event_type="validation_failed",
                    actor="validator",
                    metadata_json={"field": "pincode", "reason": "expected_6_digits"},
                    created_at=now - timedelta(minutes=4),
                ),
            ]
        )

        # 2. Hinglish resolved reattempt (with reconciled dropped write + LLM usage log!)
        ph2 = compute_phone_hmac("9876543211", pepper)
        s.add(
            Shipment(
                awb="DLV900102",
                ndr_id="NDR-DEMO-102",
                brand="boAt",
                reason_code="CUSTOMER_NOT_REACHABLE",
                attempt_no=1,
                cod_amount=1499,
                customer_name="Rohan Verma",
                customer_phone_enc=crypto.encrypt("9876543211"),
                phone_hmac=ph2,
                preferred_language="hinglish",
                address_json={"line1": "24 MG Road", "city": "Pune", "pincode": "411001"},
                status="reattempt_scheduled",
                last_reconciled_at=now - timedelta(minutes=12),
            )
        )
        s.add(
            Conversation(
                id="demo-conv-102",
                awb="DLV900102",
                phone_hmac=ph2,
                channel="web_chat",
                state="resolved",
                language="hinglish",
                outcome="reattempt",
                created_at=now - timedelta(minutes=45),
                updated_at=now - timedelta(minutes=12),
                resolved_at=now - timedelta(minutes=12),
            )
        )
        s.add_all(
            [
                Message(
                    conversation_id="demo-conv-102",
                    sender="agent",
                    text="Namaste Rohan! Aapka boAt order (AWB ...0102, COD ₹1,499) deliver nahi ho paya kyunki phone reachable nahi tha. Kab deliver karein?",
                    masked_text="Namaste [CUSTOMER_NAME]! Aapka boAt order (AWB ...0102, COD ₹1,499) deliver nahi ho paya kyunki phone reachable nahi tha. Kab deliver karein?",
                    created_at=now - timedelta(minutes=45),
                ),
                Message(
                    conversation_id="demo-conv-102",
                    sender="customer",
                    text="Kal shaam ko deliver kar do please",
                    masked_text="Kal shaam ko deliver kar do please",
                    created_at=now - timedelta(minutes=20),
                ),
                Message(
                    conversation_id="demo-conv-102",
                    sender="agent",
                    text="Confirm kar dijiye: kal shaam (evening slot) ko delivery reschedule karein?",
                    masked_text="Confirm kar dijiye: kal shaam (evening slot) ko delivery reschedule karein?",
                    created_at=now - timedelta(minutes=19),
                ),
                Message(
                    conversation_id="demo-conv-102",
                    sender="customer",
                    text="Haan sahi hai",
                    masked_text="Haan sahi hai",
                    created_at=now - timedelta(minutes=13),
                ),
                Message(
                    conversation_id="demo-conv-102",
                    sender="agent",
                    text="Dhanyavaad! Aapki delivery kal shaam ke liye reschedule ho gayi hai.",
                    masked_text="Dhanyavaad! Aapki delivery kal shaam ke liye reschedule ho gayi hai.",
                    created_at=now - timedelta(minutes=12),
                ),
                PendingWrite(
                    action_intent_id="demo-intent-102",
                    idempotency_key="ndr-demo-intent-102",
                    awb="DLV900102",
                    ndr_id="NDR-DEMO-102",
                    conversation_id="demo-conv-102",
                    action="reattempt",
                    payload_json={"date": (now + timedelta(days=1)).date().isoformat(), "slot": "evening"},
                    status="reconciled",
                    attempts=2,
                    last_http_status=504,
                    last_error="ReadTimeout -> reconciled via GET /v1/shipments/DLV900102",
                ),
                TimelineEvent(
                    awb="DLV900102",
                    event_type="tms_write_reconciled",
                    actor="write_executor",
                    metadata_json={
                        "action_intent_id": "demo-intent-102",
                        "idempotency_key": "ndr-demo-intent-102",
                        "verified_via": "GET /v1/shipments/DLV900102",
                    },
                    created_at=now - timedelta(minutes=12),
                ),
                UsageLog(
                    conversation_id="demo-conv-102",
                    provider="gemini",
                    model="gemini-3.5-flash-lite",
                    input_tokens=420,
                    output_tokens=95,
                    cost_inr=0.042,
                ),
            ]
        )

        # 3. Hindi (Devanagari) escalated no_reply after 1/1 reminder
        ph3 = compute_phone_hmac("9876543212", pepper)
        s.add(
            Shipment(
                awb="DLV900103",
                ndr_id="NDR-DEMO-103",
                brand="Mamaearth",
                reason_code="FUTURE_DELIVERY_REQUESTED",
                attempt_no=2,
                cod_amount=649,
                customer_name="Amit Kumar",
                customer_phone_enc=crypto.encrypt("9876543212"),
                phone_hmac=ph3,
                preferred_language="hi",
                address_json={"line1": "Sector 14", "city": "Jaipur", "pincode": "302001"},
                status="open",
            )
        )
        s.add(
            Conversation(
                id="demo-conv-103",
                awb="DLV900103",
                phone_hmac=ph3,
                channel="web_chat",
                state="escalated",
                language="hi",
                outcome="no_reply",
                reminder_sent_at=now - timedelta(minutes=50),
                created_at=now - timedelta(minutes=90),
                updated_at=now - timedelta(minutes=15),
            )
        )
        s.add_all(
            [
                Message(
                    conversation_id="demo-conv-103",
                    sender="agent",
                    text="नमस्ते Amit, आपका Mamaearth ऑर्डर (AWB ...0103, COD ₹649) डिलीवरी के लिए तैयार है। कृपया बताएं आप किस दिन और समय पर ऑर्डर लेना चाहेंगे?",
                    masked_text="नमस्ते [CUSTOMER_NAME], आपका Mamaearth ऑर्डर (AWB ...0103, COD ₹649) डिलीवरी के लिए तैयार है। कृपया बताएं आप किस दिन और समय पर ऑर्डर लेना चाहेंगे?",
                    created_at=now - timedelta(minutes=90),
                ),
                Message(
                    conversation_id="demo-conv-103",
                    sender="agent",
                    text="रिमाइंडर: आपका Mamaearth ऑर्डर अभी प्रतीक्षा में है। कृपया नया डिलीवरी समय बताएं।",
                    masked_text="रिमाइंडर: आपका Mamaearth ऑर्डर अभी प्रतीक्षा में है। कृपया नया डिलीवरी समय बताएं।",
                    created_at=now - timedelta(minutes=50),
                ),
                TimelineEvent(
                    awb="DLV900103",
                    event_type="reminder_sent",
                    actor="scheduler",
                    metadata_json={"count": 1, "max_reminders": 1},
                    created_at=now - timedelta(minutes=50),
                ),
                TimelineEvent(
                    awb="DLV900103",
                    event_type="conversation_escalated",
                    actor="scheduler",
                    metadata_json={"reason": "no_reply_after_single_reminder"},
                    created_at=now - timedelta(minutes=15),
                ),
            ]
        )

        # 4. Tamil open conversation
        ph4 = compute_phone_hmac("9876543213", pepper)
        s.add(
            Shipment(
                awb="DLV900104",
                ndr_id="NDR-DEMO-104",
                brand="Plum",
                reason_code="COD_NOT_READY",
                attempt_no=1,
                cod_amount=899,
                customer_name="Priya Nair",
                customer_phone_enc=crypto.encrypt("9876543213"),
                phone_hmac=ph4,
                preferred_language="ta",
                address_json={"line1": "Anna Nagar", "city": "Chennai", "pincode": "600040"},
                status="open",
            )
        )
        s.add(
            Conversation(
                id="demo-conv-104",
                awb="DLV900104",
                phone_hmac=ph4,
                channel="web_chat",
                state="open",
                language="ta",
                created_at=now - timedelta(minutes=10),
                updated_at=now - timedelta(minutes=10),
            )
        )
        s.add(
            Message(
                conversation_id="demo-conv-104",
                sender="agent",
                text="வணக்கம் Priya, உங்கள் Plum ஆர்டர் (AWB ...0104, COD ₹899) பணம் தயாராக இல்லாததால் டெலிவரி செய்ய முடியவில்லை. ஆன்லைனில் செலுத்த அல்லது வேறு நாள் டெலிவரி வேண்டுமா?",
                masked_text="வணக்கம் [CUSTOMER_NAME], உங்கள் Plum ஆர்டர் (AWB ...0104, COD ₹899) பணம் தயாராக இல்லாததால் டெலிவரி செய்ய முடியவில்லை. ஆன்லைனில் செலுத்த அல்லது வேறு நாள் டெலிவரி வேண்டுமா?",
                created_at=now - timedelta(minutes=10),
            )
        )

        # 5. Escalated ambiguous TMS write (to test Manual Retry button)
        ph5 = compute_phone_hmac("9876543214", pepper)
        s.add(
            Shipment(
                awb="DLV900105",
                ndr_id="NDR-DEMO-105",
                brand="Bewakoof",
                reason_code="CUSTOMER_REFUSED",
                attempt_no=2,
                cod_amount=799,
                customer_name="Vikram Singh",
                customer_phone_enc=crypto.encrypt("9876543214"),
                phone_hmac=ph5,
                preferred_language="en",
                address_json={"line1": "Koregaon Park", "city": "Pune", "pincode": "411001"},
                status="open",
            )
        )
        s.add(
            Conversation(
                id="demo-conv-105",
                awb="DLV900105",
                phone_hmac=ph5,
                channel="web_chat",
                state="escalated",
                language="en",
                created_at=now - timedelta(minutes=35),
                updated_at=now - timedelta(minutes=8),
            )
        )
        s.add_all(
            [
                PendingWrite(
                    action_intent_id="demo-intent-105",
                    idempotency_key="ndr-demo-intent-105",
                    awb="DLV900105",
                    ndr_id="NDR-DEMO-105",
                    conversation_id="demo-conv-105",
                    action="rto",
                    payload_json={"reason": "customer_refused"},
                    status="escalated",
                    attempts=3,
                    last_http_status=502,
                    last_error="Bad Gateway after 3 retries; GET reconciliation ambiguous.",
                ),
                TimelineEvent(
                    awb="DLV900105",
                    event_type="tms_write_escalated",
                    actor="write_executor",
                    metadata_json={
                        "action_intent_id": "demo-intent-105",
                        "idempotency_key": "ndr-demo-intent-105",
                        "attempts": 3,
                    },
                    created_at=now - timedelta(minutes=8),
                ),
            ]
        )

        # 6. Permanently opted-out customer (STOP)
        ph6 = compute_phone_hmac("9876543215", pepper)
        s.add(
            Shipment(
                awb="DLV900106",
                ndr_id="NDR-DEMO-106",
                brand="Wakefit",
                reason_code="CUSTOMER_NOT_REACHABLE",
                attempt_no=1,
                cod_amount=1649,
                customer_name="Neha Joshi",
                customer_phone_enc=crypto.encrypt("9876543215"),
                phone_hmac=ph6,
                preferred_language="hinglish",
                address_json={"line1": "Indiranagar", "city": "Bengaluru", "pincode": "560038"},
                status="opted_out",
                opted_out=True,
            )
        )
        s.add(CustomerOptOut(phone_hmac=ph6, source_awb="DLV900106", reason="customer_stop", tms_opt_out_synced=True))
        s.add(
            Conversation(
                id="demo-conv-106",
                awb="DLV900106",
                phone_hmac=ph6,
                channel="web_chat",
                state="opted_out",
                language="hinglish",
                outcome="opt_out",
                created_at=now - timedelta(minutes=60),
                updated_at=now - timedelta(minutes=55),
                resolved_at=now - timedelta(minutes=55),
            )
        )
        s.add_all(
            [
                Message(
                    conversation_id="demo-conv-106",
                    sender="customer",
                    text="stop bhejna band karo",
                    masked_text="stop bhejna band karo",
                    created_at=now - timedelta(minutes=56),
                ),
                Message(
                    conversation_id="demo-conv-106",
                    sender="agent",
                    text="Aapko aage koi automated delivery message nahi bheja jayega. Dhanyavaad.",
                    masked_text="Aapko aage koi automated delivery message nahi bheja jayega. Dhanyavaad.",
                    created_at=now - timedelta(minutes=55),
                ),
                TimelineEvent(
                    awb="DLV900106",
                    event_type="opt_out_executed",
                    actor="safety",
                    metadata_json={"tms_opt_out_synced": True, "scope": "customer_phone_hmac"},
                    created_at=now - timedelta(minutes=55),
                ),
            ]
        )

        await s.commit()
        print("Seeded 6 local demo NDR shipments: DLV900101..DLV900106")


if __name__ == "__main__":
    asyncio.run(seed())
