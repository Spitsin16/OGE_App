from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class AttemptMode(StrEnum):
    free_practice = "free_practice"
    daily = "daily"
    audit = "audit"
    mock_exam = "mock_exam"
    training = "training"


class TaskAttempt(Base):
    __tablename__ = "task_attempts"

    __table_args__ = (
        UniqueConstraint("training_item_id", name="uq_task_attempts_training_item_id"),
        UniqueConstraint("daily_plan_task_id", name="uq_task_attempts_daily_plan_task"),
        CheckConstraint(
            "active_seconds IS NULL OR active_seconds BETWEEN 1 AND 10800",
            name="ck_task_attempts_active_seconds",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id"),
        nullable=False,
    )

    task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("tasks.id"),
        nullable=False,
    )

    mode: Mapped[AttemptMode] = mapped_column(
        Enum(
            AttemptMode,
            name="attempt_mode",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    )

    training_item_id: Mapped[int | None] = mapped_column(
    BigInteger,
    ForeignKey("training_items.id"),
    nullable=True,
    )

    daily_plan_task_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("daily_plan_tasks.id", ondelete="SET NULL", use_alter=True, name="fk_task_attempts_daily_plan_task"),
    )

    active_seconds: Mapped[int | None] = mapped_column(Integer)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

class ExamTaskResult(Base):
    __tablename__ = "exam_task_results"

    __table_args__ = (
        UniqueConstraint("attempt_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    attempt_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("task_attempts.id"),
        nullable=False,
    )

    exam_task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("exam_tasks.id"),
        nullable=False,
    )

    score: Mapped[int | None] = mapped_column(
        SmallInteger,
        nullable=True,
    )

    max_score: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

class TaskItemAnswer(Base):
    __tablename__ = "task_item_answers"

    __table_args__ = (
        UniqueConstraint("exam_task_result_id", "task_item_id"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    exam_task_result_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("exam_task_results.id"),
        nullable=False,
    )

    task_item_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("tasks_items.id"),
        nullable=False,
    )

    answer: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    is_correct: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
    )

class LetterEvaluation(Base):
    __tablename__ = "letter_evaluations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    exam_task_result_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exam_task_results.id"), unique=True, nullable=False
    )
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scoring_basis: Mapped[str | None] = mapped_column(String(24))
    k1: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    k2: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    k3: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    k4: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    feedback: Mapped[list[str]] = mapped_column(JSON, nullable=False)
