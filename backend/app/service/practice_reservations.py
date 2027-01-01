"""Keep a student's started practice sessions separate, including copied texts."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.task import ExamTask, Task, TaskContentSource
from backend.app.models.task_attempt import TaskAttempt
from backend.app.models.training import Training, TrainingItem, TrainingSelectionMode
from backend.app.scoring.content_identity import content_identity


async def _content_keys(db: AsyncSession, task_ids) -> set[str]:
    rows = await db.execute(
        select(Task.id, TaskContentSource)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .options(load_only(TaskContentSource.task_id, TaskContentSource.content_sha256))
        .where(Task.id.in_(task_ids))
    )
    keys = set()
    for task_id, source in rows:
        try:
            keys.add(content_identity(task_id, source)[0])
        except ValueError:
            # The catalog also excludes malformed hashes.
            continue
    return keys


async def active_training_content(db: AsyncSession, user_id: int) -> set[str]:
    tasks = (
        select(ExamTask.task_id)
        .join(TrainingItem, TrainingItem.exam_task_id == ExamTask.id)
        .join(Training, Training.id == TrainingItem.training_id)
        .where(
            Training.user_id == user_id,
            Training.selection_mode == TrainingSelectionMode.automatic,
            Training.completed_at.is_(None),
        )
    )
    return await _content_keys(db, tasks)


async def daily_content(db: AsyncSession, user_id: int, day: date) -> set[str]:
    plan = select(DailyPlan.id).where(
        DailyPlan.user_id == user_id, DailyPlan.study_date == day
    )
    tasks = (
        select(ExamTask.task_id)
        .join(DailyPlanTask, DailyPlanTask.exam_task_id == ExamTask.id)
        .join(DailyPlanStep, DailyPlanStep.id == DailyPlanTask.step_id)
        .where(DailyPlanStep.daily_plan_id.in_(plan))
    )
    # Error steps reference their source attempt instead of creating new tasks.
    errors = (
        select(TaskAttempt.task_id)
        .join(DailyPlanStep, DailyPlanStep.source_attempt_id == TaskAttempt.id)
        .where(DailyPlanStep.daily_plan_id.in_(plan), TaskAttempt.user_id == user_id)
    )
    return await _content_keys(db, tasks.union_all(errors))
