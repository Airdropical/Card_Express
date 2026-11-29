"""Subfolders in Notizen (subject → topic): note_folders.parent_id."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0007_note_subfolders"
down_revision = "0006_notes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("note_folders", sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True))


def downgrade() -> None:
    op.drop_column("note_folders", "parent_id")
