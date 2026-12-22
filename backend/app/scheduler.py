from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion import is_customer_opted_out
from app.models import Conversation, Message, Shipment, TimelineEvent, utcnow
from app.orchestrator import get_or_create_conversation
from app.security import CryptoBox
from app.templates import render_msg

logger = logging.getLogger(__name__)

_ACTIVE_STATES = ("open", "collecting_address", "confirming")


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def send_pending_openers(
    session: AsyncSession,
    *,
    tms_api_key: str | None = None,
    crypto: CryptoBox | None = None,
    limit: int = 50,
) -> list[str]:
    """Proactively create one conversation + opener for eligible pending NDR shipments.

    Skips eval-only shipments (``skipped_eval``) and permanently opted-out customers.
    """
    rows = (
        await session.execute(
            select(Shipment)
            .where(
                Shipment.outreach_status == "pending",
                Shipment.status == "open",
            )
            .order_by(Shipment.created_at.asc(), Shipment.awb.asc())
            .limit(limit)
        )
    ).scalars().all()

    sent_awbs: list[str] = []
    for shipment in rows:
        # Atomically claim pending -> processing so concurrent workers cannot double-send.
        claim = await session.execute(
            update(Shipment)
            .where(Shipment.awb == shipment.awb, Shipment.outreach_status == "pending")
            .values(outreach_status="processing", updated_at=utcnow())
        )
        await session.commit()
        if (claim.rowcount or 0) == 0:
            continue

        fresh_shipment = await session.get(Shipment, shipment.awb)
        if fresh_shipment is None:
            continue

        if fresh_shipment.opted_out or await is_customer_opted_out(
            session, fresh_shipment.phone_hmac
        ):
            fresh_shipment.opted_out = True
            fresh_shipment.status = "opted_out"
            fresh_shipment.outreach_status = "suppressed"
            session.add(
                TimelineEvent(
                    awb=fresh_shipment.awb,
                    event_type="outreach_suppressed_opt_out",
                    actor="scheduler",
                    metadata_json={"reason": "customer_opt_out"},
                )
            )
            await session.commit()
            continue

        _, turn = await get_or_create_conversation(
            session,
            fresh_shipment,
            channel="web_chat",
            tms_api_key=tms_api_key,
            crypto=crypto,
        )
        if turn is not None and turn.messages:
            sent_awbs.append(fresh_shipment.awb)
        elif fresh_shipment.outreach_status == "processing":
            # Existing conversation found or suppressed -> ensure marker is finalized.
            fresh_shipment.outreach_status = (
                "suppressed" if (turn and turn.suppressed) else "sent"
            )
            await session.commit()

    return sent_awbs


async def _last_customer_reply_at(
    session: AsyncSession, conv: Conversation
) -> datetime | None:
    if conv.last_customer_message_at is not None:
        return _as_utc(conv.last_customer_message_at)
    latest = (
        await session.execute(
            select(Message.created_at)
            .where(
                Message.conversation_id == conv.id,
                Message.sender == "customer",
            )
            .order_by(Message.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return _as_utc(latest) if latest is not None else None


async def send_due_reminders(
    session: AsyncSession,
    *,
    reminder_delay_seconds: int,
    now: datetime | None = None,
) -> list[str]:
    """Send EXACTLY 1 reminder to silent active conversations, skipping opt-outs/takeovers.

    Uses ``last_customer_message_at`` (or ``created_at`` if the customer never replied)
    — NEVER ``updated_at`` — so ops edits or status bumps do not reset the clock.
    """
    current = _as_utc(now or utcnow())
    cutoff = current - timedelta(seconds=reminder_delay_seconds)

    rows = (
        await session.execute(
            select(Conversation).where(
                Conversation.state.in_(_ACTIVE_STATES),
                Conversation.reminder_sent_at.is_(None),
                Conversation.human_takeover.is_(False),
            )
        )
    ).scalars().all()

    sent_ids: list[str] = []
    for conv in rows:
        last_reply = await _last_customer_reply_at(session, conv)
        anchor = last_reply if last_reply is not None else _as_utc(conv.created_at)
        if anchor > cutoff:
            continue

        shipment = await session.get(Shipment, conv.awb)
        if shipment is None:
            continue

        # Atomic re-check of opt-out immediately before claiming the reminder slot.
        if shipment.opted_out or await is_customer_opted_out(
            session, conv.phone_hmac or shipment.phone_hmac
        ):
            conv.state = "opted_out"
            conv.outcome = "opt_out"
            await session.commit()
            continue

        # Atomic single-reminder claim: guarantees max 1 reminder even across racing workers.
        claim = await session.execute(
            update(Conversation)
            .where(
                Conversation.id == conv.id,
                Conversation.reminder_sent_at.is_(None),
                Conversation.human_takeover.is_(False),
                Conversation.state.in_(_ACTIVE_STATES),
            )
            .values(reminder_sent_at=current)
        )
        if (claim.rowcount or 0) == 0:
            await session.rollback()
            continue

        awb_last4 = f"...{shipment.awb[-4:]}" if len(shipment.awb) >= 4 else shipment.awb
        reminder_text = render_msg(
            conv.language, "reminder", brand=shipment.brand, awb_last4=awb_last4
        )
        session.add(
            Message(
                conversation_id=conv.id,
                sender="agent",
                text=reminder_text,
                masked_text=reminder_text,
            )
        )
        session.add(
            TimelineEvent(
                awb=shipment.awb,
                event_type="reminder_sent",
                actor="scheduler",
                metadata_json={"conversation_id": conv.id, "reminder_number": 1},
            )
        )
        await session.commit()
        sent_ids.append(conv.id)

    return sent_ids


async def escalate_unanswered_conversations(
    session: AsyncSession,
    *,
    escalation_after_reminder_seconds: int,
    now: datetime | None = None,
) -> list[str]:
    """Escalate conversations that remained silent after their single reminder.

    Never escalates when a customer reply occurred AFTER ``reminder_sent_at``.
    """
    current = _as_utc(now or utcnow())
    cutoff = current - timedelta(seconds=escalation_after_reminder_seconds)

    rows = (
        await session.execute(
            select(Conversation).where(
                Conversation.state.in_(_ACTIVE_STATES),
                Conversation.reminder_sent_at.is_not(None),
                Conversation.reminder_sent_at <= cutoff,
                Conversation.human_takeover.is_(False),
            )
        )
    ).scalars().all()

    escalated_ids: list[str] = []
    for conv in rows:
        if conv.reminder_sent_at is None:
            continue
        rem_at = _as_utc(conv.reminder_sent_at)
        last_reply = await _last_customer_reply_at(session, conv)
        if last_reply is not None and last_reply > rem_at:
            # Customer replied after reminder -> DO NOT escalate as no_reply!
            continue

        shipment = await session.get(Shipment, conv.awb)
        if shipment and (
            shipment.opted_out
            or await is_customer_opted_out(session, conv.phone_hmac or shipment.phone_hmac)
        ):
            conv.state = "opted_out"
            conv.outcome = "opt_out"
            continue

        conv.state = "escalated"
        conv.outcome = "no_reply"
        session.add(
            TimelineEvent(
                awb=conv.awb,
                event_type="escalated_no_reply",
                actor="scheduler",
                metadata_json={"conversation_id": conv.id},
            )
        )
        escalated_ids.append(conv.id)

    if escalated_ids:
        await session.commit()
    return escalated_ids
