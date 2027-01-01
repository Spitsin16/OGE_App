from datetime import UTC, datetime, timedelta

from sqlalchemy import select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import TrainingCheckPendingError
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.training import Training, TrainingItem
from backend.app.service.ai_quota import discard_abandoned_reservations, settle_ai_check

CANCELLED_MESSAGE = (
    "Тренировка завершена. Проверку можно запустить заново вне тренировки."
)
PENDING_MESSAGE = "Wait for AI checks to finish before completing the training"
ORAL_CLAIM_TIMEOUT = timedelta(minutes=10)
TRAINING_CHECK_TIMEOUT = timedelta(hours=24)


def training_check_expired(
    job: OralAssessment | SpeechRecognitionJob, now: datetime
) -> bool:
    """Only apply to an unsuccessful poll. A late successful grade is valid."""
    if job.training_item_id is None:
        return False
    retry = job.last_retry_at if isinstance(job, OralAssessment) else None
    return now - (retry or job.created_at) >= TRAINING_CHECK_TIMEOUT


async def lock_training_for_item(
    db: AsyncSession, user_id: int, training_item_id: int
) -> Training | None:
    # Finish and assessment finalization must lock the training before the job.
    return await db.scalar(
        select(Training)
        .join(TrainingItem, TrainingItem.training_id == Training.id)
        .where(TrainingItem.id == training_item_id, Training.user_id == user_id)
        .with_for_update(of=Training)
        .execution_options(populate_existing=True)
    )


async def cancel_assessment(
    db: AsyncSession, job: OralAssessment | SpeechRecognitionJob
) -> None:
    job.status = "cancelled"
    job.scoring_finished_at = datetime.now(UTC)
    if isinstance(job, OralAssessment):
        job.evaluation = None
    await settle_ai_check(db, job.ai_check_id, succeeded=False)
    job.ai_check_id = None


async def open_oral_checks(
    db: AsyncSession, user_id: int, item_ids: list[int]
) -> dict[int, dict]:
    """Recover the IDs needed for polling after the student closes the app."""
    if not item_ids:
        return {}
    rows = await db.execute(
        union_all(
            *(
                select(model.training_item_id, model.id, model.status).where(
                    model.user_id == user_id,
                    model.training_item_id.in_(item_ids),
                    model.status.in_(("pending", "needs_retry")),
                )
                for model in (SpeechRecognitionJob, OralAssessment)
            )
        )
    )
    return {
        item_id: {"id": job_id, "status": status} for item_id, job_id, status in rows
    }


async def require_assessments_finished(db: AsyncSession, training_id: int) -> None:
    """The caller holds the training lock until completion or rollback."""
    now = datetime.now(UTC)
    items = select(TrainingItem.id).where(TrainingItem.training_id == training_id)
    retries = []
    for model in (SpeechRecognitionJob, OralAssessment):
        jobs = await db.scalars(
            select(model)
            .where(
                model.training_item_id.in_(items),
                model.status.in_(("pending", "needs_retry")),
            )
            .order_by(model.id)
            .with_for_update(of=model)
            .execution_options(populate_existing=True)
        )
        for job in jobs:
            # A resubmitted interview stays in needs_retry during audio upload.
            if job.status == "pending" or (
                isinstance(job, OralAssessment)
                and job.processing_started_at is not None
                and job.processing_started_at > now - ORAL_CLAIM_TIMEOUT
            ):
                raise TrainingCheckPendingError(PENDING_MESSAGE)
            retries.append(job)

    # Letters and uploads waiting for an operation ID only have a reservation.
    scope = AiCheckReservation.training_item_id.in_(items)
    await discard_abandoned_reservations(db, scope, now)
    pending = await db.scalars(
        select(AiCheckReservation.id).where(
            scope, AiCheckReservation.status == "pending"
        )
    )
    retry_ids = {job.ai_check_id for job in retries}
    if any(check_id not in retry_ids for check_id in pending):
        raise TrainingCheckPendingError(PENDING_MESSAGE)

    for job in retries:
        await cancel_assessment(db, job)
