from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.training import Training, TrainingItem
from backend.app.service.audit_ai import settle_audit_ai_check

CANCELLED_MESSAGE = (
    "Тренировка завершена. Проверку можно запустить заново вне тренировки."
)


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
    await settle_audit_ai_check(db, job.audit_ai_check_id, succeeded=False)
    job.audit_ai_check_id = None


async def cancel_training_assessments(db: AsyncSession, training_id: int) -> None:
    """Cancel unresolved jobs while holding a lock on their training."""
    for model in (SpeechRecognitionJob, OralAssessment):
        jobs = await db.scalars(
            select(model)
            .join(TrainingItem, TrainingItem.id == model.training_item_id)
            .where(
                TrainingItem.training_id == training_id,
                model.status.in_(("pending", "needs_retry")),
            )
            .order_by(model.id)
            .with_for_update(of=model)
            .execution_options(populate_existing=True)
        )
        for job in jobs:
            await cancel_assessment(db, job)
