"""Estimate active time for entire sets, independently of knowledge scoring."""

from collections import defaultdict, deque
from dataclasses import replace
from datetime import datetime, timedelta
from statistics import median

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task import ExamTask, Task, TaskContentSource, TaskItem
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    LetterEvaluation,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.models.training import Training, TrainingItem
from backend.app.planning import TaskGroup, study_date
from backend.app.scoring.ai_adapter import ORAL_TYPES
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.content_identity import content_identity
from backend.app.scoring.evidence import utc

LOOKBACK = timedelta(days=90)
MAX_ATTEMPTS = 1000
MAX_SETS = 9
BASE_WEIGHT = 3
PracticeTimes = dict[str, tuple[int, ...]]


def _context(row):
    if row.mode == AttemptMode.training:
        return row.training_id
    if row.mode == AttemptMode.daily:
        return row.plan_id
    if row.mode in (AttemptMode.free_practice, AttemptMode.audit):
        return study_date(row.created_at)
    return None


def _measured_skill(row) -> str | None:
    if row.exam_part == "oral":
        binding = ORAL_TYPES.get(row.task_type)
        if not binding or row.exam_number != binding[0]:
            return None
        number, skill = binding
        if number == 1:
            if not row.read_aloud:
                return None
        else:
            # Interviews can be graded even with one of six recordings.
            ids = row.operation_ids
            if not isinstance(ids, list) or len(ids) != (6 if number == 2 else 1):
                return None
            if not all(isinstance(value, str) and value.strip() for value in ids):
                return None
    elif row.exam_part == "written":
        skill = row.task_type
        spec = TASK_SPECS.get(skill)
        if not spec or row.exam_number not in spec.numbers:
            return None
        if skill == "writing_35":
            if row.answered != 1 or row.scoring_basis not in (
                "rubric",
                "legacy_rubric",
            ):
                return None
        elif spec.ai or row.answered != spec.positions:
            return None
    else:
        return None
    return skill if row.max_score == TASK_SPECS[skill].max_score else None


def _completed_sets(rows) -> PracticeTimes:
    parts = defaultdict(dict)
    seen = set()
    samples = defaultdict(lambda: deque(maxlen=MAX_SETS))
    # Keep the first complete measurement per content hash. A repeat of a
    # familiar text should not make a new text appear cheaper to the planner.
    for row in reversed(rows):
        context = _context(row)
        skill = _measured_skill(row)
        if context is None or skill is None:
            continue
        try:
            key = content_identity(row.task_id, row.TaskContentSource)[0]
        except ValueError:
            continue
        if key in seen:
            continue
        # Two copies may share a hash. Never stitch their partial sets together.
        numbers = parts[row.mode, context, row.task_id]
        numbers.setdefault(row.exam_number, row.active_seconds)
        if len(numbers) != len(TASK_SPECS[skill].numbers):
            continue
        seconds = sum(numbers.values())
        if 30 <= seconds <= 10800:
            samples[skill].append(seconds)
            seen.add(key)
    return {skill: tuple(values) for skill, values in samples.items()}


def _completed_job(model, as_of):
    return and_(
        model.exam_task_result_id == ExamTaskResult.id,
        model.user_id == TaskAttempt.user_id,
        model.task_id == TaskAttempt.task_id,
        model.exam_task_id == ExamTask.id,
        model.status == "completed",
        model.scoring_finished_at <= as_of,
    )


async def load_practice_times(
    db: AsyncSession, user_id: int, *, as_of: datetime
) -> PracticeTimes:
    """One bounded query. Read durations and completeness, never answer text."""
    as_of = utc(as_of)
    answered = (
        select(func.count(TaskItemAnswer.id))
        .join(TaskItem, TaskItem.id == TaskItemAnswer.task_item_id)
        .where(
            TaskItemAnswer.exam_task_result_id == ExamTaskResult.id,
            TaskItem.task_id == Task.id,
            TaskItem.exam_task_id == ExamTask.id,
            TaskItem.exam_number == ExamTask.exam_number,
            TaskItemAnswer.answer.regexp_match(r"\S"),
            or_(TaskItemAnswer.is_correct.is_not(None), Task.task_type == "writing_35"),
        )
        .correlate(ExamTaskResult, ExamTask, Task)
        .scalar_subquery()
    )
    statement = (
        select(
            TaskAttempt.created_at,
            TaskAttempt.mode,
            TaskAttempt.task_id,
            TaskAttempt.active_seconds,
            Task.task_type,
            Task.exam_part,
            ExamTask.exam_number,
            ExamTaskResult.max_score,
            TaskContentSource,
            Training.id.label("training_id"),
            DailyPlan.id.label("plan_id"),
            answered.label("answered"),
            LetterEvaluation.scoring_basis,
            SpeechRecognitionJob.transcript.regexp_match(r"\S").label("read_aloud"),
            OralAssessment.operation_ids,
        )
        .select_from(TaskAttempt)
        .join(ExamTaskResult, ExamTaskResult.attempt_id == TaskAttempt.id)
        .join(ExamTask, ExamTask.id == ExamTaskResult.exam_task_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .options(load_only(TaskContentSource.task_id, TaskContentSource.content_sha256))
        .outerjoin(TrainingItem, TrainingItem.id == TaskAttempt.training_item_id)
        .outerjoin(
            Training,
            and_(
                Training.id == TrainingItem.training_id,
                Training.user_id == user_id,
                TrainingItem.exam_task_id == ExamTask.id,
            ),
        )
        .outerjoin(DailyPlanTask, DailyPlanTask.id == TaskAttempt.daily_plan_task_id)
        .outerjoin(DailyPlanStep, DailyPlanStep.id == DailyPlanTask.step_id)
        .outerjoin(
            DailyPlan,
            and_(
                DailyPlan.id == DailyPlanStep.daily_plan_id,
                DailyPlan.user_id == user_id,
                DailyPlanTask.exam_task_id == ExamTask.id,
            ),
        )
        .outerjoin(
            LetterEvaluation, LetterEvaluation.exam_task_result_id == ExamTaskResult.id
        )
        .outerjoin(SpeechRecognitionJob, _completed_job(SpeechRecognitionJob, as_of))
        .outerjoin(
            OralAssessment,
            and_(
                _completed_job(OralAssessment, as_of),
                OralAssessment.exam_number == ExamTask.exam_number,
            ),
        )
        .where(
            TaskAttempt.user_id == user_id,
            TaskAttempt.created_at.between(as_of - LOOKBACK, as_of),
            TaskAttempt.active_seconds.between(1, 10800),
            ExamTask.task_id == Task.id,
            ExamTaskResult.score.between(0, ExamTaskResult.max_score),
        )
        .order_by(TaskAttempt.created_at.desc(), TaskAttempt.id.desc())
        .limit(MAX_ATTEMPTS)
        .execution_options(autoflush=False)
    )
    return _completed_sets((await db.execute(statement)).all())


def _estimate(group: TaskGroup, values: tuple[int, ...]) -> int:
    base = group.minutes
    if not values or len(group.exam_task_ids) != len(
        TASK_SPECS[group.task_type].numbers
    ):
        return base
    # Discard timings outside 1/4–4 times the baseline. Limit the student's
    # median to 1/2–2 times the baseline before blending the two estimates.
    baseline_seconds = 60 * base
    samples = [
        seconds
        for seconds in values[-MAX_SETS:]
        if baseline_seconds / 4 <= seconds <= baseline_seconds * 4
    ]
    if not samples:
        return base
    personal = min(2 * base, max(base / 2, median(samples) / 60))
    n = len(samples)
    estimate = (base * BASE_WEIGHT + personal * n) / (BASE_WEIGHT + n)
    return int(estimate + 0.5)


def personalize_minutes(
    groups: list[TaskGroup], times: PracticeTimes
) -> list[TaskGroup]:
    """Blend recent whole-set medians with three baseline observations."""
    adjusted = []
    for group in groups:
        estimate = _estimate(group, times.get(group.task_type, ()))
        minutes = max(group.minimum_minutes, estimate)
        adjusted.append(
            group if minutes == group.minutes else replace(group, minutes=minutes)
        )
    return adjusted
