"""Coordinate concurrent interview and monologue processing."""

import sqlalchemy as sa

from alembic import op

revision = "fad1da23fe89"
down_revision = "d9c73d3021af"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "oral_assessments",
        sa.Column("processing_started_at", sa.DateTime(timezone=True)),
    )


def downgrade() -> None:
    op.drop_column("oral_assessments", "processing_started_at")
