from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, SmallInteger, String, func, UniqueConstraint, CheckConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base

class Audit(Base):
    __tablename__ = "audits"

    __table_args__ = (
        CheckConstraint(
            "status IN ('in_progress', 'waiting_for_answer', 'completed')",
            name="ck_audits_status",
        ),
        UniqueConstraint(
            "user_id",
            name="uq_audits_user_id",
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

    set_number: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="in_progress",
    )

    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    ends_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

class AuditItem(Base):
    __tablename__ = "audit_items"

    __table_args__ = (
        UniqueConstraint(
            "audit_id",
            "suggested_exam_task_id",
            name="uq_audit_item_suggested_task",
        ),
        UniqueConstraint(
            "attempt_id",
            name="uq_audit_item_attempt",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    audit_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("audits.id"),
        nullable=False,
    )

    exam_part: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    exam_number: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

    suggested_exam_task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("exam_tasks.id"),
        nullable=False,
    )

    attempt_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("task_attempts.id"),
        nullable=True,
    )

class AuditSet(Base):
    __tablename__ = "audit_sets"

    id: Mapped[int] = mapped_column(
        SmallInteger,
        primary_key=True,
        autoincrement=False,
    )

    name: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

class AuditSetItem(Base):
    __tablename__ = "audit_set_items"

    __table_args__ = (
        UniqueConstraint(
            "audit_set_id",
            "exam_task_id",
            name="uq_audit_set_item_exam_task",
        ),
        UniqueConstraint(
            "audit_set_id",
            "position",
            name="uq_audit_set_item_position",
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    audit_set_id: Mapped[int] = mapped_column(
        SmallInteger,
        ForeignKey("audit_sets.id"),
        nullable=False,
    )

    exam_task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("exam_tasks.id"),
        nullable=False,
    )

    position: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

class AuditAiCheck(Base):
    __tablename__ = "audit_ai_checks"
    __table_args__ = (
        UniqueConstraint("audit_id", "exam_part", "exam_number", name="uq_audit_ai_checks_slot"),
        CheckConstraint("status IN ('pending', 'used')", name="ck_audit_ai_checks_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    audit_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("audits.id"), nullable=False)
    exam_part: Mapped[str] = mapped_column(String(20), nullable=False)
    exam_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
