"""Internal preview of a daily plan for automatically graded written tasks."""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import (
    ExamTask,
    Task,
    TaskContentSource,
    TaskItem,
    TaskMaterial,
)
from backend.app.scoring.calculator import calculate_profile
from backend.app.scoring.closed_adapter import CLOSED_TASK_TYPES
from backend.app.scoring.closed_repository import load_closed_evidence
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.content_identity import content_identity
from backend.app.scoring.evidence import AttemptEvidence, utc
from backend.app.scoring.priority import DiagnosticSignal

# Initial estimates for comparing whole groups. Replace with measured timings when available.
MINUTES_PER_NUMBER = {
    "listening_1_4": 2,
    "listening_5": 6,
    "listening_6_11": 1,
    "reading_12": 6,
    "reading_13_19": 1,
    "grammar_20_28": 1,
    "word_formation_29_34": 1,
}
SHARED_MINUTES = {"listening_6_11": 2, "reading_13_19": 3}
SIGNAL_ORDER = {
    DiagnosticSignal.IMPROVE_SKILL: 0,
    DiagnosticSignal.COLLECT_EVIDENCE: 1,
    DiagnosticSignal.MAINTAIN: 2,
}


@dataclass(frozen=True, slots=True)
class TaskGroup:
    task_id: int
    task_type: str
    exam_task_ids: tuple[int, ...]
    content_key: str
    minutes: int


@dataclass(frozen=True, slots=True)
class PlanStep:
    kind: Literal["practice", "work_on_errors", "review"]
    groups: tuple[TaskGroup, ...]
    source_attempt_id: int | None = None

    @property
    def minutes(self) -> int:
        return sum(group.minutes for group in self.groups)


@dataclass(frozen=True, slots=True)
class DailyPlanPreview:
    budget_minutes: int
    steps: tuple[PlanStep, ...]

    @property
    def estimated_minutes(self) -> int:
        return sum(step.minutes for step in self.steps)


class DailyPlanService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def preview(
        self,
        user_id: int,
        *,
        minutes: int,
        as_of: datetime,
        review_after: timedelta,
    ) -> DailyPlanPreview:
        if minutes not in (15, 30, 60):
            raise ValueError("Daily plan budget must be 15, 30 or 60 minutes")
        if review_after <= timedelta():
            raise ValueError("Review interval must be positive")

        as_of = utc(as_of)
        evidence = await load_closed_evidence(self.db, user_id, as_of=as_of)
        groups = await self._load_catalog()
        return _build_plan(user_id, minutes, as_of, review_after, evidence, groups)

    async def _load_catalog(self) -> list[TaskGroup]:
        has_audio = (
            select(TaskMaterial.id)
            .where(
                TaskMaterial.task_id == Task.id,
                TaskMaterial.material_type == "audio",
                TaskMaterial.file_path.is_not(None),
                TaskMaterial.file_path != "",
            )
            .exists()
        )
        answerable_positions = (
            select(func.count(TaskItem.id))
            .where(
                TaskItem.exam_task_id == ExamTask.id,
                TaskItem.task_id == Task.id,
                func.cardinality(TaskItem.correct_answers) > 0,
            )
            .scalar_subquery()
        )
        rows = await self.db.execute(
            select(
                Task.id.label("task_id"),
                Task.task_type,
                ExamTask.id.label("exam_task_id"),
                ExamTask.exam_number,
                TaskContentSource,
                answerable_positions.label("answerable_positions"),
            )
            .join(ExamTask, ExamTask.task_id == Task.id)
            .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
            .where(
                Task.exam_part == "written",
                Task.task_type.in_(CLOSED_TASK_TYPES),
                (~Task.task_type.startswith("listening_") | has_audio),
            )
            .order_by(Task.id, ExamTask.exam_number)
        )
        groups = []
        for task_id, entries in groupby(rows, key=lambda row: row.task_id):
            entries = tuple(entries)
            group = entries[0]
            task_type = group.task_type
            spec = TASK_SPECS[task_type]
            if not all(
                row.answerable_positions == spec.positions
                and row.exam_number in spec.numbers
                for row in entries
            ):
                continue
            minutes = (
                SHARED_MINUTES.get(task_type, 0)
                + len(entries) * MINUTES_PER_NUMBER[task_type]
            )
            groups.append(
                TaskGroup(
                    task_id,
                    task_type,
                    tuple(row.exam_task_id for row in entries),
                    content_identity(task_id, group.TaskContentSource)[0],
                    minutes,
                )
            )
        return groups


def _build_plan(
    user_id: int,
    minutes: int,
    as_of: datetime,
    review_after: timedelta,
    evidence: tuple[AttemptEvidence, ...],
    groups: list[TaskGroup],
) -> DailyPlanPreview:
    profile = calculate_profile(user_id, evidence, as_of=as_of).by_skill
    graded = sorted(
        (result for result in evidence if result.accuracy is not None),
        key=lambda result: (result.received_at, result.attempt_id),
    )
    latest_by_position = {
        (result.group_key, result.exam_number, position.position): (
            result,
            position.score,
        )
        for result in graded
        for position in result.positions
    }
    seen_content = {result.group_key for result in graded}
    oldest = datetime.min.replace(tzinfo=UTC)

    def practice_order(group: TaskGroup):
        skill = profile[group.task_type]
        spec = TASK_SPECS[group.task_type]
        return (
            group.content_key in seen_content,
            SIGNAL_ORDER[skill.signal],
            skill.last_evidence_at or oldest,
            -len(spec.numbers) * spec.max_score,
            group.task_id,
        )

    ordered = sorted(groups, key=practice_order)
    first = next((group for group in ordered if group.minutes <= minutes), None)
    if first is None:
        return DailyPlanPreview(minutes, ())

    remaining = minutes - first.minutes
    practice = [first]
    kinds = Counter([first.task_type])
    selected = {first.content_key}
    other_steps = []
    group_by_task_id = {group.task_id: group for group in groups}

    recent_errors = sorted(
        {result for result, score in latest_by_position.values() if score == 0},
        key=lambda result: (result.received_at, result.attempt_id),
        reverse=True,
    )
    for result in recent_errors:
        group = group_by_task_id.get(result.task_id)
        if (
            group is not None
            and group.content_key not in selected
            and group.minutes <= remaining
        ):
            other_steps.append(PlanStep("work_on_errors", (group,), result.attempt_id))
            selected.add(group.content_key)
            remaining -= group.minutes
            break

    due = {
        skill.skill
        for skill in profile.values()
        if skill.signal is DiagnosticSignal.MAINTAIN
        and skill.last_evidence_at is not None
        and as_of - skill.last_evidence_at >= review_after
    }
    review = next(
        (
            group
            for group in ordered
            if group.task_type in due
            and group.content_key not in selected
            and group.minutes <= remaining
        ),
        None,
    )
    if review is not None:
        other_steps.append(PlanStep("review", (review,)))
        selected.add(review.content_key)
        remaining -= review.minutes

    while remaining:
        candidates = [
            group
            for group in ordered
            if group.content_key not in selected and group.minutes <= remaining
        ]
        if not candidates:
            break
        group = min(
            candidates,
            key=lambda group: (
                group.content_key in seen_content,
                kinds[group.task_type],
            ),
        )
        practice.append(group)
        kinds[group.task_type] += 1
        selected.add(group.content_key)
        remaining -= group.minutes

    return DailyPlanPreview(
        minutes, (PlanStep("practice", tuple(practice)), *other_steps)
    )
