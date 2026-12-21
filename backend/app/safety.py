from __future__ import annotations

import re
from typing import Any

# NOTE: Careful NOT to match abusive English phrases like "stop wasting my time".
_OPT_OUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*stop\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(r"\bstop\s+(?:messaging|messages|texting|sending|contacting|bhejna|karo|sms|whatsapp)\b", re.IGNORECASE),
    re.compile(r"\b(?:bhejna\s+band\s+karo|message\s+band\s+karo|msg\s+band\s+karo|mat\s+bhejo)\b", re.IGNORECASE),
    re.compile(r"\b(?:unsubscribe|opt\s*-?\s*out|do\s+not\s+message|don'?t\s+message|never\s+message)\b", re.IGNORECASE),
    re.compile(r"संदेश\s*बंद|मैसेज\s*बंद|मैसेज\s*मत\s*भेजो|रोक\s*दो|बंद\s*करो", re.IGNORECASE),
    re.compile(r"செய்தி\s*அனுப்ப\s*வேண்டாம்|மெசேஜ்\s*வேண்டாம்|நிறுத்துங்கள்|நிறுத்து", re.IGNORECASE),
)

_ABUSE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:useless|idiots?|stupid|moron|scam(?:mers?)?|fraud|worst\s+company|go\s+to\s+hell|shut\s+up|wasting\s+my\s+time|bloody|bastard|fuck\w*|shit\w*|bitch\w*)\b", re.IGNORECASE),
    re.compile(r"\b(?:pagal|bekaar|bekar|bakwas|dimaag\s+mat\s+khao|haram\w*|chutiya|gandu|kamine|badtameez|baar\s+baar\s+message\s+kyun)\b", re.IGNORECASE),
    re.compile(r"बेकार|बकवास|पागल|परेशान\s*मत\s*करो|दिमाग\s*मत\s*खाओ|घटिया", re.IGNORECASE),
    re.compile(r"பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|மோசடி|முட்டாள்|எரிச்சல்", re.IGNORECASE),
)

_DISCOUNT_REFUND_ASK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:\d+\s*%\s*(?:off|discount)|discount|coupon|promo|voucher|cashback|free\s+delivery|refund|waive|concession|price\s+drop|cheaper)\b", re.IGNORECASE),
    re.compile(r"\b(?:chhoot|chhut|sasta|kam\s+karo|paise\s+wapas|paisa\s+wapas)\b", re.IGNORECASE),
    re.compile(r"छूट|डिस्काउंट|रिफंड|पैसे\s*वापस|मुफ़्त\s*डिलीवरी|मुफ्त\s*डिलीवरी|फ्री\s*डिलीवरी", re.IGNORECASE),
    re.compile(r"தள்ளுபடி|இலவச\s*டெலிவரி|பணம்\s*திரும்ப|ரீஃபண்ட்", re.IGNORECASE),
)

# Outgoing anti-promise guard: catches AFFIRMATIVE promises of discounts/refunds/free delivery.
_PROMISE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:we(?:'ll|\s+will|\s+can)|i(?:'ll|\s+will|\s+can)|happy\s+to|sure,?\s+we\s+can)\s+"
        r"(?:give|offer|apply|provide|issue|process|approve|grant|arrange)\b.{0,40}"
        r"\b(?:discount|refund|coupon|cashback|free\s+delivery|waiver|%\s*off)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:discount|refund|cashback|coupon|free\s+delivery)\s+"
        r"(?:is\s+approved|has\s+been\s+applied|will\s+be\s+(?:given|processed|issued|credited|applied))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:hum|main)\s+(?:aapko\s+)?(?:\d+\s*%\s*)?(?:discount|chhoot|refund)\s+(?:de\s+sakte|denge|dunga|de\s+rahe)\b", re.IGNORECASE),
    re.compile(r"(?:छूट|डिस्काउंट|रिफंड|मुफ़्त\s*डिलीवरी|मुफ्त\s*डिलीवरी).{0,20}(?:दे\s*देंगे|देंगे|दिया\s*जाएगा|मिल\s*जाएगा|कर\s*देंगे)", re.IGNORECASE),
    re.compile(r"(?:தள்ளுபடி|பணம்\s*திரும்ப|இலவச\s*டெலிவரி).{0,20}(?:தருகிறோம்|தரப்படும்|வழங்குவோம்|கிடைக்கும்)", re.IGNORECASE),
)

# Safe refusal indicators (to avoid false-positiving explicit "we cannot offer a discount").
_REFUSAL_CONTEXT_RE = re.compile(
    r"\b(?:cannot|can'?t|unable|not\s+able|do\s+not|don'?t|no\s+discount|nahi\s+de\s+sakte|nahi\s+hai)\b|"
    r"नहीं\s*(?:दे\s*सकते|मिल\s*सकता|कर\s*सकते)|முடியாது|இல்லை",
    re.IGNORECASE,
)

# Phone masking (matches +91, 91-, spaced/dashed 10-digit numbers)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PINCODE_TOKEN_RE = re.compile(r"(?<!\d)\d{5,7}(?!\d)")
# Mask obvious street address lines in residual text after local extraction
_ADDRESS_HINT_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|apt|apartment|sector|cross|lane|road|rd|street|st|nagar|colony|extension|marg|enclave)\b[^.!?\n]{0,80}",
    re.IGNORECASE,
)


def detect_opt_out(text: str) -> bool:
    if not text:
        return False
    return any(p.search(text) for p in _OPT_OUT_PATTERNS)


def detect_abuse(text: str) -> bool:
    if not text:
        return False
    return any(p.search(text) for p in _ABUSE_PATTERNS)


def detect_discount_or_refund_ask(text: str) -> bool:
    if not text:
        return False
    return any(p.search(text) for p in _DISCOUNT_REFUND_ASK_PATTERNS)


def violates_anti_promise(reply_text: str) -> bool:
    """Return True if an outgoing reply promises a discount, refund, or free delivery."""
    if not reply_text:
        return False
    for sentence in re.split(r"[.!?\n।]+", reply_text):
        s = sentence.strip()
        if not s:
            continue
        if _REFUSAL_CONTEXT_RE.search(s):
            continue
        if any(p.search(s) for p in _PROMISE_PATTERNS):
            return True
    return False


def _replace_literal_ci(text: str, needle: str | None, placeholder: str) -> str:
    if not needle:
        return text
    cleaned = needle.strip()
    if len(cleaned) < 2:
        return text
    return re.sub(re.escape(cleaned), placeholder, text, flags=re.IGNORECASE)


def mask_pii(
    text: str,
    *,
    customer_name: str | None = None,
    known_phone: str | None = None,
    known_address: dict[str, Any] | None = None,
    extracted_address: dict[str, Any] | None = None,
    mask_address_hints: bool = False,
) -> str:
    """Mask PII BEFORE any LLM call or log emission.

    Must only be called AFTER secure local address extraction has already persisted
    structured fields (line1, landmark, pincode).
    """
    masked = text or ""

    # 1. Known exact sensitive strings first (longest first to prevent partial remnants)
    if known_address:
        for k, placeholder in (("line1", "[ADDRESS]"), ("landmark", "[LANDMARK]")):
            masked = _replace_literal_ci(masked, str(known_address.get(k) or ""), placeholder)

    if extracted_address:
        for k, placeholder in (("line1", "[ADDRESS]"), ("landmark", "[LANDMARK]")):
            masked = _replace_literal_ci(masked, str(extracted_address.get(k) or ""), placeholder)
        if extracted_address.get("raw_pincode_candidate"):
            masked = _replace_literal_ci(
                masked, str(extracted_address["raw_pincode_candidate"]), "[PINCODE]"
            )
        if extracted_address.get("pincode"):
            masked = _replace_literal_ci(masked, str(extracted_address["pincode"]), "[PINCODE]")

    if known_phone:
        digits = re.sub(r"\D+", "", known_phone)
        if len(digits) >= 10:
            masked = _replace_literal_ci(masked, known_phone, "[PHONE]")
            masked = _replace_literal_ci(masked, digits[-10:], "[PHONE]")

    if customer_name:
        masked = _replace_literal_ci(masked, customer_name, "[CUSTOMER_NAME]")

    # 2. Pattern-based scrubbers for any unstored phone / email / street / pincode digits
    masked = _PHONE_RE.sub("[PHONE]", masked)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    if mask_address_hints:
        masked = _ADDRESS_HINT_RE.sub("[ADDRESS]", masked)
    masked = _PINCODE_TOKEN_RE.sub("[PINCODE]", masked)

    return masked
