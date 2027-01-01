from calendar import monthrange
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.audit import Audit
from backend.app.models.subscription import Subscription
from backend.app.models.user import User
from backend.app.service.audit_lifecycle import (
    advance_audit,
    complete_audit,
    count_completed_positions,
)


def _utc_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    return now.astimezone(UTC)


def _next_month(start: datetime, anchor_day: int) -> datetime:
    # Preserve the original billing day across February and other short months.
    year = start.year + (1 if start.month == 12 else 0)
    month = start.month % 12 + 1
    day = min(anchor_day, monthrange(year, month)[1])
    return start.replace(year=year, month=month, day=day)


class SubscriptionService:
    """Apply trusted monthly payment confirmations and revocations."""

    def __init__(self, db: AsyncSession):
        self.db = db

    async def _lock_user(self, user_id: int, payment_id: str) -> None:
        if (
            not isinstance(payment_id, str)
            or not payment_id.strip()
            or len(payment_id) > 255
        ):
            raise ValueError("Invalid payment ID")
        # Serialize first purchases and renewals even before any period exists.
        user = await self.db.scalar(
            select(User.id).where(User.id == user_id).with_for_update()
        )
        if user is None:
            raise LookupError("User not found")

    async def activate_month(
        self, user_id: int, payment_id: str, *, now: datetime | None = None
    ) -> Subscription:
        """Grant one calendar month or return the original period on replay."""
        try:
            await self._lock_user(user_id, payment_id)
            audit = await self.db.scalar(
                select(Audit)
                .where(Audit.user_id == user_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            confirmed_at = _utc_now(now)
            last = (
                await self.db.execute(
                    select(Subscription.ends_at, Subscription.anchor_day)
                    .where(
                        Subscription.user_id == user_id,
                        Subscription.revoked_at.is_(None),
                        Subscription.ends_at >= confirmed_at,
                    )
                    .order_by(Subscription.ends_at.desc())
                    .limit(1)
                )
            ).one_or_none()
            start = last.ends_at if last else confirmed_at
            anchor_day = last.anchor_day if last else confirmed_at.day

            # Two accounts can race for the same payment despite their user locks.
            period = await self.db.scalar(
                insert(Subscription)
                .values(
                    user_id=user_id,
                    payment_id=payment_id,
                    starts_at=start,
                    ends_at=_next_month(start, anchor_day),
                    anchor_day=anchor_day,
                )
                .on_conflict_do_nothing(constraint="uq_subscriptions_payment_id")
                .returning(Subscription)
            )
            if period is None:
                period = await self.db.scalar(
                    select(Subscription)
                    .where(Subscription.payment_id == payment_id)
                    .execution_options(populate_existing=True)
                )
                if period.user_id != user_id:
                    raise ValueError("Payment already belongs to another user")
            elif audit is not None and audit.status != "completed":
                if confirmed_at >= audit.ends_at:
                    completed = await count_completed_positions(self.db, audit.id)
                    advance_audit(audit, completed, now=confirmed_at)
                if audit.status != "completed":
                    complete_audit(audit, at=confirmed_at)

            await self.db.commit()
            return period
        except Exception:
            await self.db.rollback()
            raise

    async def revoke(
        self, user_id: int, payment_id: str, *, now: datetime | None = None
    ) -> Subscription:
        """Revoke just this payment without moving later periods or reopening an audit."""
        try:
            await self._lock_user(user_id, payment_id)
            period = await self.db.scalar(
                select(Subscription)
                .where(
                    Subscription.user_id == user_id,
                    Subscription.payment_id == payment_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if period is None:
                raise LookupError("Subscription not found")
            if period.revoked_at is None:
                period.revoked_at = _utc_now(now)
            await self.db.commit()
            return period
        except Exception:
            await self.db.rollback()
            raise
