"""Spoken conversations with Eulio: time and cost per conversation, never what was said."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0011_voice_talks"
down_revision = "0010_speech"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "voice_talks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reserved_seconds", sa.Integer(), nullable=False),
        sa.Column("used_seconds", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost", sa.Numeric(12, 6), nullable=True),
        sa.Column("model", sa.String(length=100), nullable=False),
    )
    op.create_index("ix_voice_talks_account_created", "voice_talks", ["account_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_voice_talks_account_created", table_name="voice_talks")
    op.drop_table("voice_talks")
