"""Internal preview of a daily plan for automatically graded written tasks."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.planning import (
    COVERAGE_INTERVAL,
    DEFAULT_GOAL,
    PreparationGoal,
    TaskGroup,
    choose_groups,
    rank_groups,
    study_date,
)
from backend.app.schemas.theory import (
    THEORY_CATALOG_PATH,
    TheoryLesson,
    load_theory_lessons,
)
from backend.app.scoring.calculator import SkillScore, calculate_profile
from backend.app.scoring.closed_repository import load_closed_history
from backend.app.scoring.evidence import Assistance, AttemptEvidence, utc
from backend.app.scoring.priority import DiagnosticSignal
from backend.app.service.planning_context import personalize_practice
from backend.app.service.practice import SIGNAL_ORDER, load_closed_groups
from backend.app.service.practice_reservations import active_training_content

ERROR_REVIEW_MINUTES = 3
ERROR_REVIEW_MAX_POSITIONS = 2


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
        reserved = await active_training_content(self.db, user_id)
        groups = [
            group
            for group in await load_closed_groups(self.db)
            if group.content_key not in reserved
        ]
        goal, groups = await personalize_practice(self.db, user_id, groups, as_of=as_of)
        return _build_plan(
            user_id,
            minutes,
            as_of,
            review_after,
            history.evidence,
            groups,
            coverage_after,
            goal=goal,
            audit_completed_at=history.audit_completed_at,
            lessons=load_theory_lessons(self.theory_catalog_path),
            completed_lesson_ids=completed_lesson_ids,
            reviewed_errors=reviewed_errors,
            error_followups=error_followups,
        )


def _mastered(skill: SkillScore) -> bool:
    # A stale assessment warrants a review only if mastery was confirmed.
    return skill.signal is DiagnosticSignal.MAINTAIN or (
        skill.signal is DiagnosticSignal.REFRESH_EVIDENCE
        and skill.assessment_signal is DiagnosticSignal.MAINTAIN
    )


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
    goal: PreparationGoal = DEFAULT_GOAL,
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
    active_days = set()
    first_by_content = {}
    latest_by_position = {}
    for result in graded:
        at = result.submitted_at
        active_days.add(study_date(at))
        last_practiced[result.task_type] = max(
            at, last_practiced.get(result.task_type, at)
        )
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
    candidates = rank_groups(
        groups,
        minutes=minutes,
        as_of=as_of,
        profile=profile,
        last_practiced=last_practiced,
        active_days=active_days,
        seen_content=seen_content,
        coverage_after=coverage_after,
        goal=goal,
        pending_followups=pending_followups.keys(),
    )
    if not candidates:
        return DailyPlanPreview(minutes, ())

    # Once a format runs out of new material, allow one spaced repetition
    # of that format. New grammar should not crowd out listening forever.
    available = {c.group.task_type for c in candidates if not c.familiar}
    practice = []
    for option in candidates:
        group = option.group
        if not option.familiar:
            practice.append(option)
        elif (
            group.task_type not in available
            and as_of - seen_content[group.content_key] >= review_after
        ):
            practice.append(option)
            available.add(group.task_type)
    if not practice:
        practice = [min(candidates, key=lambda c: seen_content[c.group.content_key])]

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

    # Keep room for practice. Otherwise a 3-minute error step could prevent
    # a student with a 15-minute budget from ever seeing a 13-minute set.
    overdue = max(option.coverage_bonus for option in practice)
    practice_floor = min(
        option.group.minutes for option in practice if option.coverage_bonus == overdue
    )
    lesson = _choose_lesson(
        lessons,
        completed_lesson_ids,
        profile,
        practice[0].group.task_type,
        min(minutes - practice_floor, minutes // 5),
    )
    remaining = minutes - (lesson.estimated_minutes if lesson else 0)
    error_step = None
    if errors and remaining >= practice_floor + ERROR_REVIEW_MINUTES:
        for error in errors:
            key = error.groups[0].content_key
            if any(
                option.group.content_key != key
                and option.coverage_bonus == overdue
                and option.group.minutes <= remaining - error.minutes
                for option in practice
            ):
                error_step = error
                remaining -= error.minutes
                practice = [
                    option for option in practice if option.group.content_key != key
                ]
                break

    selected = choose_groups(practice, remaining)
    # Use the interval for this material when revisiting an old set, and
    # the interval for the skill when consolidating it with a new set.
    cutoff = as_of - review_after
    review = next(
        (
            group
            for group in selected
            if _mastered(profile[group.task_type])
            and seen_content.get(
                group.content_key, last_practiced.get(group.task_type, as_of)
            )
            <= cutoff
            and any(other.task_type != group.task_type for other in selected)
        ),
        None,
    )
    steps = []
    if lesson:
        steps.append(PlanStep("theory", lesson=lesson))
    steps.append(
        PlanStep("practice", tuple(group for group in selected if group != review))
    )
    if error_step:
        steps.append(error_step)
    if review:
        steps.append(PlanStep("review", (review,)))
    return DailyPlanPreview(minutes, tuple(steps))
