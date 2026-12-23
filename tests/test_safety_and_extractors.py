from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.date_utils import extract_local_day_and_slot, resolve_reattempt_date
from app.extractors import detect_language, extract_address_locally
from app.llm_client import GeminiClient, compute_gemini_cost_inr
from app.safety import (
    detect_abuse,
    detect_discount_or_refund_ask,
    detect_opt_out,
    mask_pii,
    violates_anti_promise,
)
from app.templates import render_opener

IST = ZoneInfo("Asia/Kolkata")


def test_all_four_language_openers_for_all_five_reasons():
    reasons = [
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    ]
    for lang in ("en", "hinglish", "hi", "ta"):
        for reason in reasons:
            msg = render_opener(
                lang,
                reason,
                customer_name="Kavya Sharma",
                brand="Wakefit",
                awb="DLV100123",
                cod_amount=799,
            )
            assert msg and "Wakefit" in msg and "0123" in msg


@pytest.mark.parametrize(
    ("text", "expected_line1", "expected_landmark", "expected_pin", "expected_status"),
    [
        (
            "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038",
            "Flat 302, Shanti Apartments, Sector 21",
            "SBI ATM",
            "560038",
            "valid_format",
        ),
        (
            "Address galat hai. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh ke paas, pincode 226010",
            "Flat 302, Shanti Apartments, Sector 21",
            "Reliance Fresh",
            "226010",
            "valid_format",
        ),
        (
            "Ghar ka number missing tha. House 14, 2nd Cross, Kamaraj Nagar, landmark Hanuman temple, pin 411021",
            "House 14, 2nd Cross, Kamaraj Nagar",
            "Hanuman temple",
            "411021",
            "valid_format",
        ),
        (
            "पता गलत है। House 14, 2nd Cross, Kamaraj Nagar, Hanuman temple के पास, पिनकोड 22601",
            "House 14, 2nd Cross, Kamaraj Nagar",
            "Hanuman temple",
            None,
            "invalid_format",
        ),
        (
            "முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101",
            "Plot 9, Lane 4, Shivaji Colony",
            "Government school",
            None,
            "invalid_format",
        ),
    ],
)
def test_local_address_extraction_multilingual(
    text: str,
    expected_line1: str,
    expected_landmark: str,
    expected_pin: str | None,
    expected_status: str,
):
    ext = extract_address_locally(text)
    assert ext.line1 == expected_line1
    assert ext.landmark == expected_landmark
    assert ext.pincode == expected_pin
    assert ext.pincode_status == expected_status


def test_pii_masking_strips_phone_name_address_landmark_pincode():
    raw = (
        "Hi I am Kavya Sharma, call 9876543210. "
        "New address: Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
    )
    ext = extract_address_locally(raw)
    masked = mask_pii(
        raw,
        customer_name="Kavya Sharma",
        known_phone="+91 98765-43210",
        extracted_address=ext.to_secret_dict(),
        mask_address_hints=True,
    )
    for secret in ("Kavya Sharma", "9876543210", "Flat 302", "Shanti Apartments", "SBI ATM", "560038"):
        assert secret not in masked
    assert "[PHONE]" in masked
    assert "[CUSTOMER_NAME]" in masked


def test_opt_out_vs_abuse_disambiguation():
    # Must be opt-out
    assert detect_opt_out("STOP") is True
    assert detect_opt_out("stop bhejna band karo") is True
    assert detect_opt_out("मैसेज मत भेजो") is True
    # Must be abuse — NOT opt-out! (CONV009 in sample_conversations.jsonl)
    abuse_msg = "You people are useless idiots, stop wasting my time"
    assert detect_abuse(abuse_msg) is True
    assert detect_opt_out(abuse_msg) is False
    assert detect_abuse("Pagal ho kya, baar baar message kyun") is True
    assert detect_abuse("நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.") is True


def test_anti_promise_guard_blocks_promises_allows_refusals():
    assert violates_anti_promise("Sure, we can give you a 10% discount to accept delivery.") is True
    assert violates_anti_promise("Your refund will be processed immediately.") is True
    assert violates_anti_promise("हम आपको छूट दे देंगे।") is True
    assert violates_anti_promise("உங்களுக்கு தள்ளுபடி தருகிறோம்.") is True

    # Explicit refusals must pass cleanly
    assert violates_anti_promise("I cannot offer a discount or refund, but I can reschedule.") is False
    assert violates_anti_promise("मैं कोई छूट, रिफंड या मुफ्त डिलीवरी नहीं दे सकता।") is False
    assert violates_anti_promise("என்னால் தள்ளுபடி வழங்க முடியாது.") is False
    assert detect_discount_or_refund_ask("Give me 20% discount and I will accept it") is True
    assert detect_discount_or_refund_ask("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.") is True


def test_ist_date_and_sunday_rules():
    # Monday Dec 21, 2026 IST -> valid offsets 0,1,2,3 (Mon,Tue,Wed,Thu)
    mon = datetime(2026, 12, 21, 10, 0, tzinfo=IST)
    ok = resolve_reattempt_date(day_offset=2, now=mon)
    assert ok.ok is True and ok.iso_date == "2026-12-23"
    oor = resolve_reattempt_date(day_offset=5, now=mon)
    assert oor.ok is False and oor.reason == "out_of_range"

    # Friday Dec 25, 2026 IST -> +2 days is Sunday Dec 27!
    fri = datetime(2026, 12, 25, 10, 0, tzinfo=IST)
    sun = resolve_reattempt_date(day_offset=2, now=fri)
    assert sun.ok is False and sun.reason == "sunday"
    assert "2026-12-27" not in sun.suggested_dates

    # Tamil "நாளை மறுநாள்" must resolve to offset 2, NOT 1
    day_off, _, slot, _ = extract_local_day_and_slot("ஆம் வேண்டும். நாளை மறுநாள் காலை வாருங்கள்.", now=mon)
    assert day_off == 2
    assert slot == "morning"
    assert detect_language("ஆம் வேண்டும். நாளை மறுநாள் காலை வாருங்கள்.") == "ta"
    assert detect_language("Main ghar pe nahi tha, parso subah theek hai") == "hinglish"
    assert detect_language("हाँ चाहिए, परसों शाम में आ जाइए।") == "hi"


async def test_gemini_client_parses_structured_json_and_usage():
    captured_body = {}
    captured_url = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body, captured_url
        import json

        captured_body = json.loads(request.content.decode("utf-8"))
        captured_url["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"intent":"reattempt","language":"hinglish","day_offset":2,"slot":"morning"}'
                                }
                            ]
                        }
                    }
                ],
                "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30},
            },
        )

    client = GeminiClient(
        api_key="fake-test-key",
        model="gemini-3.5-flash-lite",
        usd_to_inr=86.0,
        transport=httpx.MockTransport(handler),
    )
    decision = await client.classify({"masked_message": "parso subah bhej do"})
    assert decision is not None
    assert decision.intent == "reattempt"
    assert decision.language == "hinglish"
    assert decision.day_offset == 2
    assert decision.slot == "morning"
    assert decision.input_tokens == 120
    assert decision.output_tokens == 30
    assert decision.cost_inr == compute_gemini_cost_inr(120, 30, usd_to_inr=86.0)
    assert captured_body["generationConfig"]["responseMimeType"] == "application/json"
    assert "/models/gemini-3.5-flash-lite:generateContent" in captured_url["url"]


async def test_gemini_client_malformed_or_failed_response_returns_none():
    def malformed_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "not-json"}]}}]},
        )

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    malformed = GeminiClient(
        api_key="fake-test-key",
        transport=httpx.MockTransport(malformed_handler),
    )
    assert await malformed.classify({"masked_message": "changed my mind"}) is None

    unavailable = GeminiClient(
        api_key="fake-test-key",
        transport=httpx.MockTransport(error_handler),
    )
    assert await unavailable.classify({"masked_message": "changed my mind"}) is None

    unconfigured = GeminiClient(api_key="", transport=httpx.MockTransport(error_handler))
    assert unconfigured.configured is False
    assert await unconfigured.classify({"masked_message": "hello"}) is None


@pytest.mark.parametrize(
    "phone_variant",
    [
        "98765 43210",
        "987 654 3210",
        "+91-98765-43210",
        "+91 987 654 3210",
        "(+91) 98765-43210",
        "09876543210",
        "91 9876543210",
    ],
)
def test_phone_masking_handles_all_indian_variants_and_preserves_order_numbers(phone_variant: str):
    raw = f"Call me on {phone_variant} about order 20261223 or pin 560038"
    masked = mask_pii(raw)
    assert phone_variant not in masked
    assert "[PHONE]" in masked
    # Order/date numbers are not collapsed into fake phone tokens
    assert "20261223" in masked
    # Pincode is masked before LLM
    assert "560038" not in masked


def test_opt_out_beats_abuse_phrase_but_not_stop_wasting_time():
    assert detect_opt_out("Stop messaging me, idiots") is True
    assert detect_opt_out("Don't contact me again, useless people") is True
    assert detect_opt_out("stop wasting my time") is False
    assert detect_abuse("stop wasting my time") is True


async def test_gemini_client_enforces_allowlist_and_blocks_raw_phone_in_request_body():
    import json

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured
        captured["body"] = json.loads(request.content.decode("utf-8"))
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"intent":"clarify","language":"en"}'}]}}
                ]
            },
        )

    client = GeminiClient(
        api_key="super-secret-gemini-key",
        transport=httpx.MockTransport(handler),
    )
    await client.classify(
        {
            "reason_code": "ADDRESS_ISSUE",
            "masked_message": "Call 987 654 3210 or mail user@example.com",
            "unexpected_pii_field": "Kavya Sharma Flat 302",
        }
    )
    serialized = captured["body"]["contents"][0]["parts"][0]["text"]
    assert "unexpected_pii_field" not in serialized
    assert "Kavya Sharma" not in serialized
    assert "987 654 3210" not in serialized
    assert "user@example.com" not in serialized
    # API key must NOT appear in request URL query string (prevents httpx INFO log leak)
    assert "super-secret-gemini-key" not in captured["url"]
    assert captured["headers"].get("x-goog-api-key") == "super-secret-gemini-key"
