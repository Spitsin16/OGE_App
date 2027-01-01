"""Internal preview of a daily plan for automatically graded written tasks."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from math import ceil
from pathlib import Path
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
from backend.app.schemas.theory import (
    THEORY_CATALOG_PATH,
    TheoryLesson,
    load_theory_lessons,
)
from backend.app.scoring.calculator import SkillScore, calculate_profile
from backend.app.scoring.closed_adapter import CLOSED_TASK_TYPES
from backend.app.scoring.closed_repository import load_closed_history
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.content_identity import content_identity
from backend.app.scoring.evidence import Assistance, AttemptEvidence, utc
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
AUDIO_FALLBACK_MINUTES = {"listening_1_4": 9, "listening_5": 10, "listening_6_11": 8}
AUDIO_RESPONSE_BUFFER_SECONDS = 30
ERROR_REVIEW_MINUTES = 3
ERROR_REVIEW_MAX_POSITIONS = 2
COVERAGE_INTERVAL = timedelta(days=7)

SHARED_MINUTES = {"listening_6_11": 2, "reading_13_19": 3}
# Tie-break after coverage, fresh content and follow-ups. Equal ranks let
# recency and exam weight decide within each group of diagnostic actions.
SIGNAL_ORDER = {
    DiagnosticSignal.RECOVER_SKILL: 0,
    DiagnosticSignal.IMPROVE_SKILL: 0,
    DiagnosticSignal.VALIDATE_SKILL: 1,
    DiagnosticSignal.VERIFY_PROGRESS: 1,
    DiagnosticSignal.REFRESH_EVIDENCE: 1,
    DiagnosticSignal.COLLECT_EVIDENCE: 1,
    DiagnosticSignal.CONSOLIDATE_SKILL: 2,
    DiagnosticSignal.MAINTAIN: 3,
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
    kind: Literal["theory", "practice", "work_on_errors", "review"]
    groups: tuple[TaskGroup, ...] = ()
    source_attempt_id: int | None = None
    error_positions: tuple[int, ...] = ()
    lesson: TheoryLesson | None = None

    @property
    def minutes(self) -> int:
        if self.lesson is not None:
            return self.lesson.estimated_minutes
        if self.kind == "work_on_errors":
            return ERROR_REVIEW_MINUTES
        return sum(group.minutes for group in self.groups)


@dataclass(frozen=True, slots=True)
class DailyPlanPreview:
    budget_minutes: int
    steps: tuple[PlanStep, ...]

    @property
    def estimated_minutes(self) -> int:
        return sum(step.minutes for step in self.steps)


class DailyPlanService:
    def __init__(
        self, db: AsyncSession, *, theory_catalog_path: Path = THEORY_CATALOG_PATH
    ):
        self.db = db
        self.theory_catalog_path = theory_catalog_path

    async def preview(
        self,
        user_id: int,
        *,
        minutes: int,
        as_of: datetime,
        review_after: timedelta,
        coverage_after: timedelta = COVERAGE_INTERVAL,
        completed_lesson_ids: AbstractSet[str] = frozenset(),
        reviewed_errors: AbstractSet[tuple[int, int]] = frozenset(),
        error_followups: Mapping[str, datetime] | None = None,
    ) -> DailyPlanPreview:
        if minutes not in (15, 30, 60):
            raise ValueError("Daily plan budget must be 15, 30 or 60 minutes")
        if review_after <= timedelta() or coverage_after <= timedelta():
            raise ValueError("Planning intervals must be positive")

        as_of = utc(as_of)
        history = await load_closed_history(self.db, user_id, as_of=as_of)
        groups = await self._load_catalog()
        return _build_plan(
            user_id,
            minutes,
            as_of,
            review_after,
            history.evidence,
            groups,
            coverage_after,
            audit_completed_at=history.audit_completed_at,
            lessons=load_theory_lessons(self.theory_catalog_path),
            completed_lesson_ids=completed_lesson_ids,
            reviewed_errors=reviewed_errors,
            error_followups=error_followups,
        )

    async def _load_catalog(self) -> list[TaskGroup]:
        audio = (
            select(
                TaskMaterial.task_id,
                func.count().label("files"),
                func.count(TaskMaterial.duration_seconds).label("measured_files"),
                func.sum(TaskMaterial.duration_seconds).label("seconds"),
            )
            .where(
                TaskMaterial.material_type == "audio",
                TaskMaterial.file_path.is_not(None),
                TaskMaterial.file_path != "",
            )
            .group_by(TaskMaterial.task_id)
            .subquery()
        )
        is_listening = Task.task_type.in_(AUDIO_FALLBACK_MINUTES)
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
                audio.c.files,
                audio.c.measured_files,
                audio.c.seconds,
            )
            .join(ExamTask, ExamTask.task_id == Task.id)
            .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
            .outerjoin(audio, audio.c.task_id == Task.id)
            .where(
                Task.exam_part == "written",
                Task.task_type.in_(CLOSED_TASK_TYPES),
                (~is_listening | audio.c.files.is_not(None)),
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
            if task_type in AUDIO_FALLBACK_MINUTES:
                seconds = (group.seconds or 0) + AUDIO_RESPONSE_BUFFER_SECONDS
                audio_minutes = ceil(seconds / 60)
                if group.measured_files < group.files:
                    audio_minutes = max(
                        audio_minutes, AUDIO_FALLBACK_MINUTES[task_type]
                    )
                minutes = max(minutes, audio_minutes)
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


def _due_review_types(as_of, review_after, profile, last_practiced):
    due = set()
    for task_type, last_seen in last_practiced.items():
        if as_of - last_seen < review_after:
            continue
        skill = profile[task_type]
        # A stale assessment warrants a review only if mastery was confirmed.
        if skill.signal is DiagnosticSignal.MAINTAIN or (
            skill.signal is DiagnosticSignal.REFRESH_EVIDENCE
            and skill.assessment_signal is DiagnosticSignal.MAINTAIN
        ):
            due.add(task_type)
    return due


def _choose_lesson(
    lessons: tuple[TheoryLesson, ...],
    completed: AbstractSet[str],
    profile: Mapping[str, SkillScore],
    practice_type: str,
    minutes: int,
) -> TheoryLesson | None:
    next_by_type = {}
    studied = Counter()
    for lesson in sorted(lessons, key=lambda lesson: lesson.position):
        if lesson.id in completed:
            studied[lesson.task_type] += 1
        else:
            next_by_type.setdefault(lesson.task_type, lesson)

    return min(
        (
            lesson
            for lesson in next_by_type.values()
            if lesson.estimated_minutes <= minutes
        ),
        key=lambda lesson: (
            studied[lesson.task_type],
            SIGNAL_ORDER[profile[lesson.task_type].signal],
            lesson.task_type != practice_type,
            lesson.position,
            lesson.id,
        ),
        default=None,
    )


def _build_plan(
    user_id: int,
    minutes: int,
    as_of: datetime,
    review_after: timedelta,
    evidence: tuple[AttemptEvidence, ...],
    groups: list[TaskGroup],
    coverage_after: timedelta = COVERAGE_INTERVAL,
    *,
    audit_completed_at: datetime | None = None,
    lessons: tuple[TheoryLesson, ...] = (),
    completed_lesson_ids: AbstractSet[str] = frozenset(),
    reviewed_errors: AbstractSet[tuple[int, int]] = frozenset(),
    error_followups: Mapping[str, datetime] | None = None,
) -> DailyPlanPreview:
    profile = calculate_profile(
        user_id, evidence, as_of=as_of, audit_completed_at=audit_completed_at
    ).by_skill
    graded = sorted(
        (
            result
            for result in evidence
            if result.received_at <= as_of and result.accuracy is not None
        ),
        key=lambda result: (result.received_at, result.attempt_id),
    )
    last_practiced = {}
    first_by_content = {}
    latest_by_position = {}
    for result in graded:
        last_practiced[result.task_type] = result.received_at
        first_by_content.setdefault(result.group_key, result)
        for position in result.positions:
            key = (result.group_key, result.exam_number, position.position)
            latest_by_position[key] = (result, position)

    pending_followups = dict(error_followups or {})
    for result in first_by_content.values():
        reviewed_at = pending_followups.get(result.task_type)
        if (
            reviewed_at is not None
            and result.submitted_at > reviewed_at
            and result.assistance not in (Assistance.ASSISTED, Assistance.SOLUTION_SEEN)
        ):
            del pending_followups[result.task_type]

    seen_content = {result.group_key: result.received_at for result in graded}
    oldest = datetime.min.replace(tzinfo=UTC)

    def practice_order(group: TaskGroup):
        skill = profile[group.task_type]
        spec = TASK_SPECS[group.task_type]
        last_seen = last_practiced.get(group.task_type, oldest)
        overdue = as_of - last_seen >= coverage_after
        return (
            not overdue,
            last_seen if overdue else as_of,
            group.content_key in seen_content,
            group.task_type not in pending_followups,
            SIGNAL_ORDER[skill.signal],
            skill.last_evidence_at or oldest,
            -len(spec.numbers) * spec.max_score,
            seen_content.get(group.content_key, oldest),
            group.task_id,
        )

    ordered = sorted(
        (group for group in groups if group.minutes <= minutes), key=practice_order
    )
    if not ordered:
        return DailyPlanPreview(minutes, ())

    earliest = min(last_practiced.get(group.task_type, oldest) for group in ordered)
    overdue_types = {
        group.task_type
        for group in ordered
        if last_practiced.get(group.task_type, oldest) == earliest
        and as_of - earliest >= coverage_after
    }
    fresh = [group for group in ordered if group.content_key not in seen_content]
    needs_revisit = overdue_types - {group.task_type for group in fresh}
    anchors = [
        group
        for group in ordered
        if group.content_key not in seen_content or group.task_type in needs_revisit
    ] or ordered
    best_by_type = {}
    shortest_by_type = {}
    for group in anchors:
        best_by_type.setdefault(group.task_type, group)
        previous = shortest_by_type.get(group.task_type)
        if previous is None or group.minutes < previous.minutes:
            shortest_by_type[group.task_type] = group
    shortlist = tuple(
        dict.fromkeys([*best_by_type.values(), *shortest_by_type.values()])
    )

    due = _due_review_types(as_of, review_after, profile, last_practiced)

    wrong_by_attempt = defaultdict(list)
    for result, position in latest_by_position.values():
        if (
            position.score == 0
            and (result.attempt_id, position.position) not in reviewed_errors
        ):
            wrong_by_attempt[result].append(position.position)
    group_by_task_id = {group.task_id: group for group in groups}
    errors = []
    for result in sorted(
        wrong_by_attempt,
        key=lambda result: (result.received_at, result.attempt_id),
        reverse=True,
    ):
        group = group_by_task_id.get(result.task_id)
        if group is not None:
            positions = tuple(
                sorted(wrong_by_attempt[result])[:ERROR_REVIEW_MAX_POSITIONS]
            )
            errors.append(
                PlanStep("work_on_errors", (group,), result.attempt_id, positions)
            )

    def value(steps: tuple[PlanStep, ...]):
        by_kind = {step.kind: step for step in steps}
        practice_groups = by_kind["practice"].groups
        practice_types = {group.task_type for group in practice_groups}
        follows_review = any(
            group.task_type in pending_followups
            and group.content_key not in seen_content
            for group in practice_groups
        )
        review = by_kind.get("review")
        exercised = practice_types | (
            {group.task_type for group in review.groups} if review else set()
        )
        theory = by_kind.get("theory")
        return (
            bool(exercised & overdue_types),
            follows_review,
            theory is not None and theory.lesson.task_type in practice_types,
            review is not None,
            theory is not None,
            "work_on_errors" in by_kind,
        )

    options = (
        _compose_plan(
            minutes,
            anchor,
            ordered,
            fresh,
            due if allow_review else set(),
            errors,
            lessons,
            completed_lesson_ids,
            profile,
        )
        for anchor in shortlist
        for allow_review in ((True, False) if lessons and due else (True,))
    )
    return DailyPlanPreview(minutes, max(options, key=value))


def _compose_plan(
    minutes: int,
    first: TaskGroup,
    ordered: list[TaskGroup],
    fresh: list[TaskGroup],
    due: set[str],
    errors: list[PlanStep],
    lessons: tuple[TheoryLesson, ...],
    completed_lesson_ids: AbstractSet[str],
    profile: Mapping[str, SkillScore],
) -> tuple[PlanStep, ...]:
    review = None
    if first.task_type in due:
        other = next(
            (
                group
                for group in fresh
                if group.task_type != first.task_type
                and group.content_key != first.content_key
                and first.minutes + group.minutes <= minutes
            ),
            None,
        )
        if other is not None:
            review, first = first, other
    if review is None:
        review = next(
            (
                group
                for group in ordered
                if group.task_type in due
                and group.task_type != first.task_type
                and group.content_key != first.content_key
                and first.minutes + group.minutes <= minutes
            ),
            None,
        )

    remaining = minutes - first.minutes
    practice = [first]
    kinds = Counter([first.task_type])
    selected = {first.content_key}
    if review is not None:
        selected.add(review.content_key)
        remaining -= review.minutes

    lesson = _choose_lesson(
        lessons,
        completed_lesson_ids,
        profile,
        first.task_type,
        min(remaining, minutes // 5),
    )
    if lesson is not None:
        remaining -= lesson.estimated_minutes
        if lesson.task_type != first.task_type:
            companion = next(
                (
                    group
                    for group in fresh
                    if group.task_type == lesson.task_type
                    and group.content_key not in selected
                    and group.minutes <= remaining
                ),
                None,
            )
            if companion is not None:
                practice.append(companion)
                kinds[companion.task_type] += 1
                selected.add(companion.content_key)
                remaining -= companion.minutes

    error_step = next(
        (
            step
            for step in errors
            if step.minutes <= remaining and step.groups[0].content_key not in selected
        ),
        None,
    )
    if error_step is not None:
        selected.add(error_step.groups[0].content_key)
        remaining -= error_step.minutes

    while remaining:
        candidates = [
            group
            for group in fresh
            if group.content_key not in selected and group.minutes <= remaining
        ]
        if not candidates:
            break
        group = min(candidates, key=lambda group: kinds[group.task_type])
        practice.append(group)
        kinds[group.task_type] += 1
        selected.add(group.content_key)
        remaining -= group.minutes

    steps = []
    if lesson is not None:
        steps.append(PlanStep("theory", lesson=lesson))
    steps.append(PlanStep("practice", tuple(practice)))
    if error_step is not None:
        steps.append(error_step)
    if review is not None:
        steps.append(PlanStep("review", (review,)))
    return tuple(steps)
