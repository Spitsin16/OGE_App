from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class SpeechRecognitionJob(Base):
    __tablename__ = "speech_recognition_jobs"
    __table_args__ = (
        CheckConstraint(
            "active_seconds IS NULL OR active_seconds BETWEEN 1 AND 10800",
            name="ck_speech_recognition_jobs_active_seconds",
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
    scoring_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ai_check_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("ai_check_reservations.id", ondelete="SET NULL")
    )
    training_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("training_items.id")
    )
    operation_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    active_seconds: Mapped[int | None] = mapped_column(Integer)
    reference_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    transcript: Mapped[str | None] = mapped_column(Text)
    differences: Mapped[list[dict] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
