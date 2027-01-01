from datetime import datetime, timedelta

from sqlalchemy import or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import AiCheckLimitError
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.audit import AuditItem
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.schemas.access import AiQuotas, CheckQuota

FORMATS = {
    ("written", 35): "letter",
    ("oral", 1): "reading",
    ("oral", 2): "interview",
    ("oral", 3): "monologue",
}
MONTHLY_LIMIT = 15
RESERVATION_TIMEOUT = timedelta(minutes=15)


async def discard_abandoned_reservations(db: AsyncSession, scope, now: datetime) -> None:
    # Lock before checking links. A job may just have been persisted by a
    # concurrent submission that held the reservation while saving the job.
    candidates = (
        await db.scalars(
            select(AiCheckReservation)
            .where(
                scope,
                AiCheckReservation.status == "pending",
                AiCheckReservation.created_at <= now - RESERVATION_TIMEOUT,
            )
            .order_by(AiCheckReservation.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    if not candidates:
        return
    ids = [row.id for row in candidates]
    linked = await _linked_reservations(db, ids)
    for row in candidates:
        if row.id not in linked:
            await db.delete(row)
    await db.flush()


async def _linked_reservations(db: AsyncSession, ids: list[int]) -> set[int]:
    return set(
        await db.scalars(
            union_all(
                *(
                    select(model.ai_check_id).where(model.ai_check_id.in_(ids))
                    for model in (SpeechRecognitionJob, OralAssessment)
                )
            )
        )
    )


async def get_quotas(
    db: AsyncSession,
    *,
    audit_id: int | None,
    subscription_id: int | None,
    now: datetime,
    training_item_id: int | None = None,
) -> AiQuotas:
    """Read usage under the account lock, including outstanding reservations."""
    if subscription_id is not None:
        limit = MONTHLY_LIMIT
        scope = AiCheckReservation.subscription_id == subscription_id
    elif audit_id is not None:
        limit = 1
        scope = AiCheckReservation.audit_id == audit_id
    else:
        return AiQuotas(**{name: CheckQuota(limit=0) for name in FORMATS.values()})

    cleanup_scope = scope
    if training_item_id is not None:
        # A previous month may still hold this training item.
        cleanup_scope = or_(
            scope, AiCheckReservation.training_item_id == training_item_id
        )
    await discard_abandoned_reservations(db, cleanup_scope, now)
    quotas = {name: CheckQuota(limit=limit) for name in FORMATS.values()}
    rows = await db.execute(
        select(
            AiCheckReservation.exam_part,
            AiCheckReservation.exam_number,
            AiCheckReservation.status,
        ).where(scope)
    )
    for part, number, status in rows:
        quota = quotas[FORMATS[part, number]]
        if status == "pending":
            quota.pending += 1
        else:
            quota.used += 1

    if audit_id is not None:
        # Historical audit attempts can predate the reservation table.
        answered = await db.execute(
            select(AuditItem.exam_part, AuditItem.exam_number).where(
                AuditItem.audit_id == audit_id, AuditItem.attempt_id.is_not(None)
            )
        )
        for key in answered:
            if key in FORMATS:
                quotas[FORMATS[key]].used = 1
    return AiQuotas(**quotas)


async def lock_ai_reservation(
    db: AsyncSession, reservation_id: int
) -> AiCheckReservation:
    check = await db.scalar(
        select(AiCheckReservation)
        .where(AiCheckReservation.id == reservation_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if check is None or check.status != "pending":
        raise AiCheckLimitError("AI check reservation expired")
    return check


async def settle_ai_check(
    db: AsyncSession, reservation_id: int | None, *, succeeded: bool
) -> None:
    # Jobs accepted before quota enforcement can lack a reservation.
    if reservation_id is None:
        return
    check = await lock_ai_reservation(db, reservation_id)
    if succeeded:
        check.status = "used"
    else:
        await db.delete(check)


async def release_ai_check(db: AsyncSession, reservation_id: int) -> None:
    await db.rollback()
    # Do not undo a successful check if a previous commit actually succeeded.
    check = await db.scalar(
        select(AiCheckReservation)
        .where(
            AiCheckReservation.id == reservation_id,
            AiCheckReservation.status == "pending",
        )
        .with_for_update()
    )
    if check is not None and not await _linked_reservations(db, [reservation_id]):
        await db.delete(check)
    await db.commit()
