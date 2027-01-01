from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.task import SubmitExamTaskRequest
from backend.app.service.tasks_answer import TaskAnswerService

router = APIRouter(prefix="/answer_task", tags=["answer_task"])


@router.post("/answer")
async def answer_task(
    data: SubmitExamTaskRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    service = TaskAnswerService(db)

    return await service.answer_task(
        data.task_id,
        data.exam_task_id,
        data.answers,
        current_user.id,
        training_item_id=data.training_item_id,
        audit_item_id=data.audit_item_id,
        daily_plan_task_id=data.daily_plan_task_id,
        active_seconds=data.active_seconds,
    )
