from fastapi import APIRouter, Depends
from backend.app.database import get_db
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.service.tasks import TaskService
from fastapi.responses import FileResponse
from backend.app.schemas.task import TaskOneNumberRequest

router = APIRouter(prefix="/get_task", tags=["/get_task"])

@router.get("/tasks/{task_id}")
async def get_group_task(task_id:int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)

    return await service.get_group_task(task_id)

@router.get("/one_number")
async def get_one_number(data: TaskOneNumberRequest = Depends(), db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)

    return await service.get_one_task(data.task_id, data.exam_task_id)

@router.get("/audio/{material_id}")
async def get_audio(material_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)
    file_path = await service.get_audio_material(material_id)
    return FileResponse(file_path, media_type="audio/mpeg")

@router.get("/tasks_by_exam_number/{exam_number}/{exam_part}")
async def get_task_by_exam_number(exam_number: int, exam_part:str, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)

    return await service.get_exam_task_by_number(exam_part, exam_number)