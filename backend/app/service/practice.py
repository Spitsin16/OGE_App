"""Whole groups and practice priorities shared by both selection flows."""

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import groupby
from math import ceil

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from backend.app.models.task import (
    ExamTask,
    Task,
    TaskContentSource,
    TaskItem,
    TaskMaterial,
)
from backend.app.scoring.calculator import SkillScore
from backend.app.scoring.closed_adapter import CLOSED_TASK_TYPES
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.content_identity import content_identity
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


def usable_audio_reference():
    # Playback resolves the physical file and symlinks under the media root.
    return and_(
        TaskMaterial.material_type == "audio",
        TaskMaterial.file_path.like("media/%"),
        TaskMaterial.file_path.regexp_match(r"/[^/]*[^/[:space:]]$"),
        ~TaskMaterial.file_path.regexp_match(r"/\.{1,2}(/|$)"),
    )


async def load_closed_groups(
    db: AsyncSession, *, require_complete: bool = False
) -> list[TaskGroup]:
    audio = (
        select(
            TaskMaterial.task_id,
            func.count().label("files"),
            func.count(TaskMaterial.duration_seconds).label("measured_files"),
            func.sum(TaskMaterial.duration_seconds).label("seconds"),
        )
        .where(usable_audio_reference())
        .group_by(TaskMaterial.task_id)
        .subquery()
    )
    is_listening = Task.task_type.in_(AUDIO_FALLBACK_MINUTES)
    # Aggregate positions once, including broken rows. Filtering them out
    # before the join would make a damaged group look complete.
    items = (
        select(
            TaskItem.exam_task_id,
            func.count().label("positions"),
            func.bool_and(
                (TaskItem.task_id == ExamTask.task_id)
                & (TaskItem.exam_number == ExamTask.exam_number)
                & func.array_position(TaskItem.correct_answers, None).is_(None)
                & func.coalesce(
                    func.array_to_string(TaskItem.correct_answers, " "), ""
                ).regexp_match(r"\S")
            ).label("valid"),
        )
        .join(ExamTask, ExamTask.id == TaskItem.exam_task_id)
        .group_by(TaskItem.exam_task_id)
        .subquery()
    )
    rows = await db.execute(
        select(
            Task.id.label("task_id"),
            Task.task_type,
            ExamTask.id.label("exam_task_id"),
            ExamTask.exam_number,
            TaskContentSource,
            items.c.positions,
            items.c.valid,
            audio.c.files,
            audio.c.measured_files,
            audio.c.seconds,
        )
        .join(ExamTask, ExamTask.task_id == Task.id)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .outerjoin(items, items.c.exam_task_id == ExamTask.id)
        .options(load_only(TaskContentSource.task_id, TaskContentSource.content_sha256))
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
        if (
            require_complete
            and tuple(row.exam_number for row in entries) != spec.numbers
        ):
            continue
        if not all(
            row.valid
            and row.positions == spec.positions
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
                audio_minutes = max(audio_minutes, AUDIO_FALLBACK_MINUTES[task_type])
            minutes = max(minutes, audio_minutes)
        try:
            content_key = content_identity(task_id, group.TaskContentSource)[0]
        except ValueError:
            continue
        groups.append(
            TaskGroup(
                task_id,
                task_type,
                tuple(row.exam_task_id for row in entries),
                content_key,
                minutes,
            )
        )
    return groups


def ordered_practice(
    groups: list[TaskGroup],
    *,
    minutes: int,
    as_of: datetime,
    profile: Mapping[str, SkillScore],
    last_practiced: Mapping[str, datetime],
    seen_content: Mapping[str, datetime],
    coverage_after: timedelta = COVERAGE_INTERVAL,
    pending_followups: AbstractSet[str] = frozenset(),
) -> list[TaskGroup]:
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

    return sorted(
        (group for group in groups if group.minutes <= minutes), key=practice_order
    )
