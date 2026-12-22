from __future__ import annotations

import re
from typing import Any

# NOTE: Careful NOT to match abusive English phrases like "stop wasting my time".
_OPT_OUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*stop\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(
        r"\bstop\s+(?:messaging|messages|texting|sending|contacting|calling|bhejna|karo|sms|whatsapp|spamming)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:bhejna\s+band\s+karo|message\s+band\s+karo|msg\s+band\s+karo|mat\s+bhejo|message\s+mat\s+karo|contact\s+mat\s+karo)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:unsubscribe|opt\s*-?\s*out|do\s+not\s+(?:message|contact|text|call)|"
        r"don'?t\s+(?:message|contact|text|call)|never\s+(?:message|contact|text|call)|"
        r"remove\s+me\s+from\s+(?:this|your)\s+list)\b",
        re.IGNORECASE,
    ),
    re.compile(r"संदेश\s*बंद|मैसेज\s*बंद|मैसेज\s*मत\s*भेजो|संपर्क\s*मत\s*करो|रोक\s*दो|बंद\s*करो", re.IGNORECASE),
    re.compile(r"செய்தி\s*அனுப்ப\s*வேண்டாம்|மெசேஜ்\s*வேண்டாம்|தொடர்பு\s*கொள்ள\s*வேண்டாம்|நிறுத்துங்கள்|நிறுத்து", re.IGNORECASE),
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

# Shared Indian mobile candidate recognizer (reused by extractors.py so pincode
# parsing never collides with phone digits). Allows +91, (+91), 91, leading 0,
# spaces, hyphens, and standard 10 / 5+5 / 3+3+4 / 4+3+3 groupings.
PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\d)"
    r"(?:\(\s*\+?91\s*\)|\+?91|0)?[\s\-]?"
    r"(?:[6-9]\d{9}|[6-9]\d{4}[\s\-]\d{5}|[6-9]\d{2}[\s\-]\d{3}[\s\-]\d{4}|[6-9]\d{3}[\s\-]\d{3}[\s\-]\d{3})"
    r"(?!\d)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PINCODE_TOKEN_RE = re.compile(r"(?<!\d)\d{5,7}(?!\d)")
_SELF_INTRO_NAME_RE = re.compile(
    r"\b(?:my\s+name\s+is|mera\s+naam|i\s+am|this\s+is)\s+([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20})?)",
)
# Mask obvious street address lines in residual text after local extraction
_ADDRESS_HINT_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|apt|apartment|sector|cross|lane|road|rd|street|st|nagar|colony|extension|marg|enclave)\b[^.!?\n]{0,80}",
    re.IGNORECASE,
)

# Allowlist of non-PII fields allowed in outbound LLM classification context.
_ALLOWED_LLM_CONTEXT_KEYS = frozenset(
    {
        "reason_code",
        "brand",
        "brand_config",
        "state",
        "language_hint",
        "city",
        "cod_amount",
        "masked_message",
        "address_flags",
        "pending_action",
        "pending_reattempt",
        "expected_field",
    }
)
_ALLOWED_BRAND_CFG_KEYS = frozenset({"tone", "languages", "allowed_actions"})
_ALLOWED_ADDRESS_FLAG_KEYS = frozenset(
    {"has_line1", "has_landmark", "has_valid_pincode", "pincode_status", "touched_address_fields"}
)
_ALLOWED_REATTEMPT_DRAFT_KEYS = frozenset({"date", "slot"})


def _scrub_outbound_value(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = PHONE_CANDIDATE_RE.sub("[PHONE]", value)
        cleaned = _EMAIL_RE.sub("[EMAIL]", cleaned)
        cleaned = _PINCODE_TOKEN_RE.sub("[PINCODE]", cleaned)
        return cleaned
    if isinstance(value, list):
        return [_scrub_outbound_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _scrub_outbound_value(v) for k, v in value.items()}
    return value


def sanitize_llm_context(context: dict[str, Any]) -> dict[str, Any]:
    """Enforce a strict non-PII allowlist and recursive phone/email/PIN scrub."""
    if not isinstance(context, dict):
        return {}
    safe: dict[str, Any] = {}
    for key, val in context.items():
        if key not in _ALLOWED_LLM_CONTEXT_KEYS:
            continue
        if key == "brand_config" and isinstance(val, dict):
            safe[key] = {
                k: _scrub_outbound_value(v)
                for k, v in val.items()
                if k in _ALLOWED_BRAND_CFG_KEYS
            }
        elif key == "address_flags" and isinstance(val, dict):
            safe[key] = {
                k: _scrub_outbound_value(v)
                for k, v in val.items()
                if k in _ALLOWED_ADDRESS_FLAG_KEYS
            }
        elif key == "pending_reattempt" and isinstance(val, dict):
            safe[key] = {
                k: _scrub_outbound_value(v)
                for k, v in val.items()
                if k in _ALLOWED_REATTEMPT_DRAFT_KEYS
            }
        else:
            safe[key] = _scrub_outbound_value(val)
    return safe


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

    # 2. Pattern-based scrubbers for any unstored phone / email / self-introduced name / street / pincode digits
    masked = PHONE_CANDIDATE_RE.sub("[PHONE]", masked)
    masked = _EMAIL_RE.sub("[EMAIL]", masked)
    masked = _SELF_INTRO_NAME_RE.sub(
        lambda m: m.group(0).replace(m.group(1), "[CUSTOMER_NAME]"), masked
    )
    if mask_address_hints:
        masked = _ADDRESS_HINT_RE.sub("[ADDRESS]", masked)
    masked = _PINCODE_TOKEN_RE.sub("[PINCODE]", masked)

    return masked
