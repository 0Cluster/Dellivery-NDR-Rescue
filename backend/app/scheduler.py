from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion import is_customer_opted_out
from app.models import Conversation, Message, Shipment, TimelineEvent, utcnow
from app.templates import render_msg

logger = logging.getLogger(__name__)

_ACTIVE_STATES = ("open", "collecting_address", "confirming")


async def send_due_reminders(
    session: AsyncSession,
    *,
    reminder_delay_seconds: int,
    now: datetime | None = None,
) -> list[str]:
    """Send EXACTLY 1 reminder to silent active conversations, skipping opt-outs/takeovers."""
    current = now or utcnow()
    cutoff = current - timedelta(seconds=reminder_delay_seconds)

    rows = (
        await session.execute(
            select(Conversation).where(
                Conversation.state.in_(_ACTIVE_STATES),
                Conversation.reminder_sent_at.is_(None),
                Conversation.human_takeover.is_(False),
                Conversation.updated_at <= cutoff,
            )
        )
    ).scalars().all()

    sent_ids: list[str] = []
    for conv in rows:
        shipment = await session.get(Shipment, conv.awb)
        if shipment is None:
            continue

        # Atomic re-check of opt-out & human takeover immediately before sending reminder.
        if shipment.opted_out or await is_customer_opted_out(
            session, conv.phone_hmac or shipment.phone_hmac
        ):
            conv.state = "opted_out"
            conv.outcome = "opt_out"
            continue

        fresh_takeover = (
            await session.execute(
                select(Conversation.human_takeover).where(Conversation.id == conv.id)
            )
        ).scalar_one_or_none()
        if fresh_takeover:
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
        conv.reminder_sent_at = current
        session.add(
            TimelineEvent(
                awb=shipment.awb,
                event_type="reminder_sent",
                actor="scheduler",
                metadata_json={"conversation_id": conv.id, "reminder_number": 1},
            )
        )
        sent_ids.append(conv.id)

    if sent_ids or rows:
        await session.commit()
    return sent_ids


async def escalate_unanswered_conversations(
    session: AsyncSession,
    *,
    escalation_after_reminder_seconds: int,
    now: datetime | None = None,
) -> list[str]:
    """Escalate conversations that remained silent after their single reminder."""
    current = now or utcnow()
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
