"""Store student-reported active time for one exam task."""

import sqlalchemy as sa

from alembic import op

revision = "c84552bf90ae"
down_revision = "9aeffa2da13c"
branch_labels = None
depends_on = None

TABLES = ("task_attempts", "speech_recognition_jobs", "oral_assessments")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("active_seconds", sa.Integer(), nullable=True))
        op.create_check_constraint(
            f"ck_{table}_active_seconds",
            table,
            "active_seconds IS NULL OR active_seconds BETWEEN 1 AND 10800",
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_constraint(f"ck_{table}_active_seconds", table, type_="check")
        op.drop_column(table, "active_seconds")
