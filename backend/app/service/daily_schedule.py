from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    DailyPlanConflictError,
    DailyPlanNotFoundError,
    InvalidDailyPlanError,
)
from backend.app.models.audit import Audit
from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt, TaskItemAnswer
from backend.app.models.user import User
from backend.app.schemas.daily_plan import (
    DailyErrorResponse,
    DailyPlanResponse,
    DailyStepResponse,
    DailyTaskResponse,
)
from backend.app.scoring.config import DEFAULT_CONFIG
from backend.app.service.audit import AuditService
from backend.app.service.daily_plan import DailyPlanPreview, DailyPlanService

REVIEW_INTERVAL = timedelta(days=7)
MANUAL_STEPS = frozenset({"theory", "work_on_errors"})


def utc_now() -> datetime:
    return datetime.now(UTC)


def study_date(now: datetime) -> date:
    return (now + timedelta(hours=DEFAULT_CONFIG.study_day_utc_offset_hours)).date()


class DailyScheduleService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def today(self, user_id: int, minutes: int) -> DailyPlanResponse:
        now = utc_now()
        day = study_date(now)
        plan = await self._find_today(user_id, day)
        if plan is not None:
            return await self._snapshot(plan)
        await self._require_completed_audit(user_id)
        proposal = await self._propose(user_id, minutes, now)
        return await self._preview_response(user_id, day, proposal)

    async def start(self, user_id: int, minutes: int) -> DailyPlanResponse:
        await self._require_completed_audit(user_id)
        try:
            # The user row serializes starts even before the first plan exists.
            await self.db.scalar(
                select(User.id).where(User.id == user_id).with_for_update()
            )
            now = utc_now()
            day = study_date(now)
            plan = await self._find_today(user_id, day)
            if plan is None:
                proposal = await self._propose(user_id, minutes, now)
                if not proposal.steps:
                    raise DailyPlanConflictError(
                        "No available practice fits this daily plan"
                    )
                plan = DailyPlan(
                    user_id=user_id,
                    study_date=day,
                    budget_minutes=minutes,
                    started_at=now,
                )
                self.db.add(plan)
                await self.db.flush()
                for position, suggested in enumerate(proposal.steps, 1):
                    step = DailyPlanStep(
                        daily_plan_id=plan.id,
                        position=position,
                        kind=suggested.kind,
                        minutes=suggested.minutes,
                        lesson=suggested.lesson.model_dump()
                        if suggested.lesson
                        else None,
                        source_attempt_id=suggested.source_attempt_id,
                        error_positions=list(suggested.error_positions) or None,
                    )
                    self.db.add(step)
                    await self.db.flush()
                    if step.kind not in MANUAL_STEPS:
                        ids = (
                            exam_id
                            for group in suggested.groups
                            for exam_id in group.exam_task_ids
                        )
                        self.db.add_all(
                            [
                                DailyPlanTask(
                                    step_id=step.id,
                                    exam_task_id=exam_id,
                                    position=task_position,
                                )
                                for task_position, exam_id in enumerate(ids, 1)
                            ]
                        )
                await self.db.flush()
            snapshot = await self._snapshot(plan)
            await self.db.commit()
            return snapshot
        except Exception:
            await self.db.rollback()
            raise

    async def get(self, user_id: int, plan_id: int) -> DailyPlanResponse:
        plan = await self.db.scalar(
            select(DailyPlan).where(
                DailyPlan.id == plan_id, DailyPlan.user_id == user_id
            )
        )
        if plan is None:
            raise DailyPlanNotFoundError("Daily plan not found")
        return await self._snapshot(plan)

    async def complete_step(
        self, user_id: int, plan_id: int, step_id: int
    ) -> DailyPlanResponse:
        try:
            row = (
                await self.db.execute(
                    select(DailyPlan, DailyPlanStep)
                    .join(DailyPlanStep, DailyPlanStep.daily_plan_id == DailyPlan.id)
                    .where(
                        DailyPlan.id == plan_id,
                        DailyPlan.user_id == user_id,
                        DailyPlanStep.id == step_id,
                    )
                    .with_for_update(of=DailyPlanStep)
                )
            ).one_or_none()
            if row is None:
                raise DailyPlanNotFoundError("Daily plan step not found")
            plan, step = row
            if step.kind not in MANUAL_STEPS:
                raise DailyPlanConflictError(
                    "Submit the task answers to complete this step"
                )
            if step.completed_at is None:
                step.completed_at = utc_now()
                await self.db.flush()
            snapshot = await self._snapshot(plan)
            await self.db.commit()
            return snapshot
        except Exception:
            await self.db.rollback()
            raise

    async def _require_completed_audit(self, user_id: int) -> None:
        status = await self.db.scalar(
            select(Audit.status).where(Audit.user_id == user_id)
        )
        if status is not None and status != "completed":
            status = (await AuditService(self.db).get_current_audit(user_id))["status"]
        if status != "completed":
            raise DailyPlanConflictError(
                "Complete the audit before getting a daily plan"
            )

    async def _find_today(self, user_id: int, day: date) -> DailyPlan | None:
        return await self.db.scalar(
            select(DailyPlan).where(
                DailyPlan.user_id == user_id, DailyPlan.study_date == day
            )
        )

    async def _propose(
        self, user_id: int, minutes: int, now: datetime
    ) -> DailyPlanPreview:
        if minutes not in (15, 30, 60):
            raise InvalidDailyPlanError(
                "Daily plan budget must be 15, 30 or 60 minutes"
            )
        completed = await self.db.execute(
            select(
                DailyPlanStep.lesson,
                DailyPlanStep.source_attempt_id,
                DailyPlanStep.error_positions,
                DailyPlanStep.completed_at,
                Task.task_type,
            )
            .join(DailyPlan, DailyPlan.id == DailyPlanStep.daily_plan_id)
            .outerjoin(TaskAttempt, TaskAttempt.id == DailyPlanStep.source_attempt_id)
            .outerjoin(Task, Task.id == TaskAttempt.task_id)
            .where(DailyPlan.user_id == user_id, DailyPlanStep.completed_at <= now)
        )
        lesson_ids = set()
        reviewed_errors = set()
        error_followups = {}
        for lesson, attempt_id, positions, completed_at, task_type in completed:
            if lesson is not None:
                lesson_ids.add(lesson["id"])
            if attempt_id is not None:
                reviewed_errors.update(
                    (attempt_id, position) for position in positions or ()
                )
                if task_type is not None:
                    error_followups[task_type] = max(
                        completed_at, error_followups.get(task_type, completed_at)
                    )
        return await DailyPlanService(self.db).preview(
            user_id,
            minutes=minutes,
            as_of=now,
            review_after=REVIEW_INTERVAL,
            completed_lesson_ids=lesson_ids,
            reviewed_errors=reviewed_errors,
            error_followups=error_followups,
        )

    async def _preview_response(
        self, user_id: int, day: date, proposal: DailyPlanPreview
    ) -> DailyPlanResponse:
        exam_ids = {
            exam_id
            for step in proposal.steps
            if step.kind not in MANUAL_STEPS
            for group in step.groups
            for exam_id in group.exam_task_ids
        }
        exams = {
            exam.id: exam
            for exam in await self.db.scalars(
                select(ExamTask).where(ExamTask.id.in_(exam_ids))
            )
        }
        errors = await self._error_answers(
            user_id,
            {
                step.source_attempt_id
                for step in proposal.steps
                if step.source_attempt_id is not None
            },
        )
        steps = [
            DailyStepResponse(
                kind=step.kind,
                minutes=step.minutes,
                lesson=step.lesson,
                items=[
                    DailyTaskResponse(
                        task_id=exams[exam_id].task_id,
                        exam_task_id=exam_id,
                        exam_number=exams[exam_id].exam_number,
                    )
                    for group in step.groups
                    for exam_id in group.exam_task_ids
                    if step.kind not in MANUAL_STEPS
                ],
                errors=[
                    errors[(step.source_attempt_id, position)]
                    for position in step.error_positions
                    if (step.source_attempt_id, position) in errors
                ],
            )
            for step in proposal.steps
        ]
        return DailyPlanResponse(
            study_date=day,
            status="preview",
            budget_minutes=proposal.budget_minutes,
            estimated_minutes=proposal.estimated_minutes,
            completed_steps=0,
            steps=steps,
        )

    async def _snapshot(self, plan: DailyPlan) -> DailyPlanResponse:
        steps = (
            await self.db.scalars(
                select(DailyPlanStep)
                .where(DailyPlanStep.daily_plan_id == plan.id)
                .order_by(DailyPlanStep.position)
            )
        ).all()
        rows = await self.db.execute(
            select(DailyPlanTask, ExamTask, ExamTaskResult.id)
            .join(DailyPlanStep, DailyPlanStep.id == DailyPlanTask.step_id)
            .join(ExamTask, ExamTask.id == DailyPlanTask.exam_task_id)
            .outerjoin(TaskAttempt, TaskAttempt.daily_plan_task_id == DailyPlanTask.id)
            .outerjoin(ExamTaskResult, ExamTaskResult.attempt_id == TaskAttempt.id)
            .where(DailyPlanStep.daily_plan_id == plan.id)
            .order_by(DailyPlanTask.position)
        )
        items = defaultdict(list)
        for task, exam, graded_result in rows:
            items[task.step_id].append(
                DailyTaskResponse(
                    daily_plan_task_id=task.id,
                    task_id=exam.task_id,
                    exam_task_id=exam.id,
                    exam_number=exam.exam_number,
                    is_answered=graded_result is not None,
                )
            )
        errors = await self._error_answers(
            plan.user_id,
            {
                step.source_attempt_id
                for step in steps
                if step.source_attempt_id is not None
            },
        )
        result = []
        for step in steps:
            tasks = items[step.id]
            completed = (
                step.completed_at is not None
                if step.kind in MANUAL_STEPS
                else bool(tasks) and all(task.is_answered for task in tasks)
            )
            result.append(
                DailyStepResponse(
                    id=step.id,
                    kind=step.kind,
                    minutes=step.minutes,
                    lesson=step.lesson,
                    items=tasks,
                    is_completed=completed,
                    errors=[
                        errors[(step.source_attempt_id, position)]
                        for position in step.error_positions or []
                        if (step.source_attempt_id, position) in errors
                    ],
                )
            )
        completed = sum(step.is_completed for step in result)
        return DailyPlanResponse(
            id=plan.id,
            study_date=plan.study_date,
            status="completed" if completed == len(result) else "in_progress",
            budget_minutes=plan.budget_minutes,
            estimated_minutes=sum(step.minutes for step in result),
            completed_steps=completed,
            steps=result,
        )

    async def _error_answers(
        self, user_id: int, attempt_ids: set[int]
    ) -> dict[tuple[int, int], DailyErrorResponse]:
        if not attempt_ids:
            return {}
        rows = await self.db.execute(
            select(
                TaskAttempt.id,
                TaskItem,
                TaskItemAnswer.answer,
                TaskItemAnswer.is_correct,
            )
            .join(ExamTaskResult, ExamTaskResult.attempt_id == TaskAttempt.id)
            .join(TaskItem, TaskItem.exam_task_id == ExamTaskResult.exam_task_id)
            .outerjoin(
                TaskItemAnswer,
                (TaskItemAnswer.exam_task_result_id == ExamTaskResult.id)
                & (TaskItemAnswer.task_item_id == TaskItem.id),
            )
            .where(TaskAttempt.user_id == user_id, TaskAttempt.id.in_(attempt_ids))
            .order_by(TaskAttempt.id, TaskItem.position)
        )
        positions = defaultdict(int)
        errors = {}
        for attempt_id, item, answer, is_correct in rows:
            positions[attempt_id] += 1
            if answer is not None and is_correct is False:
                errors[attempt_id, positions[attempt_id]] = DailyErrorResponse(
                    task_id=item.task_id,
                    exam_task_id=item.exam_task_id,
                    task_item_id=item.id,
                    answer=answer,
                    correct_answers=item.correct_answers or [],
                )
        return errors
