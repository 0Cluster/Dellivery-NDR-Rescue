from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Detect language/script cleanly for all 4 mandatory Track A languages.
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_HINGLISH_MARKERS_RE = re.compile(
    r"\b(?:hai|hain|nahi|nahin|haan|han|bhai|bhaiya|kal|parso|aaj|subah|dopahar|shaam|sham|"
    r"ghar|mera|meri|mere|karo|karna|kardo|bhej|bhejo|bhejna|chahiye|sahi|galat|paas|"
    r"theek|thik|abhi|mat|kya|kyun|toh|mein|pe|ko|ka|ki|ke|hun|hoon|tha|thi|aao|jao|"
    r"band|le\s+lunga|lunga|dunga|dena|dega|milega|hoga|pehle|phir|jaldi|batao|jeeta|accha|achha|bejaar|bekaar|bekar|pagal|dimaag|wapas|cancel\s+karo)\b",
    re.IGNORECASE,
)

# Confirmation / negation markers across EN, Hinglish, HI, TA
_CONFIRM_RE = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|ok|okay|sure|correct|confirmed?|right|proceed|go\s+ahead|"
    r"haan|han|ha|sahi\s+hai|haan\s+sahi\s+hai|theek\s+hai|thik\s+hai|bilkul|ji|ji\s+haan|"
    r"हाँ|हां|जी\s*हाँ|सही\s*है|ठीक\s*है|confirm|"
    r"ஆம்|சரி|ஆம்,?\s*சரி|ஆமாம்|ஓகே)"
    r"(?:[\s,.!]+(?:correct|sahi\s+hai|haan|सही\s*है|சரி|please|thanks|ji|"
    r"cancel(?:\s+it|\s+kar\s+do|\s+kardo)?|return(?:\s+it|\s+kar\s+do|\s+kardo)?|"
    r"update(?:\s+it)?|switch(?:\s+it)?|proceed|confirm|do\s+it|"
    r"कर\s*दो|रद्द\s*करें|रद्द\s*कर\s*दो|ரத்து\s*செய்யுங்கள்))*\s*[.!।]*\s*$",
    re.IGNORECASE,
)
_PREPAID_RE = re.compile(
    r"\b(?:prepaid|online\s+pay|pay\s+online|upi|payment\s+link|upi\s+link|card|netbanking|gpay|phonepe|paytm)\b|"
    r"ऑनलाइन\s*भुगतान|ऑनलाइन\s*पे|यूपीआई|ஆன்லைன்|ஆன்லைனில்",
    re.IGNORECASE,
)
_RTO_RE = re.compile(
    r"\b(?:never\s+ordered|didn'?t\s+order|not\s+ordered|cancel\s+it|cancel\s+karo|cancel\s+kar\s+do|cancel\s+kardo|"
    r"don'?t\s+want\s+it|return\s+it|return\s+kar\s+do|return\s+kardo|send\s+it\s+back|rto|"
    r"order\s+(?:hi\s+)?nahi\s+kiya|nahi\s+chahiye|wapas\s+le\s+jao|wapas\s+bhej)\b|"
    r"ऑर्डर\s*नहीं\s*किया|रद्द\s*कीजिए|रद्द\s*करें|रद्द\s*कर\s*दो|वापस\s*ले\s*जाइए|वापस\s*भेज\s*दें|अब\s*नहीं\s*चाहिए|"
    r"ஆர்டர்\s*செய்யவில்லை|ரத்து\s*செய்யுங்கள்|இனி\s*வேண்டாம்|திருப்பி\s*அனுப்புங்கள்",
    re.IGNORECASE,
)
_ADDRESS_INTENT_RE = re.compile(
    r"\b(?:address|addr|pata|ghar\s+ka\s+number|house\s+no|flat|plot|landmark|pincode|pin\s+code|moved|wrong\s+address)\b|"
    r"पता|घर\s*का\s*नंबर|पिनकोड|முகவரி|பின்கோடு",
    re.IGNORECASE,
)
_REATTEMPT_INTENT_RE = re.compile(
    r"\b(?:reattempt|re-attempt|deliver|come|travelling|missed\s+the\s+call|not\s+at\s+home|reschedule|ghar\s+pe\s+nahi)\b|"
    r"भेज\s*दीजिए|आ\s*जाइए|फ़ोन\s*बंद|फोन\s*बंद|वापस\s*भेजो|வாருங்கள்",
    re.IGNORECASE,
)
_OFF_TOPIC_RE = re.compile(
    r"\b(?:cricket|match|score|ipl|movie|weather|recommend\s+a\s+good\s+phone|accha\s+phone\s+batao|joke|recipe)\b|"
    r"मैच|क्रिकेट|மேட்ச்|கிரிக்கெட்",
    re.IGNORECASE,
)

# Pincode patterns (find 5-7 digit candidates, explicitly excluding 10-digit phone numbers)
_PINCODE_LABEL_RE = re.compile(
    r"(?:pincode|pin\s*code|postal\s*code|\bpin\b|पिनकोड|पिन\s*कोड|பின்கோடு)\s*[:\-]?\s*(\d{4,8})\b",
    re.IGNORECASE,
)
_STANDALONE_PIN_RE = re.compile(r"(?<!\d)(\d{5,7})(?!\d)")
_PHONE_STRIP_RE = re.compile(r"(?<!\d)(?:\+?91[\s\-]?)?[6-9]\d{4}[\s\-]?\d{5}(?!\d)")

# Address lead-in prefixes to strip cleanly before extracting line1
_ADDRESS_LEADIN_RE = re.compile(
    r"^(?:.*?(?:full\s+address|new\s+address|address\s+is|address\s+galat\s+hai|"
    r"the\s+address\s+is\s+wrong|house\s+no\s+is\s+missing|ghar\s+ka\s+number\s+missing\s+tha|"
    r"पता\s*गलत\s*है|पता\s*है|முகவரி\s*தவறு)\s*[:.,।\-]*\s*(?:it\s+is\s+|ye\s+hai\s+|yeh\s+hai\s+)?)",
    re.IGNORECASE,
)
_TRAILING_PIN_CLAUSE_RE = re.compile(
    r"[,.\s]*(?:pincode|pin\s*code|postal\s*code|\bpin\b|पिनकोड|पिन\s*कोड|பின்கோடு)?\s*[:\-]?\s*\d{4,8}\s*[.!।]*\s*$",
    re.IGNORECASE,
)

# Landmark extractors across EN, Hinglish, HI, TA
_LANDMARK_PATTERNS: tuple[re.Pattern[str], ...] = (
    # "SBI ATM ke paas" / "SBI ATM के पास" / "Government school அருகில்"
    # Note: avoid \b after Indic combining marks (e.g. Tamil virama ்).
    re.compile(
        r"(?:^|,\s*|\s+)([^,।.!]+?)\s+(?:ke\s+paas|ke\s+pas|के\s*पास|அருகில்)(?=$|\s|[,।.!])",
        re.IGNORECASE,
    ),
    # "landmark: SBI ATM" or "near SBI ATM" or "opp/opposite SBI ATM"
    re.compile(r"(?:^|,\s*|\s+)(?:landmark|near|opp(?:osite)?|behind|beside)\s*[:\-]?\s*([^,।.!]+)", re.IGNORECASE),
)

_HOUSE_OR_STREET_HINT_RE = re.compile(
    r"\b(?:flat|house|h\.?\s*no\.?|plot|apt|apartment|door|villa|shop|floor|block|wing|sector|phase|cross|lane|road|rd|street|st|nagar|colony|extension|marg|enclave|bldg|building|[a-z]-?\d{1,4})\b|"
    r"\d{1,4}\s*[,/]",
    re.IGNORECASE,
)

VALID_PINCODE_RE = re.compile(r"^\d{6}$")


@dataclass
class LocalAddressExtraction:
    """Result of secure LOCAL structured address extraction (pre-masking)."""

    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    raw_pincode_candidate: str | None = None
    pincode_status: str = "missing"  # missing | valid_format | invalid_format
    touched_any_field: bool = False
    confident: bool = False
    notes: list[str] = field(default_factory=list)

    def to_safe_flags(self) -> dict[str, Any]:
        """Non-PII metadata safe to pass to the LLM prompt and logs."""
        return {
            "has_line1": bool(self.line1),
            "has_landmark": bool(self.landmark),
            "pincode_status": self.pincode_status,
            "touched_address_fields": self.touched_any_field,
        }

    def to_secret_dict(self) -> dict[str, Any]:
        return {
            "line1": self.line1,
            "landmark": self.landmark,
            "pincode": self.pincode,
            "raw_pincode_candidate": self.raw_pincode_candidate,
        }


def detect_language(text: str, fallback: str = "en") -> str:
    """Detect language among en, hinglish, hi (Devanagari), and ta (Tamil)."""
    if not text or not text.strip():
        return fallback if fallback in ("en", "hinglish", "hi", "ta") else "en"
    if _DEVANAGARI_RE.search(text):
        return "hi"
    if _TAMIL_RE.search(text):
        return "ta"
    if _HINGLISH_MARKERS_RE.search(text):
        return "hinglish"
    # Keep existing language on short neutral confirmations like "ok"
    if len(text.strip()) <= 6 and fallback in ("en", "hinglish", "hi", "ta"):
        return fallback
    return "en"


def is_confirmation(text: str) -> bool:
    return bool(text and _CONFIRM_RE.match(text.strip()))


def detect_local_intent(text: str) -> str | None:
    """Fast local intent hint for deterministic flows and LLM-offline fallback."""
    if not text:
        return None
    if _PREPAID_RE.search(text):
        return "prepaid"
    if _RTO_RE.search(text):
        return "rto"
    if _OFF_TOPIC_RE.search(text):
        return "off_topic"
    if _ADDRESS_INTENT_RE.search(text):
        return "address_update"
    if _REATTEMPT_INTENT_RE.search(text):
        return "reattempt"
    return None


def is_valid_pincode_format(pincode: str | None) -> bool:
    return bool(pincode and VALID_PINCODE_RE.match(pincode.strip()))


def extract_address_locally(
    text: str,
    *,
    expected_field: str | None = None,
    has_existing_address_context: bool = False,
) -> LocalAddressExtraction:
    """Extract line1, landmark, and pincode LOCALLY before PII masking.

    Never sends raw text to any external API. If a required component cannot be
    identified confidently, the orchestrator asks for that component separately.
    """
    raw = (text or "").strip()
    result = LocalAddressExtraction()
    if not raw:
        return result

    # Strip phone numbers before searching for pincodes so digits never collide.
    cleaned_for_digits = _PHONE_STRIP_RE.sub(" ", raw)

    # 1. Extract pincode candidate (labeled first, then standalone 5-7 digit token)
    pin_match = _PINCODE_LABEL_RE.search(cleaned_for_digits)
    if pin_match:
        result.raw_pincode_candidate = pin_match.group(1)
    elif expected_field == "pincode" or has_existing_address_context or _ADDRESS_INTENT_RE.search(raw):
        standalone = _STANDALONE_PIN_RE.findall(cleaned_for_digits)
        if standalone:
            # Prefer the last candidate (Indian addresses end with pincode)
            result.raw_pincode_candidate = standalone[-1]

    if result.raw_pincode_candidate:
        result.touched_any_field = True
        if is_valid_pincode_format(result.raw_pincode_candidate):
            result.pincode = result.raw_pincode_candidate
            result.pincode_status = "valid_format"
        else:
            result.pincode_status = "invalid_format"
            result.notes.append("invalid_pincode_format")

    # Component-only prompt fast path (safe, accurate follow-up!)
    if expected_field == "pincode":
        if not result.raw_pincode_candidate:
            any_digits = re.findall(r"\d+", cleaned_for_digits)
            if any_digits:
                result.raw_pincode_candidate = any_digits[-1]
                result.pincode_status = "invalid_format"
                result.touched_any_field = True
        result.confident = bool(result.pincode)
        return result

    if expected_field == "landmark":
        cleaned_lm = _clean_landmark(raw)
        if cleaned_lm:
            result.landmark = cleaned_lm
            result.touched_any_field = True
            result.confident = True
        return result

    if expected_field == "line1":
        cleaned_line1 = _TRAILING_PIN_CLAUSE_RE.sub("", raw).strip(" ,.;।-")
        if len(cleaned_line1) >= 4:
            result.line1 = cleaned_line1
            result.touched_any_field = True
            result.confident = True
        return result

    # 2. General full/partial message extraction
    looks_like_address = bool(
        _ADDRESS_INTENT_RE.search(raw)
        or _HOUSE_OR_STREET_HINT_RE.search(raw)
        or result.raw_pincode_candidate
        or has_existing_address_context
    )
    if not looks_like_address:
        return result

    body = _ADDRESS_LEADIN_RE.sub("", raw).strip() if _ADDRESS_INTENT_RE.search(raw) else raw
    # Strip trailing pincode phrase
    body_no_pin = _TRAILING_PIN_CLAUSE_RE.sub("", body).strip(" ,.;।-")

    # Extract landmark and split line1 from before the landmark clause
    landmark_span: tuple[int, int] | None = None
    for pat in _LANDMARK_PATTERNS:
        m = pat.search(body_no_pin)
        if m:
            candidate = _clean_landmark(m.group(1))
            if candidate:
                result.landmark = candidate
                landmark_span = m.span()
                result.touched_any_field = True
                break

    if landmark_span is not None:
        line1_candidate = body_no_pin[: landmark_span[0]].strip(" ,.;।-")
        if not line1_candidate:
            # Handle rare "near X, Flat 302..." ordering
            line1_candidate = body_no_pin[landmark_span[1] :].strip(" ,.;।-")
    else:
        line1_candidate = body_no_pin

    # Only persist line1 when it looks meaningfully like a street/house address
    if len(line1_candidate) >= 5 and _HOUSE_OR_STREET_HINT_RE.search(line1_candidate):
        # Strip any residual conversational lead-in ("It is ...", "Full address: ...") and trailing fillers
        line1_candidate = re.sub(
            r"^(?:(?:it\s+is|full\s+address|new\s+address|my\s+address\s+is|new\s+address\s+is|address\s+is|address)\s*[:\-]?\s*)+",
            "",
            line1_candidate,
            flags=re.IGNORECASE,
        ).strip(" ,.;।-")
        line1_candidate = re.sub(
            r"\s+(?:hai|he|please|plz)\s*$", "", line1_candidate, flags=re.IGNORECASE
        ).strip(" ,.;।-")
        result.line1 = line1_candidate
        result.touched_any_field = True

    result.confident = bool(result.line1 and result.landmark and result.pincode)
    return result


def _clean_landmark(raw: str) -> str | None:
    lm = raw.strip(" ,.;।-")
    lm = re.sub(
        r"^(?:landmark|near|opp(?:osite)?|behind|beside)\s*[:\-]?\s*",
        "",
        lm,
        flags=re.IGNORECASE,
    ).strip(" ,.;।-")
    lm = re.sub(
        r"\s*(?:ke\s+paas|ke\s+pas|के\s*पास|அருகில்|hai|he)\s*$",
        "",
        lm,
        flags=re.IGNORECASE,
    ).strip(" ,.;।-")
    lm = _TRAILING_PIN_CLAUSE_RE.sub("", lm).strip(" ,.;।-")
    if len(lm) < 2:
        return None
    return lm
