"""Store measured duration for task materials."""

import sqlalchemy as sa

from alembic import op

revision = "c241b5e3a8df"
down_revision = "e83db716ac42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "task_materials", sa.Column("duration_seconds", sa.Integer(), nullable=True)
    )
    op.create_check_constraint(
        "ck_task_materials_positive_duration", "task_materials", "duration_seconds > 0"
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_task_materials_positive_duration", "task_materials", type_="check"
    )
    op.drop_column("task_materials", "duration_seconds")
