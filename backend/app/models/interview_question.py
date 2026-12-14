from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    SmallInteger,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class InterviewQuestion(Base):
    __tablename__ = "interview_questions"
    __table_args__ = (
        UniqueConstraint(
            "exam_task_id", "position", name="uq_interview_question_position"
        ),
        CheckConstraint(
            "position BETWEEN 1 AND 6", name="ck_interview_question_position"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    exam_task_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exam_tasks.id"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    source_info: Mapped[dict] = mapped_column(JSON, nullable=False)
