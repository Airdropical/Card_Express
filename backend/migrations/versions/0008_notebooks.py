"""Notebooks in Notizen: note_folders.kind ("notebook" or empty)."""

from alembic import op
import sqlalchemy as sa


revision = "0008_notebooks"
down_revision = "0007_note_subfolders"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("note_folders", sa.Column("kind", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("note_folders", "kind")
