from __future__ import annotations

import base64
import json
import logging
import statistics
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.brand_configs import (
    SUPPORTED_LANGUAGES,
    TMS_ACTIONS,
    get_brand_config,
    normalize_action_list,
    normalize_language_list,
    seed_brand_configs,
)
from app.config import get_settings
from app.date_utils import VALID_SLOTS, resolve_reattempt_date
from app.db import get_db_session
from app.extractors import is_valid_pincode_format
from app.ingestion import is_customer_opted_out
from app.models import (
    BrandConfig,
    Conversation,
    Message,
    PendingWrite,
    Shipment,
    TimelineEvent,
    UsageLog,
    VoiceCall,
    utcnow,
)
from app.pincode_service import lookup_pincode_serviceability
from app.safety import mask_pii, violates_anti_promise
from app.security import CryptoBox
from app.tms_client import TMSClient, get_shared_tms_client
from app.voice_service import (
    VoiceFallbackError,
    VoiceProvider,
    get_voice_provider,
    serialize_voice_call,
    trigger_voice_fallback,
)
from app.write_executor import execute_confirmed_action, retry_pending_write

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ops", tags=["ops"])

_RESCUED_OUTCOMES = ("reattempt", "address_update", "prepaid")
_RESCUED_WRITE_ACTIONS = ("reattempt", "address", "payment_mode")
_ACTION_REQUIRED_OUTCOMES = ("reattempt", "address_update", "prepaid", "rto", "opt_out")
_OUTCOME_TO_WRITE_ACTION = {
    "reattempt": "reattempt",
    "address_update": "address",
    "prepaid": "payment_mode",
    "rto": "rto",
    "opt_out": "opt_out",
}


class TakeoverRequest(BaseModel):
    enabled: bool
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class OpsMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class ResolveRequest(BaseModel):
    outcome: str = Field(default="ops_resolved", min_length=1, max_length=64)
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class OpsActionRequest(BaseModel):
    action: str = Field(..., min_length=1, max_length=32)  # reattempt | address | payment_mode | rto
    confirmed: bool = Field(default=False)
    date: str | None = None
    slot: str | None = None
    note: str | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    reason: str | None = None
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class BrandConfigUpdateRequest(BaseModel):
    tone: str = Field(..., min_length=1, max_length=64)
    allowed_actions: list[str] = Field(default_factory=list)
    languages: list[str] = Field(..., min_length=1)
    escalation_note: str | None = Field(default=None, max_length=1000)


def get_ops_tms_client() -> TMSClient:
    return get_shared_tms_client()


def get_ops_crypto() -> CryptoBox:
    settings = get_settings()
    return CryptoBox(
        settings.data_encryption_key or None,
        fallback_secret=settings.phone_hmac_pepper if settings.app_env == "development" else None,
    )


def get_ops_voice_provider() -> VoiceProvider:
    return get_voice_provider()


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _phone_hint(phone_hmac: str | None) -> str | None:
    if not phone_hmac:
        return None
    return f"id:{phone_hmac[:8]}"


def _serialize_brand_config(row: BrandConfig) -> dict[str, Any]:
    return {
        "brand": row.brand,
        "tone": row.tone,
        "allowed_actions": list(row.allowed_actions_json or []),
        "languages": list(row.languages_json or []),
        "escalation_note": row.escalation_note,
        "updated_at": _iso(row.updated_at),
    }


@router.get("/brand-configs")
async def list_brand_configs(
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(select(BrandConfig).order_by(BrandConfig.brand))
    ).scalars().all()
    if not rows:
        await seed_brand_configs(session)
        rows = (
            await session.execute(select(BrandConfig).order_by(BrandConfig.brand))
        ).scalars().all()
    return {
        "items": [_serialize_brand_config(r) for r in rows],
        "count": len(rows),
        "actions": list(TMS_ACTIONS),
        "languages": list(SUPPORTED_LANGUAGES),
    }


@router.get("/brand-configs/{brand}")
async def get_brand_config_detail(
    brand: str, session: AsyncSession = Depends(get_db_session)
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(BrandConfig).where(func.lower(BrandConfig.brand) == brand.strip().lower())
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Brand config not found: {brand}")
    return _serialize_brand_config(row)


@router.put("/brand-configs/{brand}")
async def update_brand_config(
    brand: str,
    body: BrandConfigUpdateRequest,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    brand_name = brand.strip()
    if not brand_name:
        raise HTTPException(status_code=422, detail="Brand name is required.")
    tone = body.tone.strip()
    if not tone:
        raise HTTPException(status_code=422, detail="Tone is required.")
    try:
        allowed_actions = normalize_action_list(body.allowed_actions, strict=True)
        languages = normalize_language_list(body.languages, strict=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not languages:
        raise HTTPException(status_code=422, detail="At least one supported language is required.")

    row = (
        await session.execute(
            select(BrandConfig).where(func.lower(BrandConfig.brand) == brand_name.lower())
        )
    ).scalars().first()
    if row is None:
        row = BrandConfig(brand=brand_name)
        session.add(row)
    row.tone = tone
    row.allowed_actions_json = allowed_actions
    row.languages_json = languages
    note = (body.escalation_note or "").strip()
    row.escalation_note = note or None
    row.updated_at = utcnow()
    await session.commit()
    await session.refresh(row)
    return _serialize_brand_config(row)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _encode_cursor(offset: int) -> str:
    raw = json.dumps({"o": max(0, int(offset))}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * ((4 - len(cursor) % 4) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        return max(0, int(data.get("o", 0)))
    except Exception:  # noqa: BLE001
        return 0


@router.get("/diagnostics")
async def ops_diagnostics(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    """Safe, non-PII operational diagnostics (no keys, phones, raw addresses, or prompts)."""
    from app.main import RUNTIME_STATUS

    settings = get_settings()
    pending_count = int(
        (
            await session.execute(
                select(func.count(PendingWrite.action_intent_id)).where(
                    PendingWrite.status == "pending"
                )
            )
        ).scalar()
        or 0
    )
    escalated_writes = int(
        (
            await session.execute(
                select(func.count(PendingWrite.action_intent_id)).where(
                    PendingWrite.status == "escalated"
                )
            )
        ).scalar()
        or 0
    )
    reconciled_writes = int(
        (
            await session.execute(
                select(func.count(PendingWrite.action_intent_id)).where(
                    PendingWrite.status == "reconciled"
                )
            )
        ).scalar()
        or 0
    )
    oldest_pending = (
        await session.execute(
            select(func.min(PendingWrite.created_at)).where(PendingWrite.status == "pending")
        )
    ).scalar_one_or_none()
    oldest_pending_age_sec = (
        round((utcnow() - _as_utc(oldest_pending)).total_seconds(), 1)
        if oldest_pending is not None
        else None
    )
    pending_openers = int(
        (
            await session.execute(
                select(func.count(Shipment.awb)).where(Shipment.outreach_status == "pending")
            )
        ).scalar()
        or 0
    )
    return {
        "scheduler": dict(RUNTIME_STATUS),
        "pending_writes_count": pending_count,
        "oldest_pending_write_age_seconds": oldest_pending_age_sec,
        "escalated_writes_count": escalated_writes,
        "reconciled_writes_count": reconciled_writes,
        "pending_openers_count": pending_openers,
        "voice_mode": (settings.voice_provider if settings.enable_voice_fallback else "disabled"),
        "gemini_configured": bool(settings.gemini_api_key),
        "llm_provider": settings.llm_provider,
        "llm_model": settings.gemini_model,
        "synced_at": _iso(utcnow()),
    }


@router.get("/metrics")
async def ops_metrics(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    """Evidence-backed KPI strip counting distinct NDRs, with honest pilot vs projected WA ₹."""
    shipments = (await session.execute(select(Shipment))).scalars().all()
    total_shipments = len(shipments)
    opted_out_shipments = sum(1 for s in shipments if s.opted_out)

    convs = (await session.execute(select(Conversation))).scalars().all()
    # Count distinct AWBs with real persisted outbound / inbound messages.
    outbound_awbs = set(
        (
            await session.execute(
                select(Conversation.awb)
                .join(Message, Message.conversation_id == Conversation.id)
                .where(Message.sender.in_(("agent", "ops")))
                .distinct()
            )
        ).scalars().all()
    )
    reached_awbs = set(
        (
            await session.execute(
                select(Conversation.awb)
                .join(Message, Message.conversation_id == Conversation.id)
                .where(Message.sender == "customer")
                .distinct()
            )
        ).scalars().all()
    )

    # Verified rescues: unique NDR with succeeded/reconciled reattempt/address/payment_mode
    # write, EXCLUDING any NDR with a superseding confirmed RTO!
    confirmed_writes = (
        await session.execute(
            select(PendingWrite)
            .where(PendingWrite.status.in_(("succeeded", "reconciled")))
            .order_by(PendingWrite.created_at.asc(), PendingWrite.action_intent_id.asc())
        )
    ).scalars().all()
    latest_outcome_by_awb: dict[str, str] = {}
    for pw in confirmed_writes:
        if pw.action in _RESCUED_WRITE_ACTIONS or pw.action == "rto":
            latest_outcome_by_awb[pw.awb] = pw.action
    rescued_awbs = {
        awb for awb, act in latest_outcome_by_awb.items() if act in _RESCUED_WRITE_ACTIONS
    }

    total_contacted = len(outbound_awbs)
    total_reached = len(reached_awbs & outbound_awbs)
    reach_rate_pct = round((total_reached / total_contacted) * 100.0, 1) if total_contacted else 0.0

    resolved_awbs = {c.awb for c in convs if c.state == "resolved"}
    escalated_awbs = {c.awb for c in convs if c.state == "escalated"}
    takeover_awbs = {c.awb for c in convs if c.human_takeover}

    # Outreach SLA: first eligible opener within 30 minutes of attempted_at.
    sla_eligible = 0
    sla_met = 0
    for s in shipments:
        if s.opted_out or s.outreach_status == "skipped_eval":
            continue
        if s.attempted_at and s.first_opener_at:
            diff_sec = (_as_utc(s.first_opener_at) - _as_utc(s.attempted_at)).total_seconds()
            if diff_sec >= 0:
                sla_eligible += 1
                if diff_sec <= 1800:
                    sla_met += 1
    outreach_sla_pct = round((sla_met / sla_eligible) * 100.0, 1) if sla_eligible else None

    ttr_minutes: list[float] = []
    for c in convs:
        if c.resolved_at and c.created_at:
            diff_sec = (_as_utc(c.resolved_at) - _as_utc(c.created_at)).total_seconds()
            if diff_sec >= 0:
                ttr_minutes.append(diff_sec / 60.0)

    median_ttr = round(statistics.median(ttr_minutes), 1) if ttr_minutes else None
    rescued_count = len(rescued_awbs)
    rescued_pct = round((rescued_count / total_contacted) * 100.0, 1) if total_contacted else 0.0

    actual_llm_cost_inr = float(
        (await session.execute(select(func.coalesce(func.sum(UsageLog.cost_inr), 0.0)))).scalar()
        or 0.0
    )
    actual_voice_cost_inr = float(
        (await session.execute(select(func.coalesce(func.sum(VoiceCall.cost_inr), 0.0)))).scalar()
        or 0.0
    )
    voice_calls_count = int(
        (await session.execute(select(func.count(VoiceCall.id)))).scalar() or 0
    )
    actual_voice_cost_per_call = (
        round(actual_voice_cost_inr / voice_calls_count, 4) if voice_calls_count else None
    )
    settings = get_settings()
    actual_infra_cost_inr = max(0.0, float(settings.pilot_monthly_infra_inr))
    actual_total_cost_inr = actual_llm_cost_inr + actual_infra_cost_inr + actual_voice_cost_inr
    actual_cost_per_rescued = (
        round(actual_total_cost_inr / rescued_count, 4) if rescued_count else None
    )
    actual_llm_cost_per_rescued = (
        round(actual_llm_cost_inr / rescued_count, 4) if rescued_count else None
    )
    wa_low = max(0.0, float(settings.whatsapp_session_cost_inr_low))
    wa_high = max(wa_low, float(settings.whatsapp_session_cost_inr_high))
    ceiling_inr = float(settings.rescue_cost_ceiling_inr)
    projected_low = (
        round((actual_total_cost_inr + total_contacted * wa_low) / rescued_count, 4)
        if rescued_count
        else None
    )
    projected_high = (
        round((actual_total_cost_inr + total_contacted * wa_high) / rescued_count, 4)
        if rescued_count
        else None
    )
    projected_within_ceiling = (
        bool(projected_high is not None and projected_high <= ceiling_inr)
        if rescued_count
        else None
    )

    pending_escalated = int(
        (
            await session.execute(
                select(func.count(PendingWrite.action_intent_id)).where(
                    PendingWrite.status == "escalated"
                )
            )
        ).scalar()
        or 0
    )

    return {
        "total_shipments": total_shipments,
        "total_contacted": total_contacted,
        "reached": total_reached,
        "reach_rate_pct": reach_rate_pct,
        "resolved": len(resolved_awbs),
        "rescued": rescued_count,
        "verified_rescues": rescued_count,
        "rescued_pct": rescued_pct,
        "outreach_sla_pct": outreach_sla_pct,
        "outreach_sla_met": sla_met,
        "outreach_sla_eligible": sla_eligible,
        "escalated": len(escalated_awbs),
        "escalated_writes": pending_escalated,
        "opted_out": opted_out_shipments,
        "human_takeover_active": len(takeover_awbs),
        "median_time_to_resolve_minutes": median_ttr,
        "final_delivery_metrics": {
            "available": False,
            "reason": "Final delivery outcome cohort feed not available in sandbox pilot.",
        },
        # Honest pilot cost reporting (Track B G1): actual web-chat pilot spend is
        # always separated from the hypothetical WhatsApp Business API projection.
        "actual_pilot_llm_cost_inr": round(actual_llm_cost_inr, 4),
        "actual_pilot_infra_cost_inr": round(actual_infra_cost_inr, 4),
        "actual_pilot_voice_cost_inr": round(actual_voice_cost_inr, 4),
        "actual_voice_calls_count": voice_calls_count,
        "actual_voice_cost_per_call_inr": actual_voice_cost_per_call,
        "actual_pilot_total_cost_inr": round(actual_total_cost_inr, 4),
        "actual_llm_cost_per_rescued_inr": actual_llm_cost_per_rescued,
        "actual_cost_per_rescued_inr": actual_cost_per_rescued,
        "whatsapp_session_cost_range_inr": [wa_low, wa_high],
        "projected_whatsapp_cost_per_rescued_inr_low": projected_low,
        "projected_whatsapp_cost_per_rescued_inr_high": projected_high,
        "rescue_cost_ceiling_inr": ceiling_inr,
        "projected_whatsapp_within_ceiling": projected_within_ceiling,
        "cost_scope_note": (
            "Actual pilot = web-chat LLM usage_logs + configured monthly infra + actual "
            "voice fallback per-call voice_calls.cost_inr (shown separately), amortized "
            "across verified rescued NDRs (succeeded/reconciled reattempt, address, or "
            "prepaid write, excluding superseding RTO). Projected WhatsApp = hypothetical "
            "Business API session fee range added separately. LLM usage_logs are valued at "
            "Gemini paid-tier reference rates ($0.30 input / $2.50 output per 1M tokens); "
            "the live demo's Google AI Studio free-tier token invoice is ₹0."
        ),
    }


@router.get("/shipments")
async def list_shipments(
    reason_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    conversation_state: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    language: str | None = Query(default=None),
    escalated: bool | None = Query(default=None),
    opted_out: bool | None = Query(default=None),
    needs_attention: bool | None = Query(default=None),
    q: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    # Latest conversation per shipment via deterministic tie-breaker (updated_at DESC, id DESC)
    latest_conv_id_subq = (
        select(Conversation.id)
        .where(Conversation.awb == Shipment.awb)
        .order_by(desc(Conversation.updated_at), desc(Conversation.id))
        .limit(1)
        .correlate(Shipment)
        .scalar_subquery()
    )
    uncertain_write_exists = (
        select(PendingWrite.action_intent_id)
        .where(
            PendingWrite.awb == Shipment.awb,
            PendingWrite.status.in_(("pending", "escalated")),
        )
        .correlate(Shipment)
        .exists()
    )

    stmt = select(Shipment, Conversation).outerjoin(
        Conversation, Conversation.id == latest_conv_id_subq
    )

    # Apply ALL filters IN SQL BEFORE limit/offset so row 201+ is always reachable!
    if reason_code:
        stmt = stmt.where(Shipment.reason_code == reason_code)
    if status:
        if status == "uncontacted":
            stmt = stmt.where(Conversation.id.is_(None))
        elif status == "closed_politely":
            # Backward-compatible legacy filter: accept both the conversation
            # state and the outcome used when a conversation was closed politely.
            stmt = stmt.where(
                or_(
                    Conversation.state == "closed_politely",
                    Conversation.outcome == "close_politely",
                    Shipment.status == status,
                )
            )
        elif status == "no_reply":
            stmt = stmt.where(
                or_(Conversation.outcome == "no_reply", Shipment.status == status)
            )
        else:
            # Backward-compatible legacy filter: old clients used shipment status,
            # recent cached clients used conversation state; accept either.
            stmt = stmt.where(or_(Conversation.state == status, Shipment.status == status))
    if conversation_state:
        if conversation_state == "uncontacted":
            stmt = stmt.where(Conversation.id.is_(None))
        elif conversation_state == "closed_politely":
            stmt = stmt.where(
                or_(
                    Conversation.state == "closed_politely",
                    Conversation.outcome == "close_politely",
                )
            )
        elif conversation_state == "no_reply":
            stmt = stmt.where(Conversation.outcome == "no_reply")
        else:
            stmt = stmt.where(Conversation.state == conversation_state)
    if brand:
        stmt = stmt.where(Shipment.brand == brand)
    if opted_out is not None:
        stmt = stmt.where(Shipment.opted_out.is_(opted_out))
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Shipment.awb.ilike(pattern), Shipment.ndr_id.ilike(pattern)))
    if language:
        stmt = stmt.where(
            func.coalesce(Conversation.language, Shipment.preferred_language, "en") == language
        )
    if escalated is True:
        stmt = stmt.where(Conversation.state == "escalated")
    elif escalated is False:
        stmt = stmt.where(
            or_(Conversation.id.is_(None), Conversation.state != "escalated")
        )
    if needs_attention is True:
        stmt = stmt.where(
            or_(
                Conversation.state == "escalated",
                Shipment.outreach_status == "pending",
                uncertain_write_exists,
            )
        )

    total_matching = int(
        (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar() or 0
    )

    offset = _decode_cursor(cursor)
    page_rows = (
        await session.execute(
            stmt.order_by(desc(Shipment.updated_at), Shipment.awb.asc())
            .offset(offset)
            .limit(limit)
        )
    ).all()

    conv_ids = [conv.id for _, conv in page_rows if conv is not None]
    last_msg_by_conv: dict[str, Message] = {}
    if conv_ids:
        msgs = (
            await session.execute(
                select(Message)
                .where(Message.conversation_id.in_(conv_ids))
                .order_by(desc(Message.created_at), desc(Message.id))
            )
        ).scalars().all()
        for m in msgs:
            last_msg_by_conv.setdefault(m.conversation_id, m)

    items: list[dict[str, Any]] = []
    for s, conv in page_rows:
        conv_lang = conv.language if conv else (s.preferred_language or "en")
        last_msg = last_msg_by_conv.get(conv.id) if conv else None
        items.append(
            {
                "awb": s.awb,
                "ndr_id": s.ndr_id,
                "brand": s.brand,
                "reason_code": s.reason_code,
                "city": (s.address_json or {}).get("city"),
                "cod_amount": s.cod_amount,
                "payment_mode": s.payment_mode,
                "attempt_no": s.attempt_no,
                "status": s.status,
                "opted_out": s.opted_out,
                "outreach_status": s.outreach_status,
                "language": conv_lang,
                "conversation_id": conv.id if conv else None,
                "conversation_state": conv.state if conv else "uncontacted",
                "human_takeover": bool(conv.human_takeover) if conv else False,
                "outcome": conv.outcome if conv else None,
                "reminder_sent_at": _iso(conv.reminder_sent_at) if conv else None,
                "last_message": (last_msg.text[:100] if last_msg else None),
                "last_message_sender": (last_msg.sender if last_msg else None),
                "updated_at": _iso(conv.updated_at if conv else s.updated_at),
            }
        )

    next_offset = offset + len(items)
    has_more = next_offset < total_matching
    next_cursor = _encode_cursor(next_offset) if has_more else None

    # Dynamic filter facets
    brands = sorted(
        b for b in (await session.execute(select(Shipment.brand).distinct())).scalars().all() if b
    )
    reasons = sorted(
        r
        for r in (await session.execute(select(Shipment.reason_code).distinct())).scalars().all()
        if r
    )

    return {
        "items": items,
        "count": len(items),
        "total_matching": total_matching,
        "offset": offset,
        "has_more": has_more,
        "next_cursor": next_cursor,
        "facets": {
            "brands": brands,
            "reason_codes": reasons,
            "languages": ["en", "hinglish", "hi", "ta"],
        },
        "synced_at": _iso(utcnow()),
    }


@router.get("/shipments/{awb}")
async def get_shipment_detail(
    awb: str, session: AsyncSession = Depends(get_db_session)
) -> dict[str, Any]:
    shipment = await session.get(Shipment, awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found.")

    conv = (
        await session.execute(
            select(Conversation)
            .where(Conversation.awb == awb)
            .order_by(desc(Conversation.updated_at))
        )
    ).scalars().first()

    messages: list[dict[str, Any]] = []
    if conv is not None:
        rows = (
            await session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at)
            )
        ).scalars().all()
        messages = [
            {
                "id": m.id,
                "sender": m.sender,
                "text": m.text,
                "masked_text": m.masked_text,
                "created_at": _iso(m.created_at),
            }
            for m in rows
        ]

    timeline_rows = (
        await session.execute(
            select(TimelineEvent)
            .where(TimelineEvent.awb == awb)
            .order_by(TimelineEvent.created_at)
        )
    ).scalars().all()
    write_rows = (
        await session.execute(
            select(PendingWrite)
            .where(PendingWrite.awb == awb)
            .order_by(desc(PendingWrite.created_at))
        )
    ).scalars().all()
    voice_rows = (
        await session.execute(
            select(VoiceCall)
            .where(VoiceCall.awb == awb)
            .order_by(desc(VoiceCall.created_at))
        )
    ).scalars().all()

    return {
        "shipment": {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand": shipment.brand,
            "reason_code": shipment.reason_code,
            "courier_remark": shipment.courier_remark,
            "attempt_no": shipment.attempt_no,
            "attempted_at": _iso(shipment.attempted_at),
            "payment_mode": shipment.payment_mode,
            "cod_amount": shipment.cod_amount,
            "customer_name": shipment.customer_name,
            "phone_ref": _phone_hint(shipment.phone_hmac),
            "preferred_language": shipment.preferred_language,
            "address": shipment.address_json,
            "items": shipment.items_json,
            "status": shipment.status,
            "opted_out": shipment.opted_out,
            "last_reconciled_at": _iso(shipment.last_reconciled_at),
        },
        "conversation": (
            {
                "id": conv.id,
                "channel": conv.channel,
                "state": conv.state,
                "language": conv.language,
                "human_takeover": conv.human_takeover,
                "outcome": conv.outcome,
                "reminder_sent_at": _iso(conv.reminder_sent_at),
                "collected_summary": {
                    "has_line1": bool(((conv.collected_json or {}).get("address") or {}).get("line1")),
                    "has_landmark": bool(((conv.collected_json or {}).get("address") or {}).get("landmark")),
                    "pincode": ((conv.collected_json or {}).get("address") or {}).get("pincode"),
                    "pending_action": ((conv.collected_json or {}).get("pending_action") or {}).get("action"),
                },
                "created_at": _iso(conv.created_at),
                "updated_at": _iso(conv.updated_at),
                "resolved_at": _iso(conv.resolved_at),
            }
            if conv
            else None
        ),
        "messages": messages,
        "timeline": [
            {
                "id": ev.id,
                "event_type": ev.event_type,
                "actor": ev.actor,
                "metadata": ev.metadata_json,
                "created_at": _iso(ev.created_at),
            }
            for ev in timeline_rows
        ],
        "pending_writes": [
            {
                "action_intent_id": pw.action_intent_id,
                "idempotency_key": pw.idempotency_key,
                "action": pw.action,
                "status": pw.status,
                "attempts": pw.attempts,
                "last_http_status": pw.last_http_status,
                "last_error": pw.last_error,
                "created_at": _iso(pw.created_at),
                "updated_at": _iso(pw.updated_at),
            }
            for pw in write_rows
        ],
        "voice_calls": [serialize_voice_call(vc) for vc in voice_rows],
        "synced_at": _iso(utcnow()),
    }


@router.post("/conversations/{conversation_id}/takeover")
async def set_human_takeover(
    conversation_id: str,
    body: TakeoverRequest,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    conv.human_takeover = body.enabled
    conv.updated_at = utcnow()
    session.add(
        TimelineEvent(
            awb=conv.awb,
            event_type="human_takeover_started" if body.enabled else "human_takeover_ended",
            actor=body.actor,
            metadata_json={"conversation_id": conv.id},
        )
    )
    await session.commit()
    return {"conversation_id": conv.id, "human_takeover": conv.human_takeover}


@router.post("/conversations/{conversation_id}/messages")
async def send_ops_message(
    conversation_id: str,
    body: OpsMessageRequest,
    session: AsyncSession = Depends(get_db_session),
    crypto: CryptoBox = Depends(get_ops_crypto),
) -> dict[str, Any]:
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    if not conv.human_takeover:
        raise HTTPException(
            status_code=409,
            detail="Enable human takeover before sending a manual ops message.",
        )

    shipment = await session.get(Shipment, conv.awb)
    phone_hmac = conv.phone_hmac or (shipment.phone_hmac if shipment else None)
    if conv.state == "opted_out" or await is_customer_opted_out(session, phone_hmac):
        raise HTTPException(
            status_code=409,
            detail="Customer has permanently opted out (STOP). Outbound messaging is blocked.",
        )

    if violates_anti_promise(body.text):
        raise HTTPException(
            status_code=422,
            detail=(
                "Message blocked by brand policy: affirmative promises of refunds, "
                "discounts, coupons, or free delivery are not allowed. Use a polite refusal instead."
            ),
        )

    known_phone = None
    if shipment and shipment.customer_phone_enc:
        try:
            known_phone = crypto.decrypt(shipment.customer_phone_enc)
        except ValueError:
            known_phone = None

    raw_text = body.text.strip()
    masked_text = mask_pii(
        raw_text,
        customer_name=shipment.customer_name if shipment else None,
        known_phone=known_phone,
        known_address=shipment.address_json if shipment else None,
        extracted_address=(conv.collected_json or {}).get("address"),
        mask_address_hints=True,
    )
    msg = Message(
        conversation_id=conv.id,
        sender="ops",
        text=raw_text,
        masked_text=masked_text,
    )
    session.add(msg)
    conv.updated_at = utcnow()
    session.add(
        TimelineEvent(
            awb=conv.awb,
            event_type="ops_message_sent",
            actor=body.actor,
            metadata_json={"conversation_id": conv.id},
        )
    )
    await session.commit()
    return {
        "id": msg.id,
        "sender": msg.sender,
        "text": msg.text,
        "created_at": _iso(msg.created_at),
    }


@router.post("/conversations/{conversation_id}/resolve")
async def resolve_conversation(
    conversation_id: str,
    body: ResolveRequest,
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")

    requested_outcome = body.outcome.strip()
    if requested_outcome in _ACTION_REQUIRED_OUTCOMES:
        required_action = _OUTCOME_TO_WRITE_ACTION[requested_outcome]
        confirmed_pw = (
            await session.execute(
                select(PendingWrite.action_intent_id).where(
                    PendingWrite.awb == conv.awb,
                    PendingWrite.action == required_action,
                    PendingWrite.status.in_(("succeeded", "reconciled")),
                )
            )
        ).scalars().first()
        if confirmed_pw is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Cannot mark outcome '{requested_outcome}' without a confirmed TMS write "
                    f"({required_action}). Use the structured Ops Action form to execute it, "
                    "or close administratively with 'ops_resolved'."
                ),
            )

    conv.state = "closed_politely" if requested_outcome == "close_politely" else "resolved"
    conv.outcome = requested_outcome
    conv.resolved_at = utcnow()
    conv.updated_at = utcnow()
    session.add(
        TimelineEvent(
            awb=conv.awb,
            event_type="ops_resolved",
            actor=body.actor,
            metadata_json={"conversation_id": conv.id, "outcome": requested_outcome},
        )
    )
    await session.commit()
    return {"conversation_id": conv.id, "state": conv.state, "outcome": conv.outcome}


@router.post("/conversations/{conversation_id}/actions")
async def execute_ops_action(
    conversation_id: str,
    body: OpsActionRequest,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_ops_tms_client),
    crypto: CryptoBox = Depends(get_ops_crypto),
) -> dict[str, Any]:
    """Execute a structured, validated TMS action from ops (requires takeover & confirm)."""
    conv = await session.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    shipment = await session.get(Shipment, conv.awb)
    if shipment is None:
        raise HTTPException(status_code=404, detail="Shipment not found.")
    if not conv.human_takeover:
        raise HTTPException(
            status_code=409,
            detail="Enable human takeover before executing a manual ops TMS action.",
        )
    if not body.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Explicit confirmation (confirmed=true) is required before executing a TMS write.",
        )

    phone_hmac = conv.phone_hmac or shipment.phone_hmac
    if conv.state == "opted_out" or await is_customer_opted_out(session, phone_hmac):
        raise HTTPException(
            status_code=409,
            detail="Customer has permanently opted out (STOP). Manual TMS actions are blocked.",
        )

    action = body.action.strip()
    if action not in ("reattempt", "address", "payment_mode", "rto"):
        raise HTTPException(status_code=422, detail=f"Unsupported ops action: {action}")

    brand_cfg = await get_brand_config(session, shipment.brand)
    if not brand_cfg.allows_action(action):
        raise HTTPException(
            status_code=409,
            detail=f"Action '{action}' is disabled by brand policy for {shipment.brand}.",
        )

    settings = get_settings()
    api_key = ""
    if conv.tms_api_key_enc:
        try:
            api_key = crypto.decrypt(conv.tms_api_key_enc) or ""
        except ValueError:
            api_key = ""
    if not api_key:
        api_key = settings.tms_api_key

    payload: dict[str, Any]
    if action == "reattempt":
        date_res = resolve_reattempt_date(explicit_date=body.date)
        if not date_res.ok:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid re-attempt date ({date_res.reason}); allowed IST today..+3 excluding Sundays.",
            )
        slot = (body.slot or "").strip().lower()
        if slot not in VALID_SLOTS:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid slot '{body.slot}'; expected one of {VALID_SLOTS}.",
            )
        payload = {
            "date": date_res.iso_date,
            "slot": slot,
            "note": (body.note or "ops confirmed action").strip()[:200],
        }
    elif action == "address":
        line1 = (body.line1 or "").strip()
        landmark = (body.landmark or "").strip()
        city = (body.city or (shipment.address_json or {}).get("city") or "").strip()
        pincode = (body.pincode or "").strip()
        if not line1 or not landmark or not city or not is_valid_pincode_format(pincode):
            raise HTTPException(
                status_code=422,
                detail="Address update requires line1, landmark, city, and a valid 6-digit pincode.",
            )
        if settings.enable_pincode_serviceability and tms_client is not None and api_key:
            lookup = await lookup_pincode_serviceability(
                tms_client,
                api_key,
                pincode,
                ttl_seconds=settings.pincode_cache_ttl_seconds,
            )
            session.add(
                TimelineEvent(
                    awb=shipment.awb,
                    event_type="pincode_serviceability_checked",
                    actor=body.actor,
                    metadata_json={
                        "conversation_id": conv.id,
                        "pincode": pincode,
                        "valid": lookup.valid,
                        "serviceable": lookup.serviceable,
                        "cached": lookup.cached,
                        "checked_at": lookup.checked_at,
                        "city": lookup.city,
                        "state": lookup.state,
                        "lookup_failed": bool(lookup.error),
                        "error": lookup.error,
                        "source": "ops_action",
                    },
                )
            )
            if lookup.serviceable is False:
                await session.commit()
                raise HTTPException(
                    status_code=422,
                    detail="Pincode is not serviceable for delivery; no TMS write was executed.",
                )
            await session.commit()
        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
    elif action == "payment_mode":
        if (shipment.payment_mode or "").strip().lower() == "prepaid":
            raise HTTPException(status_code=409, detail="Shipment is already recorded as prepaid.")
        payload = {"mode": "prepaid"}
    else:
        reason = (body.reason or "").strip()[:200]
        if not reason:
            raise HTTPException(status_code=422, detail="An RTO reason is required.")
        payload = {"reason": reason}

    if not api_key:
        raise HTTPException(status_code=400, detail="No TMS API key available for this shipment.")

    result = await execute_confirmed_action(
        session,
        tms_client,
        awb=shipment.awb,
        ndr_id=shipment.ndr_id,
        action=action,
        payload=payload,
        api_key=api_key,
        conversation_id=conv.id,
        actor=body.actor,
    )
    assert result is not None
    return {
        "action_intent_id": result.action_intent_id,
        "idempotency_key": result.idempotency_key,
        "action": result.action,
        "outcome": result.outcome,
        "reconciled": result.reconciled,
        "confirmed": result.confirmed,
        "attempts": result.attempts,
        "error": result.error,
    }


@router.post("/writes/{action_intent_id}/retry")
async def manual_retry_write(
    action_intent_id: str,
    session: AsyncSession = Depends(get_db_session),
    tms_client: TMSClient = Depends(get_ops_tms_client),
    crypto: CryptoBox = Depends(get_ops_crypto),
) -> dict[str, Any]:
    pending = await session.get(PendingWrite, action_intent_id)
    if pending is None:
        raise HTTPException(status_code=404, detail="PendingWrite not found.")

    settings = get_settings()
    api_key = ""
    if pending.conversation_id:
        conv = await session.get(Conversation, pending.conversation_id)
        if conv and conv.tms_api_key_enc:
            api_key = crypto.decrypt(conv.tms_api_key_enc) or ""
    if not api_key:
        api_key = settings.tms_api_key
    if not api_key:
        raise HTTPException(status_code=400, detail="No TMS API key available for retry.")

    result = await retry_pending_write(
        session, tms_client, action_intent_id, api_key=api_key, actor="ops"
    )
    return {
        "action_intent_id": result.action_intent_id,
        "idempotency_key": result.idempotency_key,
        "outcome": result.outcome,
        "reconciled": result.reconciled,
        "attempts": result.attempts,
        "error": result.error,
    }


@router.post("/shipments/{awb}/voice-fallback")
async def trigger_shipment_voice_fallback(
    awb: str,
    session: AsyncSession = Depends(get_db_session),
    provider: VoiceProvider = Depends(get_ops_voice_provider),
    crypto: CryptoBox = Depends(get_ops_crypto),
) -> dict[str, Any]:
    """Ops button hook: idempotently trigger the single voice fallback for an NDR."""
    try:
        outcome = await trigger_voice_fallback(
            session,
            awb=awb,
            provider=provider,
            crypto=crypto,
            actor="ops_agent",
            source="ops_manual",
        )
    except VoiceFallbackError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return {
        "voice_call": serialize_voice_call(outcome.call),
        "created": outcome.created,
        "idempotent": outcome.idempotent,
    }


@router.post("/conversations/{conversation_id}/voice-fallback")
async def trigger_conversation_voice_fallback(
    conversation_id: str,
    session: AsyncSession = Depends(get_db_session),
    provider: VoiceProvider = Depends(get_ops_voice_provider),
    crypto: CryptoBox = Depends(get_ops_crypto),
) -> dict[str, Any]:
    """Conversation-scoped alias for the ops voice fallback trigger."""
    try:
        outcome = await trigger_voice_fallback(
            session,
            conversation_id=conversation_id,
            provider=provider,
            crypto=crypto,
            actor="ops_agent",
            source="ops_manual",
        )
    except VoiceFallbackError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return {
        "voice_call": serialize_voice_call(outcome.call),
        "created": outcome.created,
        "idempotent": outcome.idempotent,
    }
