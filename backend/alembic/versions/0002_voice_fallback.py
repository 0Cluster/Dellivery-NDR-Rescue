"""Track C Bonus 3 voice fallback fields.

Revision ID: 0002_voice_fallback
Revises: 0001_initial_schema
Create Date: 2026-12-22
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0002_voice_fallback"
down_revision: str | None = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("voice_calls", sa.Column("action_intent_id", sa.String(64), nullable=True))
    op.add_column("voice_calls", sa.Column("idempotency_key", sa.String(128), nullable=True))
    op.add_column(
        "voice_calls",
        sa.Column("provider", sa.String(32), nullable=False, server_default="mock"),
    )
    op.add_column(
        "voice_calls",
        sa.Column("language", sa.String(16), nullable=False, server_default="en"),
    )
    op.add_column("voice_calls", sa.Column("script_text", sa.Text(), nullable=True))
    op.add_column("voice_calls", sa.Column("summary", sa.Text(), nullable=True))
    op.add_column(
        "voice_calls",
        sa.Column("outcome_write_intent_id", sa.String(64), nullable=True),
    )
    op.add_column(
        "voice_calls",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Backfill any pre-existing rows (normally empty, but migration-safe).
    op.execute("UPDATE voice_calls SET action_intent_id = id WHERE action_intent_id IS NULL")
    op.execute(
        "UPDATE voice_calls SET idempotency_key = 'voice-' || id "
        "WHERE idempotency_key IS NULL"
    )
    op.execute("UPDATE voice_calls SET updated_at = created_at WHERE updated_at IS NULL")

    op.alter_column("voice_calls", "action_intent_id", nullable=False)
    op.alter_column("voice_calls", "idempotency_key", nullable=False)
    op.alter_column("voice_calls", "updated_at", nullable=False)

    op.create_index(
        "ix_voice_calls_action_intent_id",
        "voice_calls",
        ["action_intent_id"],
        unique=True,
    )
    op.create_index(
        "ix_voice_calls_idempotency_key",
        "voice_calls",
        ["idempotency_key"],
        unique=True,
    )
    # 0001 created a non-unique ix_voice_calls_awb; enforce one voice call per NDR.
    op.drop_index("ix_voice_calls_awb", table_name="voice_calls")
    op.create_index("ix_voice_calls_awb", "voice_calls", ["awb"], unique=True)
    op.create_index("ix_voice_calls_provider_call_id", "voice_calls", ["provider_call_id"])
    op.create_index("ix_voice_calls_awb_status", "voice_calls", ["awb", "status"])


def downgrade() -> None:
    op.drop_index("ix_voice_calls_awb_status", table_name="voice_calls")
    op.drop_index("ix_voice_calls_provider_call_id", table_name="voice_calls")
    op.drop_index("ix_voice_calls_awb", table_name="voice_calls")
    op.create_index("ix_voice_calls_awb", "voice_calls", ["awb"])
    op.drop_index("ix_voice_calls_idempotency_key", table_name="voice_calls")
    op.drop_index("ix_voice_calls_action_intent_id", table_name="voice_calls")
    op.drop_column("voice_calls", "updated_at")
    op.drop_column("voice_calls", "outcome_write_intent_id")
    op.drop_column("voice_calls", "summary")
    op.drop_column("voice_calls", "script_text")
    op.drop_column("voice_calls", "language")
    op.drop_column("voice_calls", "provider")
    op.drop_column("voice_calls", "idempotency_key")
    op.drop_column("voice_calls", "action_intent_id")
