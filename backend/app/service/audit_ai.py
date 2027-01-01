from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import AuditAiCheckLimitError
from backend.app.models.audit import Audit, AuditAiCheck, AuditItem
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.service.audit_lifecycle import advance_audit, count_completed_positions


async def reserve_audit_ai_check(
    db: AsyncSession, user_id: int, exam_part: str, exam_number: int
) -> int | None:
    audit = await db.scalar(
        select(Audit).where(Audit.user_id == user_id).with_for_update()
    )
    if audit is None or audit.status == "completed":
        await db.rollback()
        return None

    now = datetime.now(UTC)
    if now >= audit.ends_at:
        completed = await count_completed_positions(db, audit.id)
        advance_audit(audit, completed, now=now)
        if audit.status == "completed":
            await db.commit()
            return None

    existing = await db.scalar(
        select(AuditAiCheck).where(
            AuditAiCheck.audit_id == audit.id,
            AuditAiCheck.exam_part == exam_part,
            AuditAiCheck.exam_number == exam_number,
        ).with_for_update()
    )
    if existing is not None and existing.status == "pending":
        expired = existing.created_at <= now - timedelta(minutes=15)
        if expired:
            # A saved job can still be polled or retried with its original slot.
            oral_job = await db.scalar(select(OralAssessment.id).where(
                OralAssessment.audit_ai_check_id == existing.id
            ).limit(1))
            reading_job = await db.scalar(select(SpeechRecognitionJob.id).where(
                SpeechRecognitionJob.audit_ai_check_id == existing.id
            ).limit(1))
            if oral_job is None and reading_job is None:
                await db.delete(existing)
                await db.flush()
                existing = None
        if existing is not None:
            await db.commit()
            raise AuditAiCheckLimitError("Audit AI check is already in progress")

    previously_checked = await db.scalar(
        select(AuditItem.id)
        .where(
            AuditItem.audit_id == audit.id,
            AuditItem.exam_part == exam_part,
            AuditItem.exam_number == exam_number,
            AuditItem.attempt_id.is_not(None),
        )
        .limit(1)
    )
    if existing is not None or previously_checked is not None:
        await db.commit()
        raise AuditAiCheckLimitError("Audit AI check has already been used")

    check = AuditAiCheck(
        audit_id=audit.id,
        exam_part=exam_part,
        exam_number=exam_number,
        status="pending",
    )
    try:
        db.add(check)
        await db.flush()
        reservation_id = check.id
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return reservation_id


async def release_audit_ai_check(db: AsyncSession, reservation_id: int | None) -> None:
    await db.rollback()
    if reservation_id is None:
        return
    check = await db.get(AuditAiCheck, reservation_id)
    if check is not None and check.status == "pending":
        await db.delete(check)
        await db.commit()


async def settle_audit_ai_check(
    db: AsyncSession, reservation_id: int | None, *, succeeded: bool
) -> None:
    if reservation_id is None:
        return
    check = await db.get(AuditAiCheck, reservation_id)
    if check is not None and check.status == "pending":
        if succeeded:
            check.status = "used"
        else:
            await db.delete(check)


async def lock_audit_ai_reservation(db: AsyncSession, reservation_id: int | None):
    if reservation_id is None:
        return None
    check = await db.scalar(select(AuditAiCheck).where(
        AuditAiCheck.id == reservation_id
    ).with_for_update())
    if check is None or check.status != "pending":
        raise AuditAiCheckLimitError("Audit AI check reservation expired")
    return check
