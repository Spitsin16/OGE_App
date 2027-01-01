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
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class Subscription(Base):
    """One confirmed month of Premium, including future and revoked periods."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("payment_id", name="uq_subscriptions_payment_id"),
        CheckConstraint("btrim(payment_id) <> ''", name="ck_subscriptions_payment_id"),
        CheckConstraint("ends_at > starts_at", name="ck_subscriptions_period"),
        CheckConstraint(
            "anchor_day BETWEEN 1 AND 31", name="ck_subscriptions_anchor_day"
        ),
        Index("ix_subscriptions_user_period", "user_id", "starts_at", "ends_at"),
        Index(
            "uq_subscriptions_user_start",
            "user_id",
            "starts_at",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    payment_id: Mapped[str] = mapped_column(String(255))
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    anchor_day: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
