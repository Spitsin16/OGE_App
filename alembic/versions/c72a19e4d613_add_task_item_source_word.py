"""Add source word to task items.

Revision ID: c72a19e4d613
Revises: d50d9ad31a27
"""
from alembic import op
import sqlalchemy as sa

revision = "c72a19e4d613"
down_revision = "d50d9ad31a27"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks_items", sa.Column("source_word", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks_items", "source_word")
