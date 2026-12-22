"""Phase 4 remediation fields: outreach markers, last_customer_message_at, and indexes.

Revision ID: 0003_remediation_fields
Revises: 0002_voice_fallback
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0003_remediation_fields"
down_revision: str | None = "0002_voice_fallback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "shipments",
        sa.Column(
            "outreach_status",
            sa.String(32),
            nullable=False,
            server_default="pending",
        ),
    )
    op.add_column(
        "shipments",
        sa.Column("first_opener_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "conversations",
        sa.Column("last_customer_message_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Backfill ONLY from real recorded events; unknown timestamps stay NULL.
    op.execute(
        "UPDATE shipments SET outreach_status = 'suppressed' WHERE opted_out = true"
    )
    op.execute(
        "UPDATE shipments SET outreach_status = 'sent', "
        "first_opener_at = ("
        "  SELECT MIN(created_at) FROM timeline_events "
        "  WHERE timeline_events.awb = shipments.awb AND event_type = 'opener_sent'"
        ") "
        "WHERE outreach_status = 'pending' AND EXISTS ("
        "  SELECT 1 FROM timeline_events "
        "  WHERE timeline_events.awb = shipments.awb AND event_type = 'opener_sent'"
        ")"
    )
    op.execute(
        "UPDATE conversations SET last_customer_message_at = ("
        "  SELECT MAX(created_at) FROM messages "
        "  WHERE messages.conversation_id = conversations.id AND sender = 'customer'"
        ")"
    )

    op.create_index("ix_shipments_outreach_status", "shipments", ["outreach_status"])
    op.create_index(
        "ix_conversations_last_customer_message_at",
        "conversations",
        ["last_customer_message_at"],
    )
    op.create_index("ix_conversations_awb_updated", "conversations", ["awb", "updated_at"])
    op.create_index("ix_messages_conv_created", "messages", ["conversation_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_messages_conv_created", table_name="messages")
    op.drop_index("ix_conversations_awb_updated", table_name="conversations")
    op.drop_index("ix_conversations_last_customer_message_at", table_name="conversations")
    op.drop_index("ix_shipments_outreach_status", table_name="shipments")
    op.drop_column("conversations", "last_customer_message_at")
    op.drop_column("shipments", "first_opener_at")
    op.drop_column("shipments", "outreach_status")
