from __future__ import annotations

import logging
import statistics
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.brand_configs import (
    SUPPORTED_LANGUAGES,
    TMS_ACTIONS,
    normalize_action_list,
    normalize_language_list,
    seed_brand_configs,
)
from app.config import get_settings
from app.db import get_db_session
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
from app.security import CryptoBox
from app.tms_client import TMSClient
from app.voice_service import (
    VoiceFallbackError,
    VoiceProvider,
    get_voice_provider,
    serialize_voice_call,
    trigger_voice_fallback,
)
from app.write_executor import retry_pending_write

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/ops", tags=["ops"])

_RESCUED_OUTCOMES = ("reattempt", "address_update", "prepaid")


class TakeoverRequest(BaseModel):
    enabled: bool
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class OpsMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class ResolveRequest(BaseModel):
    outcome: str = Field(default="ops_resolved", min_length=1, max_length=64)
    actor: str = Field(default="ops_agent", min_length=1, max_length=64)


class BrandConfigUpdateRequest(BaseModel):
    tone: str = Field(..., min_length=1, max_length=64)
    allowed_actions: list[str] = Field(default_factory=list)
    languages: list[str] = Field(..., min_length=1)
    escalation_note: str | None = Field(default=None, max_length=1000)


def get_ops_tms_client() -> TMSClient:
    return TMSClient()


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


@router.get("/metrics")
async def ops_metrics(session: AsyncSession = Depends(get_db_session)) -> dict[str, Any]:
    """Live KPI strip + honest actual pilot web-chat/LLM cost (no hypothetical WA fees mixed in)."""
    total_shipments = int(
        (await session.execute(select(func.count(Shipment.awb)))).scalar() or 0
    )
    convs = (await session.execute(select(Conversation))).scalars().all()
    opted_out_shipments = int(
        (await session.execute(select(func.count(Shipment.awb)).where(Shipment.opted_out.is_(True)))).scalar()
        or 0
    )

    total_contacted = len(convs)
    resolved_convs = [c for c in convs if c.state == "resolved"]
    rescued_convs = [c for c in convs if c.outcome in _RESCUED_OUTCOMES]
    escalated_convs = [c for c in convs if c.state == "escalated"]
    takeover_convs = [c for c in convs if c.human_takeover]

    ttr_minutes: list[float] = []
    for c in convs:
        if c.resolved_at and c.created_at:
            diff_sec = (c.resolved_at - c.created_at).total_seconds()
            if diff_sec >= 0:
                ttr_minutes.append(diff_sec / 60.0)

    median_ttr = round(statistics.median(ttr_minutes), 1) if ttr_minutes else None
    rescued_count = len(rescued_convs)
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
        "resolved": len(resolved_convs),
        "rescued": rescued_count,
        "rescued_pct": rescued_pct,
        "escalated": len(escalated_convs),
        "escalated_writes": pending_escalated,
        "opted_out": opted_out_shipments,
        "human_takeover_active": len(takeover_convs),
        "median_time_to_resolve_minutes": median_ttr,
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
            "across rescued shipments. Projected WhatsApp = hypothetical Business API "
            "session fee range added separately; never mixed into actual pilot spend."
        ),
    }


@router.get("/shipments")
async def list_shipments(
    reason_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    language: str | None = Query(default=None),
    escalated: bool | None = Query(default=None),
    opted_out: bool | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    stmt = select(Shipment).order_by(desc(Shipment.updated_at))
    if reason_code:
        stmt = stmt.where(Shipment.reason_code == reason_code)
    if status:
        stmt = stmt.where(Shipment.status == status)
    if brand:
        stmt = stmt.where(Shipment.brand == brand)
    if opted_out is not None:
        stmt = stmt.where(Shipment.opted_out.is_(opted_out))
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(Shipment.awb.ilike(pattern), Shipment.ndr_id.ilike(pattern)))

    shipments = (await session.execute(stmt.limit(limit))).scalars().all()
    awbs = [s.awb for s in shipments]

    latest_conv_by_awb: dict[str, Conversation] = {}
    last_msg_by_conv: dict[str, Message] = {}
    if awbs:
        convs = (
            await session.execute(
                select(Conversation)
                .where(Conversation.awb.in_(awbs))
                .order_by(desc(Conversation.updated_at))
            )
        ).scalars().all()
        for c in convs:
            latest_conv_by_awb.setdefault(c.awb, c)

        conv_ids = [c.id for c in latest_conv_by_awb.values()]
        if conv_ids:
            msgs = (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id.in_(conv_ids))
                    .order_by(desc(Message.created_at))
                )
            ).scalars().all()
            for m in msgs:
                last_msg_by_conv.setdefault(m.conversation_id, m)

    items: list[dict[str, Any]] = []
    for s in shipments:
        conv = latest_conv_by_awb.get(s.awb)
        conv_lang = conv.language if conv else (s.preferred_language or "en")
        conv_escalated = bool(conv and conv.state == "escalated")
        if language and conv_lang != language:
            continue
        if escalated is not None and conv_escalated != escalated:
            continue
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

    msg = Message(
        conversation_id=conv.id,
        sender="ops",
        text=body.text.strip(),
        masked_text=body.text.strip(),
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
    conv.state = "resolved"
    conv.outcome = body.outcome
    conv.resolved_at = utcnow()
    conv.updated_at = utcnow()
    session.add(
        TimelineEvent(
            awb=conv.awb,
            event_type="ops_resolved",
            actor=body.actor,
            metadata_json={"conversation_id": conv.id, "outcome": body.outcome},
        )
    )
    await session.commit()
    return {"conversation_id": conv.id, "state": conv.state, "outcome": conv.outcome}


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
