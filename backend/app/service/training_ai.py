from datetime import UTC, datetime, timedelta

from sqlalchemy import select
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
