"""Saved terms in Notizen ("Teilen → Als Begriff speichern"), grouped by book title."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0009_saved_terms"
down_revision = "0008_notebooks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "saved_terms",
        sa.Column("account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("word", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("source", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_saved_terms_account_changed", "saved_terms", ["account_id", "changed_at"])


def downgrade() -> None:
    op.drop_index("ix_saved_terms_account_changed", table_name="saved_terms")
    op.drop_table("saved_terms")
