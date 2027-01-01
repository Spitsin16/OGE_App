from asyncio import CancelledError
from datetime import UTC, datetime

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    AICheckUnavailableError,
    InvalidTaskAnswersError,
    TaskNotFoundError,
    TrainingAlreadyCompletedError,
    TrainingItemAlreadyAnsweredError,
)
from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    LetterEvaluation,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.models.training import Training, TrainingItem
from backend.app.schemas.latter import LetterCheckResult, LetterResponse, LetterSummary
from backend.app.service.access import AccessService
from backend.app.service.ai_quota import lock_ai_reservation, release_ai_check
from backend.app.service.audit import AuditService
from backend.app.service.tasks import TaskService
from backend.app.utils.letter.letter import prepare_letter
from backend.app.utils.letter.letter_prompt import build_letter_prompt
from backend.app.utils.yandex_ai import ask_yandex


class AiService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _check_training_item(
        self, user_id: int, exam_task_id: int, training_item_id: int, lock: bool = False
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
            query = query.with_for_update(of=Training)
        training = await self.db.scalar(query)
        if training is None:
            raise InvalidTaskAnswersError("Training item not found or does not match the task")
        if training.completed_at is not None:
            raise TrainingAlreadyCompletedError("Training is already completed")
        existing = await self.db.scalar(
            select(TaskAttempt.id).where(TaskAttempt.training_item_id == training_item_id)
        )
        if existing is not None:
            raise TrainingItemAlreadyAnsweredError("This training task has already been answered")

    async def get_letter_result(self, user_id: int, result_id: int) -> LetterResponse | LetterSummary:
        row = (await self.db.execute(
            select(ExamTaskResult, TaskAttempt, LetterEvaluation, TaskItemAnswer)
            .join(TaskAttempt, TaskAttempt.id == ExamTaskResult.attempt_id)
            .join(LetterEvaluation, LetterEvaluation.exam_task_result_id == ExamTaskResult.id)
            .join(TaskItemAnswer, TaskItemAnswer.exam_task_result_id == ExamTaskResult.id)
            .where(ExamTaskResult.id == result_id, TaskAttempt.user_id == user_id)
        )).one_or_none()
        if row is None:
            raise TaskNotFoundError("Letter result not found")
        exam_result, attempt, evaluation, answer = row
        summary = LetterSummary(
            attempt_id=attempt.id,
            exam_task_result_id=exam_result.id, total_score=exam_result.score,
            max_score=exam_result.max_score, word_count=prepare_letter(answer.answer or "")["word_count"],
        )
        if not (await AccessService(self.db).resolve(user_id)).features.ai_tasks:
            return summary
        return LetterResponse(
            **summary.model_dump(),
            k1=evaluation.k1, k2=evaluation.k2, k3=evaluation.k3, k4=evaluation.k4,
            feedback=evaluation.feedback,
        )

    async def check_letter(
        self, user_id: int, task_id: int, exam_task_id: int,
        letter_text: str, training_item_id: int | None = None,
        active_seconds: int | None = None,
    ) -> LetterResponse:
        submitted_at = datetime.now(UTC)
        prepared = prepare_letter(letter_text)
        if prepared["word_count"] == 0:
            raise InvalidTaskAnswersError("Letter must contain at least one word")

        exam_task = await TaskService(self.db).get_exam_task_in_group(task_id, exam_task_id)
        task = await self.db.get(Task, task_id)
        if task.exam_part != "written" or task.task_type != "writing_35" or exam_task.exam_number != 35:
            raise InvalidTaskAnswersError("This is not a written letter task")
        if training_item_id is not None:
            await self._check_training_item(user_id, exam_task_id, training_item_id)

        items = (await self.db.scalars(
            select(TaskItem).where(TaskItem.task_id == task_id, TaskItem.exam_task_id == exam_task_id)
        )).all()
        if len(items) != 1 or not items[0].prompt:
            raise InvalidTaskAnswersError("Letter task has no valid prompt")
        item_id = items[0].id
        materials = (await self.db.scalars(
            select(TaskMaterial.text_content).where(
                TaskMaterial.task_id == task_id, TaskMaterial.text_content.is_not(None)
            ).order_by(TaskMaterial.id)
        )).all()
        task_text = "\n\n".join([task.instruction, *materials, items[0].prompt])
        reservation_id = await AccessService(self.db).reserve_ai_check(
            user_id, "written", 35, training_item_id=training_item_id
        )

        try:
            scoring_basis = "rubric"
            if not prepared["needs_ai_check"]:
                scoring_basis = "under_min_words"
                result = LetterCheckResult(k1=0, k2=0, k3=0, k4=0, feedback=["Письмо содержит меньше 90 слов."])
            else:
                prompt = build_letter_prompt(task_text, prepared["checked_text"])
                try:
                    response = await ask_yandex(prompt, LetterCheckResult.model_json_schema())
                    result = LetterCheckResult.model_validate_json(response)
                except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as error:
                    raise AICheckUnavailableError("Letter checking is temporarily unavailable") from error
            if result.k1 == 0:
                result = LetterCheckResult(k1=0, k2=0, k3=0, k4=0, feedback=result.feedback)
            total_score = result.k1 + result.k2 + result.k3 + result.k4
            if training_item_id is not None:
                await self._check_training_item(user_id, exam_task_id, training_item_id, lock=True)
            attempt = TaskAttempt(
                user_id=user_id, task_id=task_id,
                mode=AttemptMode.training if training_item_id is not None else AttemptMode.free_practice,
                training_item_id=training_item_id,
                active_seconds=active_seconds,
            )
            self.db.add(attempt)
            await self.db.flush()
            exam_result = ExamTaskResult(
                attempt_id=attempt.id, exam_task_id=exam_task_id, score=total_score, max_score=10,
            )
            self.db.add(exam_result)
            await self.db.flush()
            self.db.add(TaskItemAnswer(
                exam_task_result_id=exam_result.id, task_item_id=item_id,
                answer=letter_text, is_correct=None,
            ))
            self.db.add(LetterEvaluation(
                exam_task_result_id=exam_result.id,
                submitted_at=submitted_at,
                scoring_basis=scoring_basis,
                k1=result.k1, k2=result.k2, k3=result.k3, k4=result.k4,
                feedback=result.feedback,
            ))
            exam_task = await self.db.get(ExamTask, exam_task_id)
            task = await self.db.get(Task, task_id)
            await AuditService(self.db).record_attempt(user_id, exam_task, task, attempt)
            result_data = LetterResponse(
                **result.model_dump(), attempt_id=attempt.id,
                exam_task_result_id=exam_result.id, total_score=total_score,
                max_score=10, word_count=prepared["word_count"],
            )
            check = await lock_ai_reservation(self.db, reservation_id)
            check.status = "used"
            await self.db.commit()
            return result_data
        except IntegrityError as error:
            await release_ai_check(self.db, reservation_id)
            constraint = getattr(error.orig, "constraint_name", None) or getattr(
                getattr(error.orig, "__cause__", None), "constraint_name", None
            )
            if constraint == "uq_task_attempts_training_item_id":
                raise TrainingItemAlreadyAnsweredError("This training task has already been answered") from error
            raise
        except (Exception, CancelledError):
            await release_ai_check(self.db, reservation_id)
            raise
