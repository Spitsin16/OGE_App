from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.task import TaskOneNumberRequest
from backend.app.service.tasks import TaskService

router = APIRouter(prefix="/get_task", tags=["get_task"])
Database = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("/tasks/{task_id}")
async def get_group_task(task_id: int, db: Database, current_user: CurrentUser):
    service = TaskService(db)

    return await service.get_group_task(task_id, current_user.id)


@router.get("/one_number")
async def get_one_number(
    data: Annotated[TaskOneNumberRequest, Depends()],
    db: Database,
    current_user: CurrentUser,
):
    service = TaskService(db)

    return await service.get_one_task(data.task_id, data.exam_task_id, current_user.id)


@router.get("/audio/{material_id}")
async def get_audio(material_id: int, db: Database, current_user: CurrentUser):
    service = TaskService(db)
    file_path = await service.get_audio_material(material_id, current_user.id)
    return FileResponse(file_path, media_type="audio/mpeg")


@router.get("/tasks_by_exam_number/{exam_number}/{exam_part}")
async def get_task_by_exam_number(
    exam_number: int, exam_part: str, db: Database, current_user: CurrentUser
):
    service = TaskService(db)

    return await service.get_exam_task_by_number(
        exam_part, exam_number, current_user.id
    )
