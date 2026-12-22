from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol
from xml.sax.saxutils import escape

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.brand_configs import get_brand_config
from app.config import Settings, get_settings
from app.date_utils import IST, resolve_reattempt_date, valid_reattempt_dates
from app.ingestion import is_customer_opted_out
from app.models import (
    Conversation,
    CustomerOptOut,
    Message,
    PendingWrite,
    Shipment,
    TimelineEvent,
    VoiceCall,
    utcnow,
)
from app.security import CryptoBox, normalize_phone
from app.templates import normalize_lang, render_voice_script, voice_tts_language
from app.tms_client import TMSClient
from app.write_executor import execute_confirmed_action

logger = logging.getLogger(__name__)

VOICE_STATUSES = ("initiated", "ringing", "answered", "no_answer", "failed")


class VoiceFallbackError(Exception):
    """Deterministic refusal to trigger a voice fallback call."""

    def __init__(self, code: str, message: str, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class VoiceWebhookError(Exception):
    """Invalid or unknown voice webhook callback."""

    def __init__(self, code: str, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class VoiceProviderError(Exception):
    """Provider-side outbound call failure."""


@dataclass(frozen=True)
class VoiceCallResult:
    provider_call_id: str
    provider: str
    raw: dict[str, Any] = field(default_factory=dict)


class VoiceProvider(Protocol):
    name: str

    async def place_call(
        self,
        *,
        to_phone: str | None,
        script: str,
        language: str,
        action_intent_id: str,
        idempotency_key: str,
        voice_call_id: str,
        settings: Settings,
    ) -> VoiceCallResult: ...


class MockVoiceProvider:
    """Deterministic sandbox provider used when no paid telephony credentials are configured.

    It records the same lifecycle as a real provider (initiated -> ringing -> answered
    / no_answer / failed) through the shared `/webhooks/voice` callback contract.
    """

    name = "mock"

    async def place_call(
        self,
        *,
        to_phone: str | None,
        script: str,
        language: str,
        action_intent_id: str,
        idempotency_key: str,
        voice_call_id: str,
        settings: Settings,
    ) -> VoiceCallResult:
        # No network call and no raw phone retention. Deterministic per logical intent.
        provider_call_id = f"mock-call-{action_intent_id[:12]}"
        return VoiceCallResult(
            provider_call_id=provider_call_id,
            provider="mock",
            raw={"sandbox": True, "idempotency_key": idempotency_key},
        )


class TwilioVoiceProvider:
    """Minimal Twilio Voice REST adapter (outbound call + TwiML + status callbacks)."""

    name = "twilio"

    async def place_call(
        self,
        *,
        to_phone: str | None,
        script: str,
        language: str,
        action_intent_id: str,
        idempotency_key: str,
        voice_call_id: str,
        settings: Settings,
    ) -> VoiceCallResult:
        sid = settings.voice_twilio_account_sid.strip()
        token = settings.voice_twilio_auth_token.strip()
        from_number = settings.voice_twilio_from_number.strip()
        public_base = settings.voice_public_base_url.strip().rstrip("/")
        if not sid or not token or not from_number or not public_base:
            raise VoiceProviderError("twilio_configuration_incomplete")
        if not to_phone:
            raise VoiceProviderError("twilio_missing_to_phone")

        raw = to_phone.strip()
        if not raw.startswith("+"):
            digits = normalize_phone(raw)
            raw = f"+91{digits}" if len(digits) == 10 else f"+{digits}"

        payload = {
            "To": raw,
            "From": from_number,
            "Url": f"{public_base}/webhooks/voice/twiml/{voice_call_id}",
            "StatusCallback": f"{public_base}/webhooks/voice?vc={voice_call_id}",
            "StatusCallbackEvent": "initiated ringing answered completed",
        }
        url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.post(
                    url,
                    data=payload,
                    auth=(sid, token),
                    headers={"Idempotency-Key": idempotency_key},
                )
        except httpx.HTTPError as exc:
            raise VoiceProviderError(f"twilio_network_error:{type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise VoiceProviderError(f"twilio_http_{resp.status_code}")
        body: dict[str, Any] = {}
        try:
            parsed = resp.json()
            if isinstance(parsed, dict):
                body = parsed
        except ValueError:
            body = {}

        provider_call_id = str(body.get("sid") or body.get("call_sid") or "").strip()
        if not provider_call_id:
            raise VoiceProviderError("twilio_missing_call_sid")
        return VoiceCallResult(
            provider_call_id=provider_call_id,
            provider="twilio",
            raw={
                "status": body.get("status"),
                "idempotency_key": idempotency_key,
                "action_intent_id": action_intent_id,
            },
        )


@dataclass
class VoiceTriggerOutcome:
    call: VoiceCall
    created: bool
    idempotent: bool = False


def get_voice_provider(settings: Settings | None = None) -> VoiceProvider:
    cfg = settings or get_settings()
    name = (cfg.voice_provider or "mock").strip().lower()
    if name in ("twilio", "twilio_voice"):
        return TwilioVoiceProvider()
    return MockVoiceProvider()


def serialize_voice_call(call: VoiceCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "action_intent_id": call.action_intent_id,
        "idempotency_key": call.idempotency_key,
        "awb": call.awb,
        "conversation_id": call.conversation_id,
        "provider": call.provider,
        "provider_call_id": call.provider_call_id,
        "status": call.status,
        "outcome": call.outcome,
        "language": call.language,
        "script_text": call.script_text,
        "summary": call.summary,
        "duration_sec": call.duration_sec,
        "cost_inr": round(float(call.cost_inr or 0.0), 4),
        "outcome_write_intent_id": call.outcome_write_intent_id,
        "created_at": call.created_at.isoformat() if call.created_at else None,
        "updated_at": call.updated_at.isoformat() if call.updated_at else None,
    }


def _utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_within_calling_hours(
    now: datetime | None = None, settings: Settings | None = None
) -> bool:
    cfg = settings or get_settings()
    if cfg.voice_calling_hours_override:
        return True
    current = now or utcnow()
    ist_hour = _utc(current).astimezone(IST).hour
    return cfg.voice_allowed_start_hour_ist <= ist_hour < cfg.voice_allowed_end_hour_ist


def _add_timeline(
    session: AsyncSession,
    awb: str,
    event_type: str,
    actor: str,
    metadata: dict[str, Any],
) -> None:
    session.add(
        TimelineEvent(
            awb=awb,
            event_type=event_type,
            actor=actor,
            metadata_json=metadata,
        )
    )


async def _latest_conversation(session: AsyncSession, awb: str) -> Conversation | None:
    return (
        await session.execute(
            select(Conversation)
            .where(Conversation.awb == awb)
            .order_by(Conversation.updated_at.desc())
        )
    ).scalars().first()


async def _existing_call(session: AsyncSession, awb: str) -> VoiceCall | None:
    return (
        await session.execute(select(VoiceCall).where(VoiceCall.awb == awb))
    ).scalars().first()


async def _has_customer_reply_after(
    session: AsyncSession, conversation_id: str, since: datetime
) -> bool:
    rows = (
        await session.execute(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.sender == "customer",
            )
        )
    ).scalars().all()
    since_utc = _utc(since)
    for msg in rows:
        if msg.created_at and _utc(msg.created_at) > since_utc:
            return True
    return False


async def trigger_voice_fallback(
    session: AsyncSession,
    *,
    awb: str | None = None,
    conversation_id: str | None = None,
    provider: VoiceProvider | None = None,
    crypto: CryptoBox | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    actor: str = "ops_agent",
    source: str = "ops_manual",
) -> VoiceTriggerOutcome:
    """Trigger at most one idempotent outbound voice call for a non-responder NDR.

    Enforces: feature flag, exactly one unanswered chat reminder, permanent opt-out
    check, atomic human-takeover re-check, and IST calling hours (with config override).
    The ``action_intent_id`` is minted once and persisted before the provider is called;
    repeat triggers return the existing row and never place a second call.
    """
    cfg = settings or get_settings()
    if not cfg.enable_voice_fallback:
        raise VoiceFallbackError(
            "voice_fallback_disabled",
            "Voice fallback is disabled. Set ENABLE_VOICE_FALLBACK=true to enable it.",
            status_code=409,
        )

    if conversation_id:
        conv = await session.get(Conversation, conversation_id)
        if conv is None:
            raise VoiceFallbackError(
                "conversation_not_found", "Conversation not found.", status_code=404
            )
        shipment = await session.get(Shipment, conv.awb)
    elif awb:
        shipment = await session.get(Shipment, awb)
        conv = await _latest_conversation(session, awb) if shipment else None
    else:
        raise VoiceFallbackError(
            "missing_identifier", "Provide awb or conversation_id.", status_code=400
        )

    if shipment is None:
        raise VoiceFallbackError("shipment_not_found", "Shipment not found.", status_code=404)
    if conv is None:
        raise VoiceFallbackError(
            "conversation_not_found",
            "No conversation exists for this shipment yet.",
            status_code=404,
        )

    # Idempotency guard: never call twice for the same NDR. Return the original row.
    existing = await _existing_call(session, shipment.awb)
    if existing is not None:
        return VoiceTriggerOutcome(call=existing, created=False, idempotent=True)

    phone_hmac = conv.phone_hmac or shipment.phone_hmac

    # Trigger rule 1: exactly one unanswered chat reminder.
    if conv.reminder_sent_at is None:
        raise VoiceFallbackError(
            "no_reminder_sent",
            "Voice fallback is allowed only after the single chat reminder was sent.",
            status_code=409,
        )
    if conv.state in ("resolved", "opted_out", "closed_politely", "executing") or (
        conv.outcome
        in (
            "reattempt",
            "address_update",
            "prepaid",
            "rto",
            "opt_out",
            "close_politely",
            "no_promise",
            "escalated",
        )
    ):
        raise VoiceFallbackError(
            "conversation_not_unanswered",
            "Conversation is not an unanswered reminder candidate.",
            status_code=409,
        )
    if await _has_customer_reply_after(session, conv.id, conv.reminder_sent_at):
        raise VoiceFallbackError(
            "reminder_answered",
            "Customer already replied after the reminder; voice fallback is not allowed.",
            status_code=409,
        )

    # Trigger rule 2: permanent customer-level STOP check.
    if (
        shipment.opted_out
        or conv.state == "opted_out"
        or await is_customer_opted_out(session, phone_hmac)
    ):
        raise VoiceFallbackError(
            "customer_opted_out",
            "Customer is permanently opted out (STOP); outbound calls are blocked.",
            status_code=409,
        )

    # Trigger rule 3: atomic fresh human_takeover re-check right before outbound call.
    fresh_takeover = (
        await session.execute(
            select(Conversation.human_takeover).where(Conversation.id == conv.id)
        )
    ).scalar_one_or_none()
    if fresh_takeover:
        raise VoiceFallbackError(
            "human_takeover_active",
            "Human takeover is active; automated voice fallback is suppressed.",
            status_code=409,
        )

    # Trigger rule 4: allowed IST calling hours (configurable demo override).
    if not is_within_calling_hours(now, cfg):
        raise VoiceFallbackError(
            "outside_calling_hours",
            f"Voice calls are allowed only between {cfg.voice_allowed_start_hour_ist}:00 "
            f"and {cfg.voice_allowed_end_hour_ist}:00 IST.",
            status_code=409,
        )

    provider_obj = provider or get_voice_provider(cfg)
    language = normalize_lang(conv.language or shipment.preferred_language)
    script = render_voice_script(language, brand=shipment.brand, awb=shipment.awb)

    to_phone: str | None = None
    if crypto and shipment.customer_phone_enc:
        try:
            to_phone = crypto.decrypt(shipment.customer_phone_enc)
        except ValueError:
            to_phone = None
    if provider_obj.name == "twilio" and not to_phone:
        raise VoiceFallbackError(
            "missing_customer_phone",
            "No decryptable customer phone is available for a Twilio call.",
            status_code=422,
        )

    action_intent_id = str(uuid.uuid4())
    call_id = str(uuid.uuid4())
    call = VoiceCall(
        id=call_id,
        action_intent_id=action_intent_id,
        idempotency_key=f"voice-{action_intent_id}",
        awb=shipment.awb,
        conversation_id=conv.id,
        provider=provider_obj.name,
        status="pending",
        language=language,
        script_text=script,
        outcome=None,
        summary=None,
        duration_sec=0,
        cost_inr=0.0,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    session.add(call)
    try:
        # Persist the idempotency key BEFORE calling the provider.
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await _existing_call(session, shipment.awb)
        if existing is not None:
            return VoiceTriggerOutcome(call=existing, created=False, idempotent=True)
        raise

    try:
        result = await provider_obj.place_call(
            to_phone=to_phone,
            script=script,
            language=language,
            action_intent_id=action_intent_id,
            idempotency_key=call.idempotency_key,
            voice_call_id=call.id,
            settings=cfg,
        )
    except Exception as exc:  # noqa: BLE001
        call.status = "failed"
        call.outcome = "provider_error"
        call.summary = f"Provider error: {type(exc).__name__}"
        call.updated_at = utcnow()
        _add_timeline(
            session,
            shipment.awb,
            "voice_call_failed",
            source,
            {
                "voice_call_id": call.id,
                "action_intent_id": call.action_intent_id,
                "idempotency_key": call.idempotency_key,
                "provider": call.provider,
                "status": call.status,
                "outcome": call.outcome,
                "summary": call.summary,
                "cost_inr": 0.0,
                "language": call.language,
            },
        )
        await session.commit()
        logger.warning(
            "Voice provider failed for awb=%s provider=%s error=%s",
            shipment.awb,
            call.provider,
            type(exc).__name__,
        )
        return VoiceTriggerOutcome(call=call, created=True)

    call.provider = result.provider or provider_obj.name
    call.provider_call_id = result.provider_call_id
    call.status = "initiated"
    call.updated_at = utcnow()
    _add_timeline(
        session,
        shipment.awb,
        "voice_call_triggered",
        source,
        {
            "voice_call_id": call.id,
            "conversation_id": conv.id,
            "action_intent_id": call.action_intent_id,
            "idempotency_key": call.idempotency_key,
            "provider": call.provider,
            "provider_call_id": call.provider_call_id,
            "status": call.status,
            "language": call.language,
            "cost_inr": 0.0,
        },
    )
    await session.commit()
    return VoiceTriggerOutcome(call=call, created=True)


async def trigger_due_voice_fallbacks(
    session: AsyncSession,
    *,
    provider: VoiceProvider | None = None,
    crypto: CryptoBox | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
    limit: int = 50,
) -> list[VoiceCall]:
    """Background batch: call escalated no_reply conversations that have not been called."""
    cfg = settings or get_settings()
    if not cfg.enable_voice_fallback:
        return []

    existing_awbs = select(VoiceCall.awb).where(VoiceCall.awb == Conversation.awb).exists()
    rows = (
        await session.execute(
            select(Conversation)
            .where(
                Conversation.state == "escalated",
                Conversation.outcome == "no_reply",
                Conversation.reminder_sent_at.is_not(None),
                Conversation.human_takeover.is_(False),
                ~existing_awbs,
            )
            .order_by(Conversation.updated_at)
            .limit(limit)
        )
    ).scalars().all()

    triggered: list[VoiceCall] = []
    provider_obj = provider or get_voice_provider(cfg)
    for conv in rows:
        try:
            outcome = await trigger_voice_fallback(
                session,
                conversation_id=conv.id,
                provider=provider_obj,
                crypto=crypto,
                settings=cfg,
                now=now,
                actor="voice_scheduler",
                source="scheduler",
            )
            if outcome.created:
                triggered.append(outcome.call)
        except VoiceFallbackError as exc:
            logger.info(
                "Voice fallback skipped for conv=%s code=%s", conv.id, exc.code
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Voice fallback batch error for conv=%s: %s", conv.id, type(exc).__name__
            )
    return triggered


def normalize_voice_status(
    raw_status: Any, *, duration_sec: int = 0, outcome: str | None = None
) -> str | None:
    status = str(raw_status or "").strip().lower().replace("_", "-")
    if not status:
        if outcome in ("reattempt_confirmed", "rto_requested", "stop_calling"):
            return "answered"
        return None
    mapping = {
        "initiated": "initiated",
        "queued": "initiated",
        "pending": "initiated",
        "call-initiated": "initiated",
        "ringing": "ringing",
        "answered": "answered",
        "in-progress": "answered",
        "inprogress": "answered",
        "human-answered": "answered",
        "completed": "answered" if duration_sec > 0 else "no_answer",
        "no-answer": "no_answer",
        "noanswer": "no_answer",
        "busy": "no_answer",
        "canceled": "no_answer",
        "cancelled": "no_answer",
        "failed": "failed",
    }
    return mapping.get(status)


_OUTCOME_ALIASES: dict[str, str] = {
    "stop_calling": "stop_calling",
    "stop-calling": "stop_calling",
    "stop": "stop_calling",
    "opt_out": "stop_calling",
    "opt-out": "stop_calling",
    "dnc": "stop_calling",
    "do_not_call": "stop_calling",
    "do-not-call": "stop_calling",
    "reattempt_confirmed": "reattempt_confirmed",
    "reattempt-confirmed": "reattempt_confirmed",
    "reattempt": "reattempt_confirmed",
    "slot_confirmed": "reattempt_confirmed",
    "confirmed_slot": "reattempt_confirmed",
    "confirm_reattempt": "reattempt_confirmed",
    "rto_requested": "rto_requested",
    "rto-requested": "rto_requested",
    "rto": "rto_requested",
    "return": "rto_requested",
    "return_requested": "rto_requested",
    "return_confirmed": "rto_requested",
    "no_answer": "no_answer",
    "no-answer": "no_answer",
    "voicemail": "voicemail",
    "answered": "answered",
    "callback_requested": "callback_requested",
    "wrong_number": "wrong_number",
}


def _normalize_outcome(raw: Any) -> str | None:
    if raw is None:
        return None
    key = str(raw).strip().lower().replace(" ", "_")
    if not key:
        return None
    return _OUTCOME_ALIASES.get(key, key)


def _infer_outcome_from_input(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    digits = str(payload.get("Digits") or payload.get("digits") or "").strip()
    speech = str(
        payload.get("SpeechResult")
        or payload.get("speech")
        or payload.get("utterance")
        or ""
    ).strip()
    if digits == "1":
        return "reattempt_confirmed", speech or None
    if digits == "2":
        return "rto_requested", speech or None
    if digits == "9":
        return "stop_calling", speech or None
    if speech:
        low = speech.lower()
        if any(
            token in low
            for token in (
                "stop calling",
                "stop call",
                "opt out",
                "do not call",
                "मत कॉल",
                "कॉल बंद",
                "आना बंद",
                "அழைக்க வேண்டாம்",
                "அழைப்பு வேண்டாம்",
                "கூப்பிட வேண்டாம்",
            )
        ):
            return "stop_calling", speech
        if any(
            token in low
            for token in (
                "return",
                "rto",
                "send back",
                "वापस",
                "रिटर्न",
                "திருப்பி",
            )
        ):
            return "rto_requested", speech
        if any(
            token in low
            for token in (
                "confirm",
                "reattempt",
                "re-attempt",
                "reschedule",
                "दोबारा",
                "மறு டெலிவரி",
            )
        ):
            return "reattempt_confirmed", speech
    return None, speech or None


async def _find_voice_call(
    session: AsyncSession, payload: dict[str, Any], query_params: dict[str, str] | None = None
) -> VoiceCall | None:
    qp = query_params or {}
    explicit_id = payload.get("voice_call_id") or qp.get("vc") or qp.get("voice_call_id")
    if explicit_id:
        call = await session.get(VoiceCall, str(explicit_id))
        if call is not None:
            return call
    provider_id = (
        payload.get("provider_call_id")
        or payload.get("CallSid")
        or payload.get("call_sid")
        or payload.get("call_id")
    )
    if provider_id:
        call = (
            await session.execute(
                select(VoiceCall).where(VoiceCall.provider_call_id == str(provider_id))
            )
        ).scalars().first()
        if call is not None:
            return call
    awb = payload.get("awb")
    if awb:
        return await _existing_call(session, str(awb))
    return None


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return default


def _safe_cost_inr(payload: dict[str, Any], settings: Settings) -> float | None:
    if payload.get("cost_inr") is not None:
        try:
            return max(0.0, float(payload["cost_inr"]))
        except (TypeError, ValueError):
            return None
    if payload.get("cost") is not None and payload.get("CallSid"):
        try:
            return max(0.0, float(payload["cost"]))
        except (TypeError, ValueError):
            return None
    # Twilio status callback `Price` is a negative USD string (e.g. "-0.0075").
    price = payload.get("Price", payload.get("price"))
    if price is not None:
        try:
            amount = abs(float(price))
        except (TypeError, ValueError):
            return None
        currency = str(
            payload.get("PriceUnit") or payload.get("price_currency") or "USD"
        ).upper()
        if currency == "INR":
            return amount
        return amount * float(settings.usd_to_inr)
    return None


async def _resolve_voice_action(
    session: AsyncSession,
    call: VoiceCall,
    outcome: str,
    payload: dict[str, Any],
    *,
    now: datetime | None,
) -> tuple[str | None, dict[str, Any], str | None]:
    if outcome == "reattempt_confirmed":
        raw_slot = payload.get("slot") or "morning"
        slot = str(raw_slot).strip().lower()
        if slot not in ("morning", "afternoon", "evening"):
            return None, {}, f"invalid_slot:{slot}"
        explicit = payload.get("date") or payload.get("explicit_date")
        day_offset = payload.get("day_offset")
        if explicit is not None or day_offset is not None:
            offset_val: int | None = None
            if day_offset is not None:
                try:
                    offset_val = int(day_offset)
                except (TypeError, ValueError):
                    offset_val = None
            res = resolve_reattempt_date(
                day_offset=offset_val,
                explicit_date=str(explicit) if explicit is not None else None,
                now=now,
            )
            if not res.ok:
                return None, {}, f"invalid_date:{res.reason}"
            iso_date = res.iso_date
        else:
            valid_dates = valid_reattempt_dates(now)
            if not valid_dates:
                return None, {}, "no_valid_dates"
            # "next available morning slot": prefer tomorrow/first future valid date.
            chosen = valid_dates[1] if len(valid_dates) > 1 else valid_dates[0]
            iso_date = chosen.isoformat()
        return (
            "reattempt",
            {
                "date": iso_date,
                "slot": slot,
                "note": "customer confirmed via voice fallback",
            },
            None,
        )

    if outcome == "rto_requested":
        return "rto", {"reason": "customer confirmed via voice fallback"}, None

    if outcome == "stop_calling":
        return "opt_out", {}, None

    return None, {}, None


async def handle_voice_webhook(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    query_params: dict[str, str] | None = None,
    tms_client: TMSClient | None = None,
    crypto: CryptoBox | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Process provider status/voice-result callbacks idempotently."""
    cfg = settings or get_settings()
    call = await _find_voice_call(session, payload, query_params)
    if call is None:
        raise VoiceWebhookError(
            "voice_call_not_found",
            "No voice call matches the callback provider_call_id / voice_call_id.",
            status_code=404,
        )

    raw_duration = payload.get(
        "duration_sec", payload.get("CallDuration", payload.get("duration"))
    )
    duration_sec = (
        _safe_int(raw_duration) if raw_duration is not None else call.duration_sec
    )
    cost_inr = _safe_cost_inr(payload, cfg)

    raw_outcome = payload.get("outcome") or payload.get("intent")
    inferred_outcome, speech_summary = _infer_outcome_from_input(payload)
    outcome = _normalize_outcome(raw_outcome) or inferred_outcome
    summary_raw = (
        payload.get("summary")
        or payload.get("call_summary")
        or payload.get("SpeechResult")
        or payload.get("transcript")
        or speech_summary
    )
    summary = str(summary_raw).strip()[:2000] if summary_raw is not None else None

    raw_status = payload.get("status") or payload.get("CallStatus") or payload.get("call_status")
    normalized_status = normalize_voice_status(
        raw_status, duration_sec=duration_sec, outcome=outcome
    )
    if normalized_status is None:
        if raw_status is not None:
            raise VoiceWebhookError(
                "invalid_status",
                f"Unsupported voice call status: {raw_status}",
                status_code=422,
            )
        normalized_status = call.status

    call.status = normalized_status
    if outcome is not None:
        call.outcome = outcome
    if summary:
        call.summary = summary
    call.duration_sec = duration_sec
    if cost_inr is not None:
        call.cost_inr = round(cost_inr, 4)
    call.updated_at = utcnow()

    _add_timeline(
        session,
        call.awb,
        "voice_call_status_updated",
        "voice_webhook",
        {
            "voice_call_id": call.id,
            "conversation_id": call.conversation_id,
            "action_intent_id": call.action_intent_id,
            "idempotency_key": call.idempotency_key,
            "provider": call.provider,
            "provider_call_id": call.provider_call_id or payload.get("CallSid"),
            "status": call.status,
            "outcome": call.outcome,
            "summary": call.summary,
            "duration_sec": call.duration_sec,
            "cost_inr": call.cost_inr,
        },
    )
    await session.commit()

    conv = (
        await session.get(Conversation, call.conversation_id)
        if call.conversation_id
        else await _latest_conversation(session, call.awb)
    )
    shipment = await session.get(Shipment, call.awb)
    write_info: dict[str, Any] | None = None

    if conv is not None and shipment is not None and outcome in (
        "reattempt_confirmed",
        "rto_requested",
        "stop_calling",
    ):
        # Idempotent guard: never mint a second pending write for repeated callbacks.
        existing_pw = (
            await session.get(PendingWrite, call.outcome_write_intent_id)
            if call.outcome_write_intent_id
            else None
        )
        if existing_pw is not None:
            write_info = {
                "action_intent_id": existing_pw.action_intent_id,
                "idempotency_key": existing_pw.idempotency_key,
                "action": existing_pw.action,
                "outcome": existing_pw.status,
                "idempotent_replay": True,
            }
        else:
            action, action_payload, validation_error = await _resolve_voice_action(
                session, call, outcome, payload, now=now
            )
            if validation_error:
                _add_timeline(
                    session,
                    call.awb,
                    "voice_outcome_validation_failed",
                    "voice_webhook",
                    {
                        "voice_call_id": call.id,
                        "outcome": outcome,
                        "reason": validation_error,
                    },
                )
                await session.commit()
            elif action is not None:
                brand_cfg = await get_brand_config(session, shipment.brand)
                if not brand_cfg.allows_action(action):
                    _add_timeline(
                        session,
                        call.awb,
                        "voice_confirmed_action_skipped",
                        "voice_webhook",
                        {
                            "voice_call_id": call.id,
                            "outcome": outcome,
                            "action": action,
                            "reason": "brand_action_disallowed",
                            "brand": shipment.brand,
                        },
                    )
                    await session.commit()
                else:
                    api_key = ""
                    if conv.tms_api_key_enc and crypto is not None:
                        try:
                            api_key = crypto.decrypt(conv.tms_api_key_enc) or ""
                        except ValueError:
                            api_key = ""
                    if not api_key:
                        api_key = cfg.tms_api_key
                    if not api_key:
                        _add_timeline(
                            session,
                            call.awb,
                            "voice_confirmed_action_skipped",
                            "voice_webhook",
                            {
                                "voice_call_id": call.id,
                                "outcome": outcome,
                                "action": action,
                                "reason": "no_tms_api_key",
                            },
                        )
                        await session.commit()
                    else:
                        phone_hmac = conv.phone_hmac or shipment.phone_hmac
                        opt_row: CustomerOptOut | None = None
                        if action == "opt_out":
                            # "stop calling" / opt-out always writes customer_opt_outs.
                            if phone_hmac:
                                opt_row = await session.get(CustomerOptOut, phone_hmac)
                                if opt_row is None:
                                    opt_row = CustomerOptOut(
                                        phone_hmac=phone_hmac,
                                        source_awb=shipment.awb,
                                        reason="voice_stop_calling",
                                        tms_opt_out_synced=False,
                                    )
                                    session.add(opt_row)
                                await session.execute(
                                    update(Conversation)
                                    .where(
                                        Conversation.phone_hmac == phone_hmac,
                                        Conversation.id != conv.id,
                                        Conversation.state.notin_(
                                            ("resolved", "opted_out", "closed_politely")
                                        ),
                                    )
                                    .values(
                                        state="opted_out",
                                        outcome="opt_out",
                                        updated_at=utcnow(),
                                    )
                                )
                            shipment.opted_out = True
                            shipment.status = "opted_out"
                            conv.state = "opted_out"
                            conv.outcome = "opt_out"
                            conv.resolved_at = utcnow()
                            conv.updated_at = utcnow()
                            await session.commit()

                        owned_tms = False
                        client = tms_client
                        if client is None:
                            client = TMSClient(settings=cfg)
                            owned_tms = True
                        try:
                            result = await execute_confirmed_action(
                                session,
                                client,
                                awb=shipment.awb,
                                ndr_id=shipment.ndr_id,
                                action=action,
                                payload=action_payload,
                                api_key=api_key,
                                conversation_id=conv.id,
                                actor="voice_webhook",
                            )
                        finally:
                            if owned_tms:
                                await client.aclose()

                        if result is not None:
                            call.outcome_write_intent_id = result.action_intent_id
                            call.updated_at = utcnow()
                            if result.confirmed:
                                if action == "opt_out":
                                    conv.state = "opted_out"
                                    conv.outcome = "opt_out"
                                    if opt_row is not None:
                                        opt_row.tms_opt_out_synced = True
                                else:
                                    conv.state = "resolved"
                                    conv.outcome = action
                                    conv.resolved_at = utcnow()
                                conv.updated_at = utcnow()
                            elif action != "opt_out":
                                conv.state = "escalated"
                                conv.outcome = "escalated"
                                conv.updated_at = utcnow()
                            if action == "opt_out":
                                _add_timeline(
                                    session,
                                    shipment.awb,
                                    "voice_stop_calling_opt_out",
                                    "voice_webhook",
                                    {
                                        "voice_call_id": call.id,
                                        "conversation_id": conv.id,
                                        "phone_hmac_present": bool(phone_hmac),
                                        "tms_synced": bool(result.confirmed),
                                        "action_intent_id": result.action_intent_id,
                                        "idempotency_key": result.idempotency_key,
                                    },
                                )
                            _add_timeline(
                                session,
                                shipment.awb,
                                "voice_confirmed_action_executed",
                                "voice_webhook",
                                {
                                    "voice_call_id": call.id,
                                    "conversation_id": conv.id,
                                    "outcome": outcome,
                                    "action": action,
                                    "action_intent_id": result.action_intent_id,
                                    "idempotency_key": result.idempotency_key,
                                    "write_outcome": result.outcome,
                                    "confirmed": result.confirmed,
                                    "reconciled": result.reconciled,
                                },
                            )
                            await session.commit()
                            write_info = {
                                "action_intent_id": result.action_intent_id,
                                "idempotency_key": result.idempotency_key,
                                "action": result.action,
                                "outcome": result.outcome,
                                "confirmed": result.confirmed,
                                "reconciled": result.reconciled,
                            }

    await session.refresh(call)
    return {
        "status": "updated",
        "voice_call": serialize_voice_call(call),
        "write": write_info,
    }


async def build_voice_twiml(
    session: AsyncSession, voice_call_id: str, settings: Settings | None = None
) -> str:
    """TwiML returned to Twilio when the outbound call is answered."""
    call = await session.get(VoiceCall, voice_call_id)
    if call is None:
        return (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<Response><Say>Sorry, this delivery call is no longer available.</Say></Response>"
        )
    cfg = settings or get_settings()
    tts_lang = voice_tts_language(call.language)
    script = call.script_text or render_voice_script(
        call.language, brand="Delivery", awb=call.awb
    )
    public_base = (cfg.voice_public_base_url or "").strip().rstrip("/")
    action = f"{public_base}/webhooks/voice?vc={escape(call.id)}" if public_base else f"/webhooks/voice?vc={escape(call.id)}"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Gather input="dtmf speech" numDigits="1" timeout="6" '
        f'action="{action}" method="POST">'
        f'<Say language="{tts_lang}">{escape(script)}</Say>'
        f"</Gather>"
        f'<Say language="{tts_lang}">Thank you. Goodbye.</Say>'
        f"</Response>"
    )
