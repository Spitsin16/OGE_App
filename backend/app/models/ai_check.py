from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class AiCheckReservation(Base):
    """One pending or consumed check in its original trial or paid month."""

    __tablename__ = "ai_check_reservations"
    __table_args__ = (
        UniqueConstraint(
            "audit_id", "exam_part", "exam_number", name="uq_audit_ai_checks_slot"
        ),
        UniqueConstraint("training_item_id", name="uq_ai_check_training_item"),
        CheckConstraint(
            "status IN ('pending', 'used')", name="ck_audit_ai_checks_status"
        ),
        CheckConstraint(
            "(audit_id IS NULL) <> (subscription_id IS NULL)", name="ck_ai_check_period"
        ),
        CheckConstraint(
            "(exam_part = 'written' AND exam_number = 35) OR "
            "(exam_part = 'oral' AND exam_number BETWEEN 1 AND 3)",
            name="ck_ai_check_format",
        ),
        Index("ix_ai_check_subscription", "subscription_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    audit_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("audits.id"))
    subscription_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("subscriptions.id")
    )
    training_item_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("training_items.id", ondelete="SET NULL")
    )
    exam_part: Mapped[str] = mapped_column(String(20))
    exam_number: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
