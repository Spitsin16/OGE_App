"""Read-only, internal bridge from committed PostgreSQL results to scoring."""
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import groupby

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.audit import Audit, AuditItem
from backend.app.models.task import ExamTask, Task, TaskContentSource, TaskItem
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt, TaskItemAnswer

from .calculator import KnowledgeProfile, calculate_profile
from .closed_adapter import (
    CLOSED_TASK_TYPES,
    InvalidClosedEvidence,
    closed_attempt_evidence,
)
from .config import DEFAULT_CONFIG, ScoringConfig
from .evidence import AttemptEvidence, utc


async def load_closed_evidence(
    db: AsyncSession, user_id: int, *, as_of: datetime
) -> tuple[AttemptEvidence, ...]:
    """One SELECT, no flush/commit or scoring persistence.

    Call from a dedicated read session (no pending or uncommitted writes).
    A single statement reads one consistent database snapshot. Attempts with no
    result and non-closed task types do not belong to this integration stage.
    Invalid joined data fails closed instead of silently distorting the profile.
    """
    if type(user_id) is not int or user_id < 1:
        raise ValueError("user_id must be a positive integer")
    as_of = utc(as_of)
    if db.new or db.dirty or db.deleted:
        raise ValueError("scoring preview requires a clean read session")
    # Detect unrelated extra answer rows that the position join cannot see.
    answer_count = (
        select(func.count(TaskItemAnswer.id))
        .where(TaskItemAnswer.exam_task_result_id == ExamTaskResult.id)
        .correlate(ExamTaskResult)
        .scalar_subquery()
    )
    statement = (
        select(TaskAttempt, ExamTaskResult, Task, ExamTask, TaskContentSource,
               TaskItem, TaskItemAnswer, answer_count)
        .select_from(TaskAttempt)
        .join(ExamTaskResult, ExamTaskResult.attempt_id == TaskAttempt.id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .join(ExamTask, ExamTask.id == ExamTaskResult.exam_task_id)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .outerjoin(TaskItem, TaskItem.exam_task_id == ExamTask.id)
        .outerjoin(TaskItemAnswer, and_(
            TaskItemAnswer.exam_task_result_id == ExamTaskResult.id,
            TaskItemAnswer.task_item_id == TaskItem.id,
        ))
        .where(TaskAttempt.user_id == user_id, TaskAttempt.created_at <= as_of,
               Task.exam_part == "written", Task.task_type.in_(CLOSED_TASK_TYPES))
        .order_by(TaskAttempt.id, TaskItem.position)
        .execution_options(autoflush=False, populate_existing=True)
    )
    rows = (await db.execute(statement)).all()
    evidence = []
    for _, grouped in groupby(rows, key=lambda row: row[0].id):
        records = list(grouped)
        attempt, result, task, exam_task, source, _, _, count = records[0]
        items = [row[5] for row in records if row[5] is not None]
        answers = [row[6] for row in records if row[6] is not None]
        if len(answers) != count:
            raise InvalidClosedEvidence(f"attempt {attempt.id}: unrelated answer row")
        evidence.append(closed_attempt_evidence(
            user_id=user_id, attempt=attempt, result=result, task=task,
            exam_task=exam_task, items=items, answers=answers, content_source=source,
        ))
    return tuple(evidence)


async def load_completed_audit(
    db: AsyncSession, user_id: int, *, as_of: datetime,
) -> tuple[datetime | None, frozenset[int]]:
    """Audit membership is the actual linked attempt, not its source mode.

    The AI quota is not evidence that an attempt fulfilled an audit item.
    Only a completed audit visible at as_of is a baseline.
    """
    rows = (await db.execute(
        select(Audit.completed_at, AuditItem.attempt_id)
        .outerjoin(AuditItem, AuditItem.audit_id == Audit.id)
        .where(Audit.user_id == user_id, Audit.status == "completed", Audit.completed_at <= utc(as_of))
        .execution_options(autoflush=False)
    )).all()
    if not rows:
        return None, frozenset()
    return rows[0][0], frozenset(attempt_id for _, attempt_id in rows if attempt_id is not None)


@dataclass(frozen=True, slots=True)
class ClosedHistory:
    evidence: tuple[AttemptEvidence, ...]
    audit_completed_at: datetime | None
    audit_attempt_ids: frozenset[int]


async def load_closed_history(
    db: AsyncSession, user_id: int, *, as_of: datetime,
) -> ClosedHistory:
    """Share the same audit baseline between both profiles and the daily plan."""
    evidence = await load_closed_evidence(db, user_id, as_of=as_of)
    completed_at, audit_ids = await load_completed_audit(db, user_id, as_of=as_of)
    if completed_at is not None:
        evidence = tuple(
            replace(ev, audit_observation=ev.attempt_id in audit_ids)
            for ev in evidence
        )
    return ClosedHistory(evidence, completed_at, audit_ids)


async def calculate_closed_profile(
    db: AsyncSession, user_id: int, *, as_of: datetime,
    config: ScoringConfig = DEFAULT_CONFIG,
) -> KnowledgeProfile:
    """Internal preview only: writing and speaking are intentionally unassessed."""
    history = await load_closed_history(db, user_id, as_of=as_of)
    return calculate_profile(
        user_id, history.evidence, as_of=as_of, config=config,
        audit_completed_at=history.audit_completed_at,
    )
