from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    SmallInteger,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class DailyPlan(Base):
    __tablename__ = "daily_plans"
    __table_args__ = (
        UniqueConstraint("user_id", "study_date", name="uq_daily_plans_user_date"),
        CheckConstraint("budget_minutes IN (15, 30, 60)", name="ck_daily_plans_budget"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE")
    )
    study_date: Mapped[date] = mapped_column(Date)
    budget_minutes: Mapped[int] = mapped_column(SmallInteger)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DailyPlanStep(Base):
    __tablename__ = "daily_plan_steps"
    __table_args__ = (
        UniqueConstraint(
            "daily_plan_id", "position", name="uq_daily_plan_steps_position"
        ),
        CheckConstraint(
            "kind IN ('theory', 'practice', 'work_on_errors', 'review')",
            name="ck_daily_plan_steps_kind",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    daily_plan_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("daily_plans.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(SmallInteger)
    kind: Mapped[str] = mapped_column(String(20))
    minutes: Mapped[int] = mapped_column(SmallInteger)
    lesson: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    source_attempt_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("task_attempts.id", ondelete="SET NULL")
    )
    error_positions: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DailyPlanTask(Base):
    __tablename__ = "daily_plan_tasks"
    __table_args__ = (
        UniqueConstraint("step_id", "position", name="uq_daily_plan_tasks_position"),
        UniqueConstraint(
            "step_id", "exam_task_id", name="uq_daily_plan_tasks_exam_task"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    step_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("daily_plan_steps.id", ondelete="CASCADE")
    )
    exam_task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("exam_tasks.id"))
    position: Mapped[int] = mapped_column(SmallInteger)
