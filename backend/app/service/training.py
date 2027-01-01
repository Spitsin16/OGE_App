from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    AccessDeniedError,
    InvalidTrainingError,
    TrainingAlreadyCompletedError,
    TrainingNotCompletedError,
    TrainingNotFoundError,
    TrainingSelectionConflictError,
)
from backend.app.models.task import ExamTask, Task
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt
from backend.app.models.training import Training, TrainingItem, TrainingSelectionMode
from backend.app.service.access import AccessService
from backend.app.service.adaptive_training import select_training_groups
from backend.app.service.tasks import bank_task_requires_ai
from backend.app.service.training_ai import (
    open_oral_checks,
    require_assessments_finished,
)
from backend.app.utils.max_score import get_max_score
from backend.app.utils.task_type import auto_check_task_types


class TrainingService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create_training(self, user_id: int, exam_task_ids: list[int]):

        if not exam_task_ids:
            raise InvalidTrainingError("Training must have at least one task")

        if len(exam_task_ids) != len(set(exam_task_ids)):
            raise InvalidTrainingError("Duplicate tasks are not allowed")

        rows = (
            await self.db.execute(
                select(ExamTask, bank_task_requires_ai())
                .join(Task, Task.id == ExamTask.task_id)
                .where(ExamTask.id.in_(exam_task_ids))
            )
        ).all()

        if len(rows) != len(exam_task_ids):
            raise InvalidTrainingError("One or more tasks do not exist")

        if any(requires_ai for _, requires_ai in rows):
            await AccessService(self.db).require_ai_access(user_id)

        parents = {exam.id: exam.task_id for exam, _ in rows}
        training = Training(
            user_id=user_id, selection_mode=TrainingSelectionMode.manual
        )
        try:
            result = await self._insert(
                training, [(i, parents[i]) for i in exam_task_ids]
            )
            await self.db.commit()
            return result
        except Exception:
            await self.db.rollback()
            raise

    async def _insert(self, training: Training, tasks: list[tuple[int, int]]):
        self.db.add(training)
        await self.db.flush()
        rows = [
            (
                TrainingItem(
                    training_id=training.id, exam_task_id=exam_id, position=position
                ),
                task_id,
            )
            for position, (exam_id, task_id) in enumerate(tasks, start=1)
        ]
        self.db.add_all([item for item, _ in rows])
        await self.db.flush()
        return self._snapshot(training, rows)

    @staticmethod
    def _timing(training: Training) -> dict:
        if training.selection_mode == TrainingSelectionMode.manual:
            return {}
        return {
            "planned_minutes": training.planned_minutes,
            "estimated_minutes": training.estimated_minutes,
        }

    @classmethod
    def _snapshot(cls, training, rows):
        return {
            "id": training.id,
            "selection_mode": training.selection_mode,
            **cls._timing(training),
            "items": [
                {
                    "id": item.id,
                    "task_id": task_id,
                    "exam_task_id": item.exam_task_id,
                    "position": item.position,
                }
                for item, task_id in rows
            ],
        }

    async def _find_automatic(self, user_id: int):
        rows = (
            await self.db.execute(
                select(Training, TrainingItem, ExamTask.task_id)
                .join(TrainingItem, TrainingItem.training_id == Training.id)
                .join(ExamTask, ExamTask.id == TrainingItem.exam_task_id)
                .where(
                    Training.user_id == user_id,
                    Training.selection_mode == TrainingSelectionMode.automatic,
                    Training.completed_at.is_(None),
                )
                .order_by(TrainingItem.position)
            )
        ).all()
        if not rows:
            return None
        return self._snapshot(
            rows[0][0], [(item, task_id) for _, item, task_id in rows]
        )

    async def active_automatic(self, user_id: int):
        await AccessService(self.db).require_adaptive_training(user_id)
        return await self._find_automatic(user_id)

    async def start_automatic(self, user_id: int, minutes: int):
        if type(minutes) is not int or not 1 <= minutes <= 180:
            raise InvalidTrainingError("Expected 1 to 180 minutes")
        # This is the same user lock used when starting the daily plan.
        access = await AccessService(self.db).require_adaptive_training(
            user_id, lock=True
        )
        try:
            active = await self._find_automatic(user_id)
            if active is not None:
                if active["planned_minutes"] != minutes:
                    raise TrainingSelectionConflictError(
                        "Finish the active automatic training before changing the time"
                    )
                await self.db.commit()
                return active

            groups = await select_training_groups(
                self.db,
                user_id,
                access.subscription_id,
                minutes=minutes,
                as_of=datetime.now(UTC),
            )
            if not groups:
                raise TrainingSelectionConflictError(
                    "No available task group fits this training"
                )
            training = Training(
                user_id=user_id,
                selection_mode=TrainingSelectionMode.automatic,
                planned_minutes=minutes,
                estimated_minutes=sum(group.minutes for group in groups),
            )
            tasks = [
                (exam_id, group.task_id)
                for group in groups
                for exam_id in group.exam_task_ids
            ]
            result = await self._insert(training, tasks)
            await self.db.commit()
            return result
        except Exception:
            await self.db.rollback()
            raise

    async def get_training(self, training_id: int, user_id: int):
        training = await self.db.scalar(
            select(Training).where(
                Training.id == training_id,
                Training.user_id == user_id,
            )
        )

        if training is None:
            raise TrainingNotFoundError("Training not found")

        return training

    async def get_training_details(self, training_id: int, user_id: int):
        training = await self.get_training(training_id, user_id)

        rows = (
            await self.db.execute(
                select(
                    TrainingItem, ExamTask, TaskAttempt, Task.exam_part, Task.task_type
                )
                .join(
                    ExamTask,
                    ExamTask.id == TrainingItem.exam_task_id,
                )
                .join(Task, Task.id == ExamTask.task_id)
                .outerjoin(
                    TaskAttempt,
                    TaskAttempt.training_item_id == TrainingItem.id,
                )
                .where(TrainingItem.training_id == training_id)
                .order_by(TrainingItem.position)
            )
        ).all()

        items = []
        total_tasks = len(rows)
        completed_tasks = sum(row[2] is not None for row in rows)

        checks = await open_oral_checks(
            self.db,
            user_id,
            [
                item.id
                for item, _, attempt, part, _ in rows
                if part == "oral" and attempt is None
            ],
        )
        if (
            training.selection_mode == TrainingSelectionMode.automatic
            and training.completed_at is None
            and not (
                await AccessService(self.db).resolve(user_id)
            ).features.adaptive_training
        ):
            # A previously paid recording can still be polled after expiration.
            if not checks:
                raise AccessDeniedError("Adaptive training requires Premium")
            rows = [row for row in rows if row[0].id in checks]
        for training_item, exam_task, attempt, part, task_type in rows:
            is_answered = attempt is not None

            items.append(
                {
                    "id": training_item.id,
                    "task_id": exam_task.task_id,
                    "exam_task_id": exam_task.id,
                    "exam_number": exam_task.exam_number,
                    "exam_part": part,
                    "task_type": task_type,
                    "oral_check": checks.get(training_item.id),
                    "position": training_item.position,
                    "is_answered": is_answered,
                }
            )

        return {
            "id": training.id,
            "selection_mode": training.selection_mode,
            **self._timing(training),
            "completed_at": training.completed_at,
            "total_tasks": total_tasks,
            "completed_tasks": completed_tasks,
            "items": items,
        }

    async def get_training_result(self, training_id: int, user_id: int):
        training = await self.get_training(training_id, user_id)

        if training.completed_at is None:
            raise TrainingNotCompletedError("End training first")

        rows = (
            await self.db.execute(
                select(TrainingItem, ExamTask, Task, ExamTaskResult)
                .join(ExamTask, ExamTask.id == TrainingItem.exam_task_id)
                .join(Task, Task.id == ExamTask.task_id)
                .outerjoin(
                    TaskAttempt,
                    TaskAttempt.training_item_id == TrainingItem.id,
                )
                .outerjoin(
                    ExamTaskResult,
                    ExamTaskResult.attempt_id == TaskAttempt.id,
                )
                .where(TrainingItem.training_id == training_id)
                .order_by(TrainingItem.position)
            )
        ).all()

        items = []
        total_score = 0
        max_total_score = 0
        completed_tasks = 0

        for training_item, exam_task, task, result in rows:
            oral_max_scores = {
                ("speaking_read_aloud", 1): 2,
                ("speaking_interview", 2): 6,
                ("speaking_monologue", 3): 7,
            }
            oral_max_score = (
                oral_max_scores.get((task.task_type, exam_task.exam_number))
                if task.exam_part == "oral"
                else None
            )
            if oral_max_score is None and (
                task.exam_part != "written"
                or (
                    task.task_type not in auto_check_task_types
                    and not (
                        task.task_type == "writing_35" and exam_task.exam_number == 35
                    )
                )
            ):
                raise InvalidTrainingError(
                    "Training contains a task that cannot be scored yet"
                )

            max_score = (
                oral_max_score
                if oral_max_score is not None
                else get_max_score(exam_task.exam_number)
            )

            if result is None:
                score = 0
                is_completed = False
            else:
                score = result.score
                max_score = result.max_score
                is_completed = True
                completed_tasks += 1

            if score is None:
                total_score = None
            elif total_score is not None:
                total_score += score
            max_total_score += max_score

            items.append(
                {
                    "training_item_id": training_item.id,
                    "exam_task_id": exam_task.id,
                    "exam_number": exam_task.exam_number,
                    "position": training_item.position,
                    "is_completed": is_completed,
                    "score": score,
                    "max_score": max_score,
                }
            )

        return {
            "training_id": training.id,
            "total_tasks": len(items),
            "completed_tasks": completed_tasks,
            "total_score": total_score,
            "max_score": max_total_score,
            "items": items,
        }

    async def finish_training(self, training_id: int, user_id: int):
        training = await self.db.scalar(
            select(Training)
            .where(Training.id == training_id, Training.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        if training is None:
            raise TrainingNotFoundError("Training not found")

        if training.completed_at is not None:
            raise TrainingAlreadyCompletedError("Training is already completed")

        try:
            await require_assessments_finished(self.db, training.id)
            training.completed_at = datetime.now(UTC)
            await self.db.commit()
        except Exception:
            await self.db.rollback()
            raise

        return {
            "training_id": training.id,
            "completed_at": training.completed_at,
        }
