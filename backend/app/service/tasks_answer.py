from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    InvalidTaskAnswersError,
    TrainingAlreadyCompletedError,
    TrainingItemAlreadyAnsweredError,
)
from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.task import Task, TaskItem
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.models.training import Training, TrainingItem, TrainingSelectionMode
from backend.app.service.access import AccessService
from backend.app.service.audit import AuditService
from backend.app.service.tasks import TaskService
from backend.app.utils.answer_normalization import normalize_answer
from backend.app.utils.max_score import get_max_score
from backend.app.utils.task_type import auto_check_task_types


class TaskAnswerService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def answer_task(
        self,
        task_id: int,
        exam_task_id: int,
        answers: list,
        user_id: int,
        training_item_id: int | None = None,
        audit_item_id: int | None = None,
        daily_plan_task_id: int | None = None,
        active_seconds: int | None = None,
    ):

        # 1. Проверяем режим выполнения

        if daily_plan_task_id is not None:
            await AccessService(self.db).require_daily_plan(user_id, lock=True)
            if training_item_id is not None or audit_item_id is not None:
                raise InvalidTaskAnswersError(
                    "Cannot use a daily plan with training or audit IDs"
                )

        if training_item_id is not None and audit_item_id is not None:
            raise InvalidTaskAnswersError(
                "Cannot use training and audit simultaneously"
            )

        service = TaskService(self.db)

        exam_task = await service.get_exam_task_in_group(
            task_id, exam_task_id
        )

        # 2. Проверяем тренировку

        if training_item_id is not None:
            training = await self.db.scalar(
                select(Training)
                .join(
                    TrainingItem,
                    TrainingItem.training_id == Training.id
                )
                .where(
                    TrainingItem.id == training_item_id,
                    Training.user_id == user_id,
                    TrainingItem.exam_task_id == exam_task_id,
                )
                .with_for_update(of=Training)
                .execution_options(populate_existing=True)
            )

            if training is None:
                raise InvalidTaskAnswersError(
                    "Training item not found or does not match the task"
                )

            if training.completed_at is not None:
                raise TrainingAlreadyCompletedError(
                    "Training is already completed"
                )

            if training.selection_mode == TrainingSelectionMode.automatic:
                await AccessService(self.db).require_adaptive_training(user_id, lock=True)

        if daily_plan_task_id is not None:
            if not any(answer.answer.strip() for answer in answers):
                raise InvalidTaskAnswersError("An answer is required for daily practice")
            await self._check_daily_task(user_id, daily_plan_task_id, exam_task_id)

        # Аудит проверяется после сохранения попытки в той же транзакции.
        if audit_item_id is not None and not any(answer.answer.strip() for answer in answers):
            raise InvalidTaskAnswersError("An answer is required for audit")

        # 4. Получаем задание и проверяем тип

        task = await self.db.get(Task, task_id)

        if task is None:
            raise InvalidTaskAnswersError("Task not found")

        if (
            task.exam_part != "written"
            or task.task_type not in auto_check_task_types
            or not 1 <= exam_task.exam_number <= 34
        ):
            raise InvalidTaskAnswersError(
                "Automatic check is unavailable for this task"
            )

        max_score = get_max_score(exam_task.exam_number)

        # 5. Получаем вопросы задания

        items = (
            await self.db.scalars(
                select(TaskItem).where(
                    TaskItem.task_id == task_id,
                    TaskItem.exam_task_id == exam_task_id,
                )
            )
        ).all()

        item_ids = {item.id for item in items}

        for answer in answers:
            if answer.task_item_id not in item_ids:
                raise InvalidTaskAnswersError(
                    "Answer does not belong to this task"
                )

        answer_ids = [answer.task_item_id for answer in answers]

        if len(answer_ids) != len(set(answer_ids)):
            raise InvalidTaskAnswersError(
                "Duplicate answer for task item"
            )

        # 6. Проверяем ответы

        checked_result = []

        answers_by_id = {
            answer.task_item_id: answer
            for answer in answers
        }

        for item in items:
            answer = answers_by_id.get(item.id)

            if answer is None or not answer.answer.strip():
                checked_result.append({
                    "task_item_id": item.id,
                    "is_correct": None,
                    "score": 0,
                    "correct_answers": [],
                })
                continue

            normalized_answers = [
                normalize_answer(correct_answer, task.task_type)
                for correct_answer in item.correct_answers
            ]

            is_correct = (
                normalize_answer(answer.answer, task.task_type)
                in normalized_answers
            )

            checked_result.append({
                "task_item_id": item.id,
                "is_correct": is_correct,
                "score": 1 if is_correct else 0,
                "correct_answers": item.correct_answers,
            })

        total_score = sum(
            result["score"] for result in checked_result
        )

        # 7. Сохраняем результат в PostgreSQL

        try:
            if audit_item_id is not None:
                attempt_mode = AttemptMode.audit

            elif training_item_id is not None:
                attempt_mode = AttemptMode.training

                existing_attempt = await self.db.scalar(
                    select(TaskAttempt).where(
                        TaskAttempt.training_item_id == training_item_id
                    )
                )

                if existing_attempt is not None:
                    raise TrainingItemAlreadyAnsweredError(
                        "This training task has already been answered"
                    )

            elif daily_plan_task_id is not None:
                attempt_mode = AttemptMode.daily
            else:
                attempt_mode = AttemptMode.free_practice

            attempt = TaskAttempt(
                user_id=user_id,
                task_id=task_id,
                mode=attempt_mode,
                training_item_id=training_item_id,
                daily_plan_task_id=daily_plan_task_id,
                active_seconds=active_seconds,
            )

            self.db.add(attempt)
            await self.db.flush()

            result = ExamTaskResult(
                attempt_id=attempt.id,
                exam_task_id=exam_task_id,
                score=total_score,
                max_score=max_score,
            )

            self.db.add(result)
            await self.db.flush()

            # Сохраняем отдельные ответы
            for checked_answer in checked_result:
                answer = answers_by_id.get(
                    checked_answer["task_item_id"]
                )

                answer_text = (
                    answer.answer
                    if answer is not None and answer.answer.strip()
                    else None
                )

                item_answer = TaskItemAnswer(
                    exam_task_result_id=result.id,
                    task_item_id=checked_answer["task_item_id"],
                    answer=answer_text,
                    is_correct=checked_answer["is_correct"],
                )

                self.db.add(item_answer)

            if any(answer.answer.strip() for answer in answers):
                await AuditService(self.db).record_attempt(
                    user_id, exam_task, task, attempt, audit_item_id
                )
            await self.db.commit()

        except Exception:
            await self.db.rollback()
            raise

        return {
            "max_score": max_score,
            "total_score": total_score,
            "answers": checked_result,
        }

    async def _check_daily_task(self, user_id: int, daily_plan_task_id: int, exam_task_id: int) -> None:
        item = await self.db.scalar(
            select(DailyPlanTask.id)
            .join(DailyPlanStep, DailyPlanStep.id == DailyPlanTask.step_id)
            .join(DailyPlan, DailyPlan.id == DailyPlanStep.daily_plan_id)
            .where(DailyPlanTask.id == daily_plan_task_id,
                   DailyPlanTask.exam_task_id == exam_task_id,
                   DailyPlan.user_id == user_id)
            .with_for_update(of=DailyPlanTask)
        )
        if item is None:
            raise InvalidTaskAnswersError("Daily task not found or does not match the task")
        submitted = await self.db.scalar(select(TaskAttempt.id).where(TaskAttempt.daily_plan_task_id == item))
        if submitted is not None:
            raise TrainingItemAlreadyAnsweredError("This daily task has already been answered")
