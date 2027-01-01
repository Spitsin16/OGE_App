from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    AccessDeniedError,
    AiCheckLimitError,
    InvalidTaskAnswersError,
    TrainingAlreadyCompletedError,
    TrainingItemAlreadyAnsweredError,
)
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.audit import Audit
from backend.app.models.subscription import Subscription
from backend.app.models.task_attempt import TaskAttempt
from backend.app.models.training import TrainingSelectionMode
from backend.app.models.user import User
from backend.app.schemas.access import AccessMode, AccessResponse, FeatureAccess
from backend.app.service.ai_quota import FORMATS, get_quotas
from backend.app.service.audit_lifecycle import advance_audit, count_completed_positions
from backend.app.service.training_ai import lock_training_for_item


@dataclass(frozen=True)
class AccessPeriod:
    mode: AccessMode
    ends_at: datetime | None = None
    audit_id: int | None = None
    subscription_id: int | None = None

    @property
    def features(self) -> FeatureAccess:
        premium = self.mode == AccessMode.premium
        return FeatureAccess(
            daily_plan=premium,
            ai_tasks=self.mode != AccessMode.free,
            adaptive_training=premium,
            detailed_analytics=premium,
            mistake_review=premium,
            explanations=premium,
        )


class AccessService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def resolve(self, user_id: int, *, lock: bool = False) -> AccessPeriod:
        if lock:
            # Purchases, revocations and reservations serialize on the same row.
            await self.db.execute(
                select(User.id).where(User.id == user_id).with_for_update()
            )
        now = datetime.now(UTC)
        period = (
            await self.db.execute(
                select(Subscription.id, Subscription.ends_at).where(
                    Subscription.user_id == user_id,
                    Subscription.starts_at <= now,
                    Subscription.ends_at > now,
                    Subscription.revoked_at.is_(None),
                )
            )
        ).one_or_none()
        if period is not None:
            return AccessPeriod(
                AccessMode.premium, period.ends_at, subscription_id=period.id
            )

        query = (
            select(Audit)
            .where(Audit.user_id == user_id, Audit.status != "completed")
            .execution_options(populate_existing=True)
        )
        audit = await self.db.scalar(query.with_for_update() if lock else query)
        if audit is not None and audit.ends_at <= now:
            if not lock:
                # Re-read after acquiring the account lock in case of purchase.
                # The read-only bank and rejected requests won't commit later.
                period = await self.resolve(user_id, lock=True)
                await self.db.commit()
                return period
            completed = await count_completed_positions(self.db, audit.id)
            advance_audit(audit, completed, now=now)
        if audit is not None and audit.status != "completed":
            return AccessPeriod(AccessMode.audit, audit.ends_at, audit_id=audit.id)
        return AccessPeriod(AccessMode.free)

    async def require_ai_access(self, user_id: int) -> None:
        if not (await self.resolve(user_id)).features.ai_tasks:
            raise AccessDeniedError("AI tasks require an active audit or Premium")

    async def require_daily_plan(self, user_id: int, *, lock: bool = False) -> None:
        if not (await self.resolve(user_id, lock=lock)).features.daily_plan:
            if lock:
                await self.db.commit()
            raise AccessDeniedError("Daily plan requires Premium")

    async def require_adaptive_training(
        self, user_id: int, *, lock: bool = False
    ) -> AccessPeriod:
        access = await self.resolve(user_id, lock=lock)
        if not access.features.adaptive_training:
            if lock:
                await self.db.commit()
            raise AccessDeniedError("Adaptive training requires Premium")
        return access

    async def get_access(self, user_id: int) -> AccessResponse:
        access = await self.resolve(user_id, lock=True)
        quotas = await get_quotas(
            self.db,
            audit_id=access.audit_id,
            subscription_id=access.subscription_id,
            now=datetime.now(UTC),
        )
        await self.db.commit()
        return AccessResponse(
            mode=access.mode,
            ends_at=access.ends_at,
            features=access.features,
            ai_checks=quotas,
        )

    async def reserve_ai_check(
        self,
        user_id: int,
        exam_part: str,
        exam_number: int,
        *,
        training_item_id: int | None = None,
    ) -> int:
        name = FORMATS[exam_part, exam_number]
        try:
            training = None
            if training_item_id is not None:
                # The initial request validation can race with finish_training.
                training = await lock_training_for_item(
                    self.db, user_id, training_item_id
                )
                if training is None:
                    raise InvalidTaskAnswersError("Training item not found")
                if training.completed_at is not None:
                    raise TrainingAlreadyCompletedError("Training is already completed")
                attempted = await self.db.scalar(
                    select(TaskAttempt.id).where(
                        TaskAttempt.training_item_id == training_item_id
                    )
                )
                if attempted is not None:
                    raise TrainingItemAlreadyAnsweredError(
                        "Training item already answered"
                    )
            access = await self.resolve(user_id, lock=True)
            if (
                training is not None
                and training.selection_mode == TrainingSelectionMode.automatic
                and not access.features.adaptive_training
            ):
                raise AccessDeniedError("Adaptive training requires Premium")
            if not access.features.ai_tasks:
                raise AccessDeniedError("AI tasks require an active audit or Premium")
            quotas = await get_quotas(
                self.db,
                audit_id=access.audit_id,
                subscription_id=access.subscription_id,
                now=datetime.now(UTC),
                training_item_id=training_item_id,
            )
            quota = getattr(quotas, name)
            if not quota.remaining:
                if quota.pending:
                    raise AiCheckLimitError(
                        "AI check limit reached with checks in progress"
                    )
                raise AiCheckLimitError("AI check quota has already been used")
            if training_item_id is not None:
                existing = await self.db.scalar(
                    select(AiCheckReservation.id).where(
                        AiCheckReservation.training_item_id == training_item_id
                    )
                )
                if existing is not None:
                    raise AiCheckLimitError(
                        "AI check already submitted for this training item"
                    )
            check = AiCheckReservation(
                audit_id=access.audit_id,
                subscription_id=access.subscription_id,
                training_item_id=training_item_id,
                exam_part=exam_part,
                exam_number=exam_number,
                status="pending",
            )
            self.db.add(check)
            await self.db.flush()
            reservation_id = check.id
            # Never keep an account lock during calls to the external provider.
            await self.db.commit()
            return reservation_id
        except (AccessDeniedError, AiCheckLimitError):
            # Persist a trial extension or deadline even when access was denied.
            await self.db.commit()
            raise
        except Exception:
            await self.db.rollback()
            raise
