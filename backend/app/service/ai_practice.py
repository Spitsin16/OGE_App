"""Read-only catalog of AI tasks available to an adaptive training session."""

from sqlalchemy import String, case, cast, func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from backend.app.exceptions.exception_classes import InvalidTaskAnswersError
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.task import (
    ExamTask,
    Task,
    TaskContentSource,
    TaskItem,
    TaskMaterial,
)
from backend.app.schemas.access import AiQuotas
from backend.app.scoring.ai_adapter import ORAL_TYPES
from backend.app.scoring.content_identity import content_identity
from backend.app.service.ai_quota import FORMATS
from backend.app.service.practice import TaskGroup, usable_audio_reference
from backend.app.utils.reading_analysis import reading_text

# Initial estimates for the entire task, including preparation.
AI_MINUTES = {"writing_35": 30, "speaking_1": 4, "speaking_2": 6, "speaking_3": 5}


def _ready_interview():
    # Six distinct positions in 1..6 are enforced by the table constraints.
    # Unverified questions can be used unless they explicitly require review.
    review = cast(InterviewQuestion.source_info["requires_review"], String)
    questions = (
        select(func.count(InterviewQuestion.id))
        .where(
            InterviewQuestion.exam_task_id == ExamTask.id,
            InterviewQuestion.text.regexp_match(r"\S"),
            func.json_typeof(InterviewQuestion.source_info) == "object",
            func.coalesce(review, "false").in_(("false", "null")),
        )
        .scalar_subquery()
    )
    audio = (
        select(TaskMaterial.id)
        .where(TaskMaterial.task_id == Task.id, usable_audio_reference())
        .exists()
    )
    return (questions == 6) & audio


def _single_in_group(model):
    return (
        select(func.count(model.id))
        .where(model.task_id == Task.id)
        .correlate(Task)
        .scalar_subquery()
        == 1
    )


async def load_ai_groups(db: AsyncSession, quotas: AiQuotas) -> list[TaskGroup]:
    """Return eligible candidates without reserving or consuming a check."""
    formats = [
        ("oral", task_type, number)
        for task_type, (number, _) in ORAL_TYPES.items()
        if getattr(quotas, FORMATS["oral", number]).remaining
    ]
    if quotas.letter.remaining:
        formats.append(("written", "writing_35", 35))
    if not formats:
        return []

    # Only reading needs the body in Python. Leave other prompts, question
    # texts, instructions and source review JSON in PostgreSQL.
    statement = (
        select(
            Task.id,
            Task.task_type,
            ExamTask.id,
            case((Task.task_type == "speaking_read_aloud", TaskItem.prompt)),
            TaskContentSource,
        )
        .select_from(Task)
        .join(ExamTask, ExamTask.task_id == Task.id)
        .join(TaskItem, TaskItem.task_id == Task.id)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .options(load_only(TaskContentSource.task_id, TaskContentSource.content_sha256))
        .where(
            tuple_(Task.exam_part, Task.task_type, ExamTask.exam_number).in_(formats),
            TaskItem.exam_task_id == ExamTask.id,
            TaskItem.exam_number == ExamTask.exam_number,
            TaskItem.prompt.regexp_match(r"\S"),
            _single_in_group(ExamTask),
            _single_in_group(TaskItem),
        )
        .order_by(Task.id)
        .execution_options(autoflush=False)
    )
    if quotas.interview.remaining:
        statement = statement.where(
            or_(Task.task_type != "speaking_interview", _ready_interview())
        )

    groups = []
    for task_id, task_type, exam_id, reference, source in await db.execute(statement):
        skill = ORAL_TYPES[task_type][1] if task_type in ORAL_TYPES else "writing_35"
        try:
            if skill == "speaking_1":
                reading_text(reference)
            key = content_identity(task_id, source)[0]
        except (InvalidTaskAnswersError, ValueError):
            # A damaged reference or content hash must not block other groups.
            continue
        groups.append(TaskGroup(task_id, skill, (exam_id,), key, AI_MINUTES[skill]))
    return groups
