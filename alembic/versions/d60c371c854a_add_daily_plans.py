"""Persist started daily plans and link their graded attempts."""

import sqlalchemy as sa

from alembic import op

revision = "d60c371c854a"
down_revision = "c241b5e3a8df"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "daily_plans",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("study_date", sa.Date(), nullable=False),
        sa.Column("budget_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "study_date", name="uq_daily_plans_user_date"),
        sa.CheckConstraint(
            "budget_minutes IN (15, 30, 60)", name="ck_daily_plans_budget"
        ),
    )
    op.create_table(
        "daily_plan_steps",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "daily_plan_id",
            sa.BigInteger(),
            sa.ForeignKey("daily_plans.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("minutes", sa.SmallInteger(), nullable=False),
        sa.Column("lesson", sa.JSON(none_as_null=True)),
        sa.Column(
            "source_attempt_id",
            sa.BigInteger(),
            sa.ForeignKey("task_attempts.id", ondelete="SET NULL"),
        ),
        sa.Column("error_positions", sa.JSON(none_as_null=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "daily_plan_id", "position", name="uq_daily_plan_steps_position"
        ),
        sa.CheckConstraint(
            "kind IN ('theory', 'practice', 'work_on_errors', 'review')",
            name="ck_daily_plan_steps_kind",
        ),
    )
    op.create_table(
        "daily_plan_tasks",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "step_id",
            sa.BigInteger(),
            sa.ForeignKey("daily_plan_steps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "exam_task_id",
            sa.BigInteger(),
            sa.ForeignKey("exam_tasks.id"),
            nullable=False,
        ),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.UniqueConstraint("step_id", "position", name="uq_daily_plan_tasks_position"),
        sa.UniqueConstraint(
            "step_id", "exam_task_id", name="uq_daily_plan_tasks_exam_task"
        ),
    )
    op.add_column("task_attempts", sa.Column("daily_plan_task_id", sa.BigInteger()))
    op.create_foreign_key(
        "fk_task_attempts_daily_plan_task",
        "task_attempts",
        "daily_plan_tasks",
        ["daily_plan_task_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_task_attempts_daily_plan_task", "task_attempts", ["daily_plan_task_id"]
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_task_attempts_daily_plan_task", "task_attempts", type_="unique"
    )
    op.drop_constraint(
        "fk_task_attempts_daily_plan_task", "task_attempts", type_="foreignkey"
    )
    op.drop_column("task_attempts", "daily_plan_task_id")
    op.drop_table("daily_plan_tasks")
    op.drop_table("daily_plan_steps")
    op.drop_table("daily_plans")
