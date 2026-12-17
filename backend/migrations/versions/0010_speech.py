"""Read-aloud voices: shared audio cache and character counters."""

from alembic import op
import sqlalchemy as sa


revision = "0010_speech"
down_revision = "0009_saved_terms"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "speech_clips",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("audio", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_speech_clips_created_at", "speech_clips", ["created_at"])
    op.create_table(
        "speech_usage",
        sa.Column("subject", sa.String(length=36), primary_key=True),
        sa.Column("period", sa.String(length=10), primary_key=True),
        sa.Column("characters", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("speech_usage")
    op.drop_index("ix_speech_clips_created_at", table_name="speech_clips")
    op.drop_table("speech_clips")
