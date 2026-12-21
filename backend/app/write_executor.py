from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Conversation, PendingWrite, Shipment, TimelineEvent, utcnow
from app.tms_client import TMSAmbiguousWriteError, TMSClient, TMSClientError, TMSError

logger = logging.getLogger(__name__)


@dataclass
class WriteResult:
    action_intent_id: str
    idempotency_key: str
    action: str
    outcome: str  # succeeded | reconciled | rejected | escalated
    reconciled: bool = False
    status_code: int | None = None
    attempts: int = 0
    response_data: dict[str, Any] | None = None
    error: str | None = None

    @property
    def confirmed(self) -> bool:
        return self.outcome in ("succeeded", "reconciled")


def make_idempotency_key(action_intent_id: str) -> str:
    """Derive Idempotency-Key strictly from the unique logical action_intent_id."""
    return f"ndr-{action_intent_id}"


def _scrub_payload_for_timeline(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Keep PII (street line1, landmark) out of timeline metadata logs."""
    if action == "address":
        return {
            "has_line1": bool(payload.get("line1")),
            "has_landmark": bool(payload.get("landmark")),
            "city": payload.get("city"),
            "pincode": payload.get("pincode"),
        }
    return dict(payload)


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _matches_intended_action(
    shipment_data: dict[str, Any],
    action: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> bool:
    """Check whether GET /v1/shipments/{awb} proves the intended write already landed.

    Inspects both top-level/nested shipment fields and timeline entries defensively
    so reconciliation works even when field naming varies across sandbox builds.
    """
    shipment_obj = shipment_data.get("shipment") if isinstance(shipment_data.get("shipment"), dict) else shipment_data
    timeline = shipment_data.get("timeline") or shipment_obj.get("timeline") or []
    if not isinstance(timeline, list):
        timeline = []

    # 1. Exact idempotency key echoed in timeline (strongest proof when present)
    for event in timeline:
        if isinstance(event, dict) and event.get("idempotency_key") == idempotency_key:
            return True

    status = _norm(shipment_obj.get("status") or shipment_data.get("status"))

    if action == "reattempt":
        target_date = _norm(payload.get("date"))
        target_slot = _norm(payload.get("slot"))
        reattempt_obj = shipment_obj.get("reattempt") if isinstance(shipment_obj.get("reattempt"), dict) else {}
        cand_date = _norm(
            reattempt_obj.get("date")
            or shipment_obj.get("reattempt_date")
            or shipment_obj.get("scheduled_date")
        )
        cand_slot = _norm(
            reattempt_obj.get("slot")
            or shipment_obj.get("reattempt_slot")
            or shipment_obj.get("scheduled_slot")
        )
        if cand_date == target_date and cand_slot == target_slot and target_date:
            return True
        for ev in timeline:
            if not isinstance(ev, dict):
                continue
            ev_blob = _norm(ev)
            ev_type = _norm(ev.get("type") or ev.get("event") or ev.get("action") or ev.get("status"))
            if "reattempt" in ev_type or "reschedul" in ev_type:
                if target_date and target_date in ev_blob and (not target_slot or target_slot in ev_blob):
                    return True
        return False

    if action == "address":
        target_pin = _norm(payload.get("pincode"))
        target_line1 = _norm(payload.get("line1"))
        addr = shipment_obj.get("address") if isinstance(shipment_obj.get("address"), dict) else {}
        if (
            target_pin
            and _norm(addr.get("pincode")) == target_pin
            and (not target_line1 or _norm(addr.get("line1")) == target_line1)
        ):
            return True
        for ev in timeline:
            if not isinstance(ev, dict):
                continue
            ev_type = _norm(ev.get("type") or ev.get("event") or ev.get("action") or ev.get("status"))
            if "address" in ev_type:
                ev_blob = _norm(ev)
                if target_pin and target_pin in ev_blob:
                    return True
        return False

    if action == "payment_mode":
        target_mode = _norm(payload.get("mode") or "prepaid")
        if _norm(shipment_obj.get("payment_mode")) == target_mode:
            return True
        for ev in timeline:
            if not isinstance(ev, dict):
                continue
            ev_type = _norm(ev.get("type") or ev.get("event") or ev.get("action") or ev.get("status"))
            if ("payment" in ev_type or "prepaid" in ev_type) and target_mode in _norm(ev):
                return True
        return False

    if action == "rto":
        if "rto" in status or "return" in status:
            return True
        for ev in timeline:
            if not isinstance(ev, dict):
                continue
            ev_type = _norm(ev.get("type") or ev.get("event") or ev.get("action") or ev.get("status"))
            if "rto" in ev_type:
                return True
        return False

    if action == "opt_out":
        if bool(shipment_obj.get("opted_out")) or "opt_out" in status or "opt-out" in status:
            return True
        for ev in timeline:
            if not isinstance(ev, dict):
                continue
            ev_type = _norm(ev.get("type") or ev.get("event") or ev.get("action") or ev.get("status"))
            if "opt_out" in ev_type or "opt-out" in ev_type or "optout" in ev_type:
                return True
        return False

    return False


async def _add_timeline(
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


async def _reconcile_write(
    session: AsyncSession,
    tms_client: TMSClient,
    pending: PendingWrite,
    *,
    api_key: str,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Mandatory GET /v1/shipments/{awb} verification after any ambiguous write outcome."""
    try:
        shipment_data = await tms_client.get_shipment(pending.awb, api_key=api_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Mandatory reconciliation GET failed for awb=%s intent=%s: %s",
            pending.awb,
            pending.action_intent_id,
            type(exc).__name__,
        )
        return False, None, f"reconciliation_get_failed: {type(exc).__name__}"

    matched = _matches_intended_action(
        shipment_data,
        pending.action,
        pending.payload_json or {},
        pending.idempotency_key,
    )
    return matched, shipment_data, None


async def execute_confirmed_action(
    session: AsyncSession,
    tms_client: TMSClient,
    *,
    awb: str,
    ndr_id: str,
    action: str,
    payload: dict[str, Any],
    api_key: str,
    conversation_id: str | None = None,
    expected_conversation_state: str | None = None,
    actor: str = "agent",
) -> WriteResult | None:
    """Create a unique action_intent_id, persist pending_writes, execute, and reconcile.

    If ``expected_conversation_state`` is provided, atomically transitions the
    conversation to ``executing`` first; returns ``None`` if another worker already
    claimed the transition (preventing duplicate action intents on double-clicks).
    """
    if conversation_id and expected_conversation_state:
        result = await session.execute(
            update(Conversation)
            .where(
                Conversation.id == conversation_id,
                Conversation.state == expected_conversation_state,
            )
            .values(state="executing", updated_at=utcnow())
        )
        if (result.rowcount or 0) == 0:
            await session.rollback()
            return None

    action_intent_id = str(uuid.uuid4())
    idempotency_key = make_idempotency_key(action_intent_id)

    pending = PendingWrite(
        action_intent_id=action_intent_id,
        idempotency_key=idempotency_key,
        awb=awb,
        ndr_id=ndr_id,
        conversation_id=conversation_id,
        action=action,
        payload_json=dict(payload),
        status="pending",
        attempts=0,
    )
    session.add(pending)
    await _add_timeline(
        session,
        awb,
        "tms_write_started",
        actor,
        {
            "action": action,
            "action_intent_id": action_intent_id,
            "idempotency_key": idempotency_key,
            "payload_summary": _scrub_payload_for_timeline(action, payload),
        },
    )
    # Persist intent + key BEFORE any outbound HTTP request.
    await session.commit()

    return await _dispatch_pending_write(session, tms_client, pending, api_key=api_key, actor=actor)


async def retry_pending_write(
    session: AsyncSession,
    tms_client: TMSClient,
    action_intent_id: str,
    *,
    api_key: str,
    actor: str = "ops",
) -> WriteResult:
    """Retry an existing pending/escalated write reusing its ORIGINAL idempotency key."""
    pending = await session.get(PendingWrite, action_intent_id)
    if pending is None:
        raise ValueError(f"PendingWrite not found: {action_intent_id}")
    if pending.status in ("succeeded", "reconciled"):
        return WriteResult(
            action_intent_id=pending.action_intent_id,
            idempotency_key=pending.idempotency_key,
            action=pending.action,
            outcome=pending.status,
            reconciled=(pending.status == "reconciled"),
            status_code=pending.last_http_status,
            attempts=pending.attempts,
            response_data=pending.response_json,
        )
    return await _dispatch_pending_write(session, tms_client, pending, api_key=api_key, actor=actor)


async def _dispatch_pending_write(
    session: AsyncSession,
    tms_client: TMSClient,
    pending: PendingWrite,
    *,
    api_key: str,
    actor: str,
) -> WriteResult:
    try:
        resp = await tms_client.execute_write(
            pending.action,
            pending.awb,
            pending.payload_json or {},
            api_key=api_key,
            idempotency_key=pending.idempotency_key,
        )
        pending.attempts += resp.attempts
        pending.last_http_status = resp.status_code
        pending.last_error = None
        pending.response_json = resp.data
        pending.status = "succeeded"
        await _sync_shipment_after_confirmed_write(session, pending)
        await _add_timeline(
            session,
            pending.awb,
            "tms_write_succeeded",
            actor,
            {
                "action": pending.action,
                "action_intent_id": pending.action_intent_id,
                "idempotency_key": pending.idempotency_key,
                "attempts": pending.attempts,
                "status_code": resp.status_code,
            },
        )
        await session.commit()
        return WriteResult(
            action_intent_id=pending.action_intent_id,
            idempotency_key=pending.idempotency_key,
            action=pending.action,
            outcome="succeeded",
            status_code=resp.status_code,
            attempts=pending.attempts,
            response_data=resp.data,
        )

    except TMSClientError as exc:
        pending.attempts += exc.attempts
        pending.last_http_status = exc.status_code
        pending.last_error = str(exc)
        pending.response_json = exc.response_body if isinstance(exc.response_body, dict) else None
        pending.status = "failed_non_retryable"
        await _add_timeline(
            session,
            pending.awb,
            "tms_write_rejected",
            actor,
            {
                "action": pending.action,
                "action_intent_id": pending.action_intent_id,
                "idempotency_key": pending.idempotency_key,
                "attempts": pending.attempts,
                "status_code": exc.status_code,
            },
        )
        await session.commit()
        return WriteResult(
            action_intent_id=pending.action_intent_id,
            idempotency_key=pending.idempotency_key,
            action=pending.action,
            outcome="rejected",
            status_code=exc.status_code,
            attempts=pending.attempts,
            response_data=pending.response_json,
            error=str(exc),
        )

    except (TMSAmbiguousWriteError, TMSError) as exc:
        pending.attempts += exc.attempts
        pending.last_http_status = exc.status_code
        pending.last_error = str(exc)

        # MANDATORY reconciliation after ambiguous failure / timeout / dropped response.
        confirmed, shipment_data, recon_error = await _reconcile_write(
            session, tms_client, pending, api_key=api_key
        )
        if confirmed:
            pending.status = "reconciled"
            pending.last_error = None
            pending.response_json = {"reconciled_from_shipment": True}
            await _sync_shipment_after_confirmed_write(session, pending, reconciled=True)
            await _add_timeline(
                session,
                pending.awb,
                "tms_write_reconciled",
                "system",
                {
                    "action": pending.action,
                    "action_intent_id": pending.action_intent_id,
                    "idempotency_key": pending.idempotency_key,
                    "attempts": pending.attempts,
                    "last_http_status": exc.status_code,
                },
            )
            await session.commit()
            return WriteResult(
                action_intent_id=pending.action_intent_id,
                idempotency_key=pending.idempotency_key,
                action=pending.action,
                outcome="reconciled",
                reconciled=True,
                status_code=exc.status_code,
                attempts=pending.attempts,
                response_data=shipment_data,
            )

        # Unresolved ambiguous outcome -> escalate. NEVER create a replacement action.
        pending.status = "escalated"
        detail = recon_error or "shipment_state_did_not_confirm_action"
        pending.last_error = f"{exc} | reconciliation={detail}"
        await _add_timeline(
            session,
            pending.awb,
            "tms_write_escalated",
            "system",
            {
                "action": pending.action,
                "action_intent_id": pending.action_intent_id,
                "idempotency_key": pending.idempotency_key,
                "attempts": pending.attempts,
                "last_http_status": exc.status_code,
                "reconciliation_detail": detail,
            },
        )
        await session.commit()
        return WriteResult(
            action_intent_id=pending.action_intent_id,
            idempotency_key=pending.idempotency_key,
            action=pending.action,
            outcome="escalated",
            reconciled=False,
            status_code=exc.status_code,
            attempts=pending.attempts,
            error=pending.last_error,
        )


async def _sync_shipment_after_confirmed_write(
    session: AsyncSession, pending: PendingWrite, *, reconciled: bool = False
) -> None:
    shipment = await session.get(Shipment, pending.awb)
    if shipment is None:
        return
    if reconciled:
        shipment.last_reconciled_at = utcnow()
    if pending.action == "reattempt":
        shipment.status = "reattempt_scheduled"
    elif pending.action == "address":
        shipment.status = "address_updated"
        payload = pending.payload_json or {}
        shipment.address_json = {
            "line1": payload.get("line1", ""),
            "landmark": payload.get("landmark", ""),
            "city": payload.get("city", ""),
            "pincode": payload.get("pincode", ""),
        }
    elif pending.action == "payment_mode":
        shipment.payment_mode = "PREPAID"
        shipment.status = "prepaid_requested"
    elif pending.action == "rto":
        shipment.status = "rto_confirmed"
    elif pending.action == "opt_out":
        shipment.opted_out = True
        shipment.status = "opted_out"
