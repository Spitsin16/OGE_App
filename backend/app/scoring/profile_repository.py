"""Internal profile preview combining committed written and oral evidence."""

from dataclasses import replace
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task import ExamTask, Task, TaskContentSource
from backend.app.models.task_attempt import (
    ExamTaskResult,
    LetterEvaluation,
    TaskAttempt,
)

from .ai_adapter import letter_evidence, oral_evidence
from .calculator import KnowledgeProfile, calculate_profile
from .closed_repository import load_closed_evidence, load_completed_audit
from .config import DEFAULT_CONFIG, ScoringConfig
from .evidence import utc


async def calculate_knowledge_profile(
    db: AsyncSession,
    user_id: int,
    *,
    as_of: datetime,
    config: ScoringConfig = DEFAULT_CONFIG,
) -> KnowledgeProfile:
    """Calculate on demand without mutating results or requiring a saved profile."""
    as_of = utc(as_of)
    evidence = list(await load_closed_evidence(db, user_id, as_of=as_of))
    completed_at, audit_ids = await load_completed_audit(db, user_id, as_of=as_of)
    if completed_at is not None:
        evidence = [replace(ev, audit_observation=ev.attempt_id in audit_ids) for ev in evidence]
    letter_rows = await db.execute(
        select(
            LetterEvaluation,
            TaskAttempt,
            ExamTaskResult,
            Task,
            ExamTask,
            TaskContentSource,
        )
        .select_from(LetterEvaluation)
        .join(ExamTaskResult, ExamTaskResult.id == LetterEvaluation.exam_task_result_id)
        .join(TaskAttempt, TaskAttempt.id == ExamTaskResult.attempt_id)
        .join(Task, Task.id == TaskAttempt.task_id)
        .join(ExamTask, ExamTask.id == ExamTaskResult.exam_task_id)
        .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
        .where(TaskAttempt.user_id == user_id, TaskAttempt.created_at <= as_of)
        .execution_options(autoflush=False, populate_existing=True)
    )
    for row in letter_rows:
        observation = letter_evidence(*row)
        if completed_at is not None:
            observation = replace(observation, audit_observation=observation.attempt_id in audit_ids)
        evidence.append(observation)

    for job_model in (SpeechRecognitionJob, OralAssessment):
        oral_rows = await db.execute(
            select(
                job_model,
                Task,
                ExamTask,
                TaskContentSource,
                ExamTaskResult,
                TaskAttempt,
            )
            .select_from(job_model)
            .join(Task, Task.id == job_model.task_id)
            .join(ExamTask, ExamTask.id == job_model.exam_task_id)
            .outerjoin(TaskContentSource, TaskContentSource.task_id == Task.id)
            .outerjoin(
                ExamTaskResult, ExamTaskResult.id == job_model.exam_task_result_id
            )
            .outerjoin(TaskAttempt, TaskAttempt.id == ExamTaskResult.attempt_id)
            .where(job_model.user_id == user_id, job_model.created_at <= as_of)
            .execution_options(autoflush=False, populate_existing=True)
        )
        for row in oral_rows:
            observation = oral_evidence(*row, as_of=as_of)
            if observation is not None:
                if completed_at is not None:
                    # Oral scoring IDs are synthetic; use the actual attempt FK.
                    attempt = row[-1]
                    observation = replace(observation, audit_observation=attempt is not None and attempt.id in audit_ids)
                evidence.append(observation)

    return calculate_profile(user_id, evidence, as_of=as_of, config=config,
                             audit_completed_at=completed_at)
