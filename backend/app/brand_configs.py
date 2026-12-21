from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import BrandConfig

SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "hinglish", "hi", "ta")
TMS_ACTIONS: tuple[str, ...] = ("reattempt", "address", "payment_mode", "rto", "opt_out")
BUSINESS_ACTIONS: tuple[str, ...] = ("reattempt", "address", "payment_mode", "rto")
ALWAYS_ALLOWED_ACTIONS: frozenset[str] = frozenset({"opt_out"})

# Accept common aliases from callers/UI while storing canonical TMS action names.
ACTION_ALIASES: dict[str, str] = {
    "reattempt": "reattempt",
    "re-attempt": "reattempt",
    "reschedule": "reattempt",
    "address": "address",
    "address_update": "address",
    "address-update": "address",
    "payment_mode": "payment_mode",
    "payment-mode": "payment_mode",
    "prepaid": "payment_mode",
    "rto": "rto",
    "opt_out": "opt_out",
    "opt-out": "opt_out",
    "optout": "opt_out",
}

ALL_LANGUAGES: list[str] = list(SUPPORTED_LANGUAGES)
ALL_ACTIONS: list[str] = list(TMS_ACTIONS)

DEFAULT_ESCALATION_NOTE = (
    "Escalate to the Gurugram NDR desk if the customer asks for an option that is "
    "disabled for this brand."
)

BRAND_SEED_CONFIGS: dict[str, dict[str, Any]] = {
    "Bewakoof": {
        "tone": "playful_casual",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": "Escalate repeated refusals or discount requests to the brand ops POD.",
    },
    "boAt": {
        "tone": "energetic_friendly",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": "Escalate damaged-product or refund demands to the brand ops POD.",
    },
    "Bombay Shaving Co": {
        "tone": "warm_professional",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": DEFAULT_ESCALATION_NOTE,
    },
    "Lenskart Lite": {
        "tone": "crisp_helpful",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": DEFAULT_ESCALATION_NOTE,
    },
    "Mamaearth": {
        "tone": "warm_empathetic",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": "Escalate allergic-concern or refund queries to the brand care desk.",
    },
    "Plum": {
        "tone": "friendly_concise",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": DEFAULT_ESCALATION_NOTE,
    },
    "Snitch": {
        "tone": "casual_friendly",
        "allowed_actions": ALL_ACTIONS,
        "languages": ["en", "hinglish"],
        "escalation_note": "Escalate sizing/exchange requests to the Snitch ops POD.",
    },
    "Sugar Cosmetics": {
        "tone": "warm_friendly",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": DEFAULT_ESCALATION_NOTE,
    },
    "The Souled Store": {
        "tone": "playful_casual",
        "allowed_actions": ALL_ACTIONS,
        "languages": ALL_LANGUAGES,
        "escalation_note": "Escalate fandom/merchandise exchange requests to the brand ops POD.",
    },
    "Wakefit": {
        "tone": "reassuring_practical",
        # Prepaid switch intentionally disabled to prove deterministic brand enforcement.
        "allowed_actions": ["reattempt", "address", "rto", "opt_out"],
        "languages": ALL_LANGUAGES,
        "escalation_note": (
            "Prepaid switch is disabled for Wakefit. Offer re-attempt/address update/RTO "
            "and escalate payment-link requests to the brand ops desk."
        ),
    },
}


def normalize_action_name(action: str | None) -> str:
    return ACTION_ALIASES.get(str(action or "").strip().lower(), str(action or "").strip().lower())


def normalize_action_list(actions: list[str] | None, *, strict: bool = False) -> list[str]:
    """Normalize/dedupe action names; raises ValueError for unknown names when strict."""
    out: list[str] = []
    for raw in actions or []:
        normalized = normalize_action_name(raw)
        if normalized not in TMS_ACTIONS:
            if strict:
                raise ValueError(f"Unsupported brand action: {raw}")
            continue
        if normalized not in out:
            out.append(normalized)
    if "opt_out" not in out:
        out.append("opt_out")  # STOP compliance is always available
    return out


def normalize_language_list(languages: list[str] | None, *, strict: bool = False) -> list[str]:
    out: list[str] = []
    for raw in languages or []:
        lang = str(raw or "").strip().lower()
        if lang not in SUPPORTED_LANGUAGES:
            if strict:
                raise ValueError(f"Unsupported brand language: {raw}")
            continue
        if lang not in out:
            out.append(lang)
    return out


@dataclass(frozen=True)
class BrandConfigSnapshot:
    brand: str
    tone: str
    allowed_actions: tuple[str, ...]
    languages: tuple[str, ...]
    escalation_note: str | None = None
    is_default: bool = False

    def allows_action(self, action: str | None) -> bool:
        normalized = normalize_action_name(action)
        if normalized in ALWAYS_ALLOWED_ACTIONS:
            return True
        return normalized in self.allowed_actions

    def to_prompt_context(self) -> dict[str, Any]:
        """Non-PII config block safe to include in masked LLM context."""
        return {
            "brand": self.brand,
            "tone": self.tone,
            "languages": list(self.languages),
            "allowed_actions": list(self.allowed_actions),
            "escalation_note": self.escalation_note,
        }


def default_brand_config(brand: str | None = None) -> BrandConfigSnapshot:
    return BrandConfigSnapshot(
        brand=(brand or "Unknown").strip() or "Unknown",
        tone="warm_professional",
        allowed_actions=tuple(TMS_ACTIONS),
        languages=tuple(SUPPORTED_LANGUAGES),
        escalation_note=DEFAULT_ESCALATION_NOTE,
        is_default=True,
    )


def snapshot_from_row(row: BrandConfig) -> BrandConfigSnapshot:
    return BrandConfigSnapshot(
        brand=row.brand,
        tone=row.tone or "warm_professional",
        allowed_actions=tuple(
            normalize_action_list(list(row.allowed_actions_json or []))
        ),
        languages=tuple(
            normalize_language_list(list(row.languages_json or []))
        )
        or tuple(SUPPORTED_LANGUAGES),
        escalation_note=row.escalation_note,
    )


async def get_brand_config(session: AsyncSession, brand: str | None) -> BrandConfigSnapshot:
    """Load brand config case-insensitively; unknown brands get safe default config."""
    key = (brand or "").strip().lower()
    if not key:
        return default_brand_config(brand)
    row = (
        await session.execute(
            select(BrandConfig).where(func.lower(BrandConfig.brand) == key)
        )
    ).scalars().first()
    if row is None:
        return default_brand_config(brand)
    return snapshot_from_row(row)


async def seed_brand_configs(session: AsyncSession) -> int:
    """Insert default configs for missing brands only (idempotent; preserves edits)."""
    existing = {
        b.strip().lower()
        for b in (await session.execute(select(BrandConfig.brand))).scalars().all()
        if b
    }
    inserted = 0
    for brand, cfg in BRAND_SEED_CONFIGS.items():
        if brand.strip().lower() in existing:
            continue
        session.add(
            BrandConfig(
                brand=brand,
                tone=cfg["tone"],
                allowed_actions_json=normalize_action_list(cfg["allowed_actions"]),
                languages_json=normalize_language_list(cfg["languages"]),
                escalation_note=cfg.get("escalation_note"),
            )
        )
        inserted += 1
    if inserted:
        await session.commit()
    return inserted
