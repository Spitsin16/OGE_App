from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class OralAssessment(Base):
    __tablename__ = "oral_assessments"
    __table_args__ = (
        CheckConstraint(
            "active_seconds IS NULL OR active_seconds BETWEEN 1 AND 10800",
            name="ck_oral_assessments_active_seconds",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=False
    )
    task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("tasks.id"), nullable=False
    )
    exam_task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exam_tasks.id"), nullable=False
    )
    exam_task_result_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exam_task_results.id"), unique=True
    )
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scoring_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ai_check_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ai_check_reservations.id", ondelete="SET NULL")
    )
    training_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("training_items.id")
    )
    exam_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    active_seconds: Mapped[int | None] = mapped_column(Integer)
    task_text: Mapped[str] = mapped_column(Text, nullable=False)
    operation_ids: Mapped[list[str | None]] = mapped_column(JSON, nullable=False)
    reference_operation_id: Mapped[str | None] = mapped_column(String(128))
    questions_snapshot: Mapped[list[dict] | None] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    evaluation: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
