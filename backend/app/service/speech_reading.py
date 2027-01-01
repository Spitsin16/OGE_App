from asyncio import CancelledError
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    AICheckUnavailableError,
    InvalidTaskAnswersError,
    TaskNotFoundError,
    TrainingAlreadyCompletedError,
    TrainingItemAlreadyAnsweredError,
)
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import AttemptMode, ExamTaskResult, TaskAttempt
from backend.app.models.training import Training, TrainingItem
from backend.app.schemas.speech import ReadingAnalysisResponse
from backend.app.service.access import AccessService
from backend.app.service.ai_quota import (
    lock_ai_reservation,
    release_ai_check,
    settle_ai_check,
)
from backend.app.service.audit import AuditService
from backend.app.service.tasks import TaskService
from backend.app.service.training_ai import (
    CANCELLED_MESSAGE,
    cancel_assessment,
    lock_training_for_item,
    training_check_expired,
)
from backend.app.utils import speechkit
from backend.app.utils.reading_analysis import (
    compare_reading,
    reading_text,
    validate_reading_audio,
)


class SpeechReadingService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _validate_training_item(
        self, user_id: int, exam_task_id: int, training_item_id: int,
        *, lock: bool = False,
    ) -> None:
        query = (
            select(Training)
            .join(TrainingItem, TrainingItem.training_id == Training.id)
            .where(
                TrainingItem.id == training_item_id,
                Training.user_id == user_id,
                TrainingItem.exam_task_id == exam_task_id,
            )
        )
        if lock:
            query = query.with_for_update(of=Training).execution_options(populate_existing=True)
        training = await self.db.scalar(query)
        if training is None:
            raise InvalidTaskAnswersError(
                "Training item not found or does not match the task"
            )
        if training.completed_at is not None:
            raise TrainingAlreadyCompletedError("Training is already completed")
        if (
            await self.db.scalar(
                select(TaskAttempt.id).where(
                    TaskAttempt.training_item_id == training_item_id
                )
            )
            is not None
        ):
            raise TrainingItemAlreadyAnsweredError(
                "This training task has already been answered"
            )

    @staticmethod
    def _response(job: SpeechRecognitionJob) -> ReadingAnalysisResponse:
        messages = {
            "pending": "Запись отправлена на распознавание. Результат ещё готовится.",
            "completed": "Проверка завершена.",
            "failed": "SpeechKit не смог распознать запись. Попробуйте другую запись.",
            "cancelled": CANCELLED_MESSAGE,
        }
        transcript = job.transcript if job.status == "completed" else None
        score = 2 if transcript and transcript.strip() else None
        return ReadingAnalysisResponse(
            id=job.id,
            task_id=job.task_id,
            exam_task_id=job.exam_task_id,
            training_item_id=job.training_item_id,
            status=job.status,
            transcript=job.transcript,
            differences=compare_reading(job.reference_text, transcript)
            if transcript
            else job.differences,
            score=score,
            score_basis="reading" if score is not None else None,
            message=messages[job.status],
        )

    async def start(
        self,
        user_id: int,
        task_id: int,
        exam_task_id: int,
        audio: bytes,
        training_item_id: int | None = None,
        active_seconds: int | None = None,
    ) -> ReadingAnalysisResponse:
        validate_reading_audio(audio)
        exam = await TaskService(self.db).get_exam_task_in_group(task_id, exam_task_id)
        task = await self.db.get(Task, task_id)
        if (
            task.exam_part != "oral"
            or task.task_type != "speaking_read_aloud"
            or exam.exam_number != 1
        ):
            raise InvalidTaskAnswersError("This is not an oral reading task")
        if training_item_id is not None:
            await self._validate_training_item(user_id, exam_task_id, training_item_id)
        items = (
            await self.db.scalars(
                select(TaskItem).where(
                    TaskItem.task_id == task_id, TaskItem.exam_task_id == exam_task_id
                )
            )
        ).all()
        if len(items) != 1 or not items[0].prompt:
            raise InvalidTaskAnswersError("Reading task has no reference text")
        reference = reading_text(items[0].prompt)
        # Release the database transaction before waiting for a paid external request.
        reservation_id = await AccessService(self.db).reserve_ai_check(
            user_id, "oral", 1, training_item_id=training_item_id
        )
        try:
            operation_id = await speechkit.start_recognition(audio)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            await release_ai_check(self.db, reservation_id)
            raise AICheckUnavailableError(
                "Speech recognition is temporarily unavailable"
            ) from error
        except (Exception, CancelledError):
            await release_ai_check(self.db, reservation_id)
            raise
        try:
            if training_item_id is not None:
                await self._validate_training_item(
                    user_id, exam_task_id, training_item_id, lock=True
                )
            job = SpeechRecognitionJob(
                user_id=user_id,
                task_id=task_id,
                exam_task_id=exam_task_id,
                training_item_id=training_item_id,
                active_seconds=active_seconds,
                ai_check_id=reservation_id,
                operation_id=operation_id,
                reference_text=reference,
                status="pending",
            )
            await lock_ai_reservation(self.db, reservation_id)
            self.db.add(job)
            await self.db.flush()
            result = self._response(job)
            await self.db.commit()
            return result
        except (Exception, CancelledError):
            await release_ai_check(self.db, reservation_id)
            raise

    async def get_result(self, user_id: int, job_id: int) -> ReadingAnalysisResponse:
        # A paid job can finish after the period expires. Keep the basic score.
        response = await self._poll_result(user_id, job_id)
        if (await AccessService(self.db).resolve(user_id)).features.ai_tasks:
            return response
        return response.model_copy(update={"transcript": None, "differences": None})

    async def _poll_result(self, user_id: int, job_id: int) -> ReadingAnalysisResponse:
        job = await self.db.scalar(
            select(SpeechRecognitionJob).where(
                SpeechRecognitionJob.id == job_id,
                SpeechRecognitionJob.user_id == user_id,
            )
        )
        if job is None:
            raise TaskNotFoundError("Reading analysis not found")
        if job.status != "pending":
            return self._response(job)
        operation_id, reference = job.operation_id, job.reference_text
        training_item_id = job.training_item_id
        expired = training_check_expired(job, datetime.now(UTC))
        # Status polling can take time; don't retain an open database transaction.
        await self.db.rollback()
        try:
            status, transcript = await speechkit.poll_recognition(operation_id)
            if expired and status == "pending":
                status, transcript = "failed", None
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
            if not expired:
                raise AICheckUnavailableError(
                    "Speech recognition is temporarily unavailable"
                ) from error
            status, transcript = "failed", None
        training = None
        if training_item_id is not None:
            training = await lock_training_for_item(self.db, user_id, training_item_id)
        job = await self.db.scalar(
            select(SpeechRecognitionJob)
            .where(
                SpeechRecognitionJob.id == job_id,
                SpeechRecognitionJob.user_id == user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None:
            raise TaskNotFoundError("Reading analysis not found")
        if job.status == "pending" and training is not None and training.completed_at is not None:
            await cancel_assessment(self.db, job)
        if job.status == "pending" and status != "pending":
            job.status = status
            if status == "completed" and not (transcript or "").strip():
                job.status = "failed"
            elif status == "completed":
                if job.training_item_id is not None:
                    if training is None:
                        raise InvalidTaskAnswersError("Training item not found")
                    await self._validate_training_item(
                        user_id, job.exam_task_id, job.training_item_id
                    )
                attempt = TaskAttempt(
                    user_id=user_id,
                    task_id=job.task_id,
                    training_item_id=job.training_item_id,
                    active_seconds=job.active_seconds,
                    mode=AttemptMode.training
                    if job.training_item_id is not None
                    else AttemptMode.free_practice,
                )
                self.db.add(attempt)
                await self.db.flush()
                exam_result = ExamTaskResult(
                    attempt_id=attempt.id,
                    exam_task_id=job.exam_task_id,
                    score=2,
                    max_score=2,
                )
                self.db.add(exam_result)
                await self.db.flush()
                job.exam_task_result_id = exam_result.id
                exam_task = await self.db.get(ExamTask, job.exam_task_id)
                task = await self.db.get(Task, job.task_id)
                await AuditService(self.db).record_attempt(user_id, exam_task, task, attempt)
                job.transcript = transcript
                job.differences = compare_reading(reference, transcript or "")
            job.scoring_finished_at = datetime.now(UTC)
            await settle_ai_check(
                self.db, job.ai_check_id, succeeded=job.status == "completed"
            )
        result = self._response(job)
        await self.db.commit()
        return result
