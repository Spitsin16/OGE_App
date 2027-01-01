"""Read each student's preferences and timing history at selection time."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.student_profile import StudentProfile
from backend.app.planning import PreparationGoal, TaskGroup, study_date
from backend.app.service.practice_time import load_practice_times, personalize_minutes


async def personalize_practice(
    db: AsyncSession, user_id: int, groups: list[TaskGroup], *, as_of: datetime
) -> tuple[PreparationGoal, list[TaskGroup]]:
    row = (
        await db.execute(
            select(StudentProfile.target_grade, StudentProfile.exam_date).where(
                StudentProfile.user_id == user_id
            )
        )
    ).one_or_none()
    grade, exam_date = row or (None, None)
    today = study_date(as_of)
    days = (exam_date - today).days if exam_date and exam_date >= today else None
    times = await load_practice_times(db, user_id, as_of=as_of)
    return PreparationGoal(grade, days), personalize_minutes(groups, times)
