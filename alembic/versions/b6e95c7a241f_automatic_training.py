"""Persist automatic training estimates and prevent concurrent duplicates."""

import sqlalchemy as sa

from alembic import op

revision = "b6e95c7a241f"
down_revision = "fad1da23fe89"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("trainings", sa.Column("estimated_minutes", sa.SmallInteger()))
    op.create_check_constraint(
        "ck_training_estimated_minutes",
        "trainings",
        "estimated_minutes IS NULL OR (selection_mode = 'automatic' "
        "AND planned_minutes IS NOT NULL AND estimated_minutes BETWEEN 1 AND planned_minutes)",
    )
    op.create_index(
        "uq_training_active_automatic_user",
        "trainings",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("selection_mode = 'automatic' AND completed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_training_active_automatic_user", table_name="trainings")
    op.drop_constraint("ck_training_estimated_minutes", "trainings", type_="check")
    op.drop_column("trainings", "estimated_minutes")
