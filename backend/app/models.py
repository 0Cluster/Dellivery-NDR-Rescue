from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


class CustomerOptOut(Base):
    """Permanent customer-level STOP opt-out keyed by HMAC-SHA256 of normalized phone."""

    __tablename__ = "customer_opt_outs"

    phone_hmac: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_awb: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(String(255), default="customer_stop")
    tms_opt_out_synced: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    opted_out_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Shipment(Base):
    __tablename__ = "shipments"

    awb: Mapped[str] = mapped_column(String(64), primary_key=True)
    ndr_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    brand: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    courier_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt_no: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    payment_mode: Mapped[str] = mapped_column(String(32), default="COD", nullable=False)
    cod_amount: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_phone_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)

    address_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    items_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)

    status: Mapped[str] = mapped_column(String(64), default="open", nullable=False, index=True)
    opted_out: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    outreach_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False, index=True
    )  # pending | sent | suppressed | skipped_eval
    first_opener_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tms_tenant_ref: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    last_reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    conversations: Mapped[list[Conversation]] = relationship(back_populates="shipment")
    timeline_events: Mapped[list[TimelineEvent]] = relationship(back_populates="shipment")


class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    awb: Mapped[str] = mapped_column(ForeignKey("shipments.awb"), nullable=False, index=True)
    phone_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    channel: Mapped[str] = mapped_column(String(32), default="web_chat", nullable=False)
    tms_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)

    state: Mapped[str] = mapped_column(String(64), default="open", nullable=False, index=True)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    collected_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    reminder_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_customer_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    human_takeover: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    shipment: Mapped[Shipment] = relationship(back_populates="conversations")
    messages: Mapped[list[Message]] = relationship(back_populates="conversation")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id"), nullable=False, index=True
    )
    sender: Mapped[str] = mapped_column(String(32), nullable=False)  # agent | customer | ops | system
    text: Mapped[str] = mapped_column(Text, nullable=False)
    masked_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TimelineEvent(Base):
    __tablename__ = "timeline_events"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    awb: Mapped[str] = mapped_column(ForeignKey("shipments.awb"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(64), default="system", nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    shipment: Mapped[Shipment] = relationship(back_populates="timeline_events")


class PendingWrite(Base):
    """Durable write intent for idempotent TMS writes and mandatory reconciliation.

    Each confirmed logical operation receives a unique ``action_intent_id`` UUID.
    ``idempotency_key`` is derived from ``action_intent_id`` and reused across every
    retry. A new key is minted only for a genuinely new confirmed action.
    """

    __tablename__ = "pending_writes"

    action_intent_id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    awb: Mapped[str] = mapped_column(ForeignKey("shipments.awb"), nullable=False, index=True)
    ndr_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)

    action: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False, index=True
    )  # pending | succeeded | reconciled | failed_non_retryable | escalated

    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class BrandConfig(Base):
    """Per-brand configuration (populated & enforced in Track B — G2)."""

    __tablename__ = "brand_configs"

    brand: Mapped[str] = mapped_column(String(128), primary_key=True)
    tone: Mapped[str] = mapped_column(String(64), default="warm_professional", nullable=False)
    allowed_actions_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    languages_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    escalation_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class UsageLog(Base):
    """Token & cost ledger for honest pilot cost reporting (Track B — G1)."""

    __tablename__ = "usage_logs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class VoiceCall(Base):
    """Outbound voice fallback records (Track C — Bonus 3)."""

    __tablename__ = "voice_calls"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_uuid)
    action_intent_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    awb: Mapped[str] = mapped_column(ForeignKey("shipments.awb"), nullable=False, unique=True, index=True)
    conversation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(32), default="mock", nullable=False)
    provider_call_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(64), nullable=True)
    language: Mapped[str] = mapped_column(String(16), default="en", nullable=False)
    script_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_sec: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_inr: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    outcome_write_intent_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


Index("ix_voice_calls_awb_status", VoiceCall.awb, VoiceCall.status)


Index("ix_pending_writes_awb_status", PendingWrite.awb, PendingWrite.status)
Index("ix_timeline_awb_created", TimelineEvent.awb, TimelineEvent.created_at)
Index("ix_conversations_awb_updated", Conversation.awb, Conversation.updated_at)
Index("ix_messages_conv_created", Message.conversation_id, Message.created_at)
