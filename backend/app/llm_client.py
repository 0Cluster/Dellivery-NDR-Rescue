from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.config import Settings, get_settings
from app.safety import sanitize_llm_context

logger = logging.getLogger(__name__)

# Gemini 3.5 Flash-Lite reference rates (USD per 1M tokens) — paid-tier list price.
# The live demo runs on a Google AI Studio free-tier key, where token billing is ₹0;
# usage_logs still records this conservative paid-tier reference for cost ceilings.
GEMINI_INPUT_USD_PER_1M = 0.30
GEMINI_OUTPUT_USD_PER_1M = 2.50

_ALLOWED_INTENTS = (
    "reattempt",
    "address_update",
    "prepaid",
    "rto",
    "confirm",
    "reject_change",
    "opt_out",
    "abuse",
    "discount_refund_ask",
    "off_topic",
    "clarify",
)

_SYSTEM_PROMPT = (
    "You are an NDR delivery rescue classifier for an Indian logistics company (Dellivery). "
    "The customer message is already PII-masked ([PHONE], [ADDRESS], [LANDMARK], [PINCODE], [CUSTOMER_NAME]). "
    "Do NOT ask for or invent personal data. Never promise discounts, refunds, coupons, or free delivery. "
    "Classify the customer's intent strictly into one of: "
    + ", ".join(_ALLOWED_INTENTS)
    + ". Extract day_offset (0=today, 1=tomorrow, 2=day after tomorrow, 3=+3 days, null if absent), "
    "slot ('morning'|'afternoon'|'evening'|null), and language ('en'|'hinglish'|'hi'|'ta'). "
    "Return JSON only matching the schema."
)

_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "intent": {"type": "STRING", "enum": list(_ALLOWED_INTENTS)},
        "language": {"type": "STRING", "enum": ["en", "hinglish", "hi", "ta"]},
        "day_offset": {"type": "INTEGER", "nullable": True},
        "slot": {"type": "STRING", "enum": ["morning", "afternoon", "evening"], "nullable": True},
        "reply_text": {"type": "STRING", "nullable": True},
    },
    "required": ["intent", "language"],
}


@dataclass
class LLMDecision:
    intent: str
    language: str
    day_offset: int | None = None
    slot: str | None = None
    reply_text: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    provider: str = "gemini"
    model: str = "gemini-3.5-flash-lite"


class LLMClientProtocol(Protocol):
    async def classify(self, masked_context: dict[str, Any]) -> LLMDecision | None: ...


def compute_gemini_cost_inr(
    input_tokens: int, output_tokens: int, *, usd_to_inr: float = 86.0
) -> float:
    usd = (
        (input_tokens / 1_000_000.0) * GEMINI_INPUT_USD_PER_1M
        + (output_tokens / 1_000_000.0) * GEMINI_OUTPUT_USD_PER_1M
    )
    return round(usd * usd_to_inr, 6)


def _build_system_prompt(masked_context: dict[str, Any]) -> str:
    """Append non-PII brand tone/language/action guidance to the base system prompt."""
    parts = [_SYSTEM_PROMPT]
    brand_cfg = masked_context.get("brand_config")
    if isinstance(brand_cfg, dict):
        tone = str(brand_cfg.get("tone") or "").strip()
        if tone:
            parts.append(f"Brand tone: {tone}.")
        languages = [
            str(lang).strip()
            for lang in (brand_cfg.get("languages") or [])
            if str(lang).strip()
        ]
        if languages:
            parts.append(
                "Preferred brand languages: "
                + ", ".join(languages)
                + ". Still mirror the customer's actual message language."
            )
        allowed = [
            str(action).strip()
            for action in (brand_cfg.get("allowed_actions") or [])
            if str(action).strip()
        ]
        if allowed:
            parts.append(
                "Brand-allowed actions: "
                + ", ".join(allowed)
                + ". Deterministic validators enforce these; classify the customer's intent faithfully."
            )
    return " ".join(parts)


class GeminiClient:
    """Thin async REST client for Gemini 3.5 Flash-Lite structured JSON on MASKED context only."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        usd_to_inr: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        settings: Settings | None = None,
    ) -> None:
        cfg = settings or get_settings()
        self.api_key = cfg.gemini_api_key if api_key is None else api_key
        self.model = model or cfg.gemini_model
        self.timeout_seconds = timeout_seconds or cfg.llm_timeout_seconds
        self.usd_to_inr = usd_to_inr or cfg.usd_to_inr
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_key.strip())

    async def classify(self, masked_context: dict[str, Any]) -> LLMDecision | None:
        if not self.configured:
            return None

        safe_context = sanitize_llm_context(masked_context)
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        body = {
            "systemInstruction": {"parts": [{"text": _build_system_prompt(safe_context)}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [{"text": json.dumps(safe_context, ensure_ascii=False)}],
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 256,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }

        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds),
                transport=self._transport,
            ) as client:
                response = await client.post(
                    url,
                    headers={"x-goog-api-key": self.api_key},
                    json=body,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            logger.warning("Gemini request failed: %s", type(exc).__name__)
            return None

        if response.status_code != 200:
            logger.warning("Gemini returned HTTP %d", response.status_code)
            return None

        try:
            data = response.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text)
            usage = data.get("usageMetadata") or {}
            in_tok = int(usage.get("promptTokenCount") or 0)
            out_tok = int(usage.get("candidatesTokenCount") or 0)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            logger.warning("Gemini JSON parse error: %s", type(exc).__name__)
            return None

        intent = str(parsed.get("intent") or "clarify")
        if intent not in _ALLOWED_INTENTS:
            intent = "clarify"
        lang = str(parsed.get("language") or "en")
        if lang not in ("en", "hinglish", "hi", "ta"):
            lang = "en"
        slot = parsed.get("slot")
        if slot not in ("morning", "afternoon", "evening"):
            slot = None
        day_offset = parsed.get("day_offset")
        if day_offset is not None:
            try:
                day_offset = int(day_offset)
            except (TypeError, ValueError):
                day_offset = None

        return LLMDecision(
            intent=intent,
            language=lang,
            day_offset=day_offset,
            slot=slot,
            reply_text=parsed.get("reply_text"),
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_inr=compute_gemini_cost_inr(in_tok, out_tok, usd_to_inr=self.usd_to_inr),
            provider="gemini",
            model=self.model,
        )
