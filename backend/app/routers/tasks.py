from fastapi import APIRouter, Depends
from backend.app.database import get_db
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.service.tasks import TaskService

router = APIRouter(prefix="/get_task", tags=["/get_task"])

@router.get("/tasks/{task_id}")
async def get_task(task_id:int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TaskService(db)

    return await service.get_task(task_id)