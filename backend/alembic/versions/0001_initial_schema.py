"""Initial schema for Dellivery NDR Rescue.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-21
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_opt_outs",
        sa.Column("phone_hmac", sa.String(64), primary_key=True),
        sa.Column("source_awb", sa.String(64), nullable=True),
        sa.Column("reason", sa.String(255), nullable=False, server_default="customer_stop"),
        sa.Column("tms_opt_out_synced", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("opted_out_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "shipments",
        sa.Column("awb", sa.String(64), primary_key=True),
        sa.Column("ndr_id", sa.String(64), nullable=False, unique=True),
        sa.Column("brand", sa.String(128), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("courier_remark", sa.Text(), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payment_mode", sa.String(32), nullable=False, server_default="COD"),
        sa.Column("cod_amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("customer_name", sa.String(255), nullable=True),
        sa.Column("customer_phone_enc", sa.Text(), nullable=True),
        sa.Column("phone_hmac", sa.String(64), nullable=True),
        sa.Column("preferred_language", sa.String(16), nullable=True),
        sa.Column("address_json", sa.JSON(), nullable=False),
        sa.Column("items_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(64), nullable=False, server_default="open"),
        sa.Column("opted_out", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("tms_tenant_ref", sa.String(64), nullable=True),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    for col in ("ndr_id", "brand", "reason_code", "phone_hmac", "status", "opted_out", "tms_tenant_ref"):
        op.create_index(f"ix_shipments_{col}", "shipments", [col])

    op.create_table(
        "conversations",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("awb", sa.String(64), sa.ForeignKey("shipments.awb"), nullable=False),
        sa.Column("phone_hmac", sa.String(64), nullable=True),
        sa.Column("channel", sa.String(32), nullable=False, server_default="web_chat"),
        sa.Column("tms_api_key_enc", sa.Text(), nullable=True),
        sa.Column("state", sa.String(64), nullable=False, server_default="open"),
        sa.Column("language", sa.String(16), nullable=False, server_default="en"),
        sa.Column("collected_json", sa.JSON(), nullable=False),
        sa.Column("reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("human_takeover", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("outcome", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    for col in ("awb", "phone_hmac", "state", "human_takeover", "outcome"):
        op.create_index(f"ix_conversations_{col}", "conversations", [col])

    op.create_table(
        "messages",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("conversation_id", sa.String(64), sa.ForeignKey("conversations.id"), nullable=False),
        sa.Column("sender", sa.String(32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("masked_text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_messages_conversation_id", "messages", ["conversation_id"])

    op.create_table(
        "timeline_events",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("awb", sa.String(64), sa.ForeignKey("shipments.awb"), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("actor", sa.String(64), nullable=False, server_default="system"),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_timeline_events_awb", "timeline_events", ["awb"])
    op.create_index("ix_timeline_events_event_type", "timeline_events", ["event_type"])
    op.create_index("ix_timeline_awb_created", "timeline_events", ["awb", "created_at"])

    op.create_table(
        "pending_writes",
        sa.Column("action_intent_id", sa.String(64), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("awb", sa.String(64), sa.ForeignKey("shipments.awb"), nullable=False),
        sa.Column("ndr_id", sa.String(64), nullable=False),
        sa.Column("conversation_id", sa.String(64), nullable=True),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("response_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    for col in ("idempotency_key", "awb", "ndr_id", "conversation_id", "status"):
        op.create_index(f"ix_pending_writes_{col}", "pending_writes", [col])
    op.create_index("ix_pending_writes_awb_status", "pending_writes", ["awb", "status"])

    op.create_table(
        "brand_configs",
        sa.Column("brand", sa.String(128), primary_key=True),
        sa.Column("tone", sa.String(64), nullable=False, server_default="warm_professional"),
        sa.Column("allowed_actions_json", sa.JSON(), nullable=False),
        sa.Column("languages_json", sa.JSON(), nullable=False),
        sa.Column("escalation_note", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "usage_logs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("conversation_id", sa.String(64), nullable=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_inr", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_usage_logs_conversation_id", "usage_logs", ["conversation_id"])

    op.create_table(
        "voice_calls",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("awb", sa.String(64), sa.ForeignKey("shipments.awb"), nullable=False),
        sa.Column("conversation_id", sa.String(64), nullable=True),
        sa.Column("provider_call_id", sa.String(128), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("outcome", sa.String(64), nullable=True),
        sa.Column("duration_sec", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_inr", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_voice_calls_awb", "voice_calls", ["awb"])
    op.create_index("ix_voice_calls_conversation_id", "voice_calls", ["conversation_id"])


def downgrade() -> None:
    op.drop_table("voice_calls")
    op.drop_table("usage_logs")
    op.drop_table("brand_configs")
    op.drop_table("pending_writes")
    op.drop_table("timeline_events")
    op.drop_table("messages")
    op.drop_table("conversations")
    op.drop_table("shipments")
    op.drop_table("customer_opt_outs")
