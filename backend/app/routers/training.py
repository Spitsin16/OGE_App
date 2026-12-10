from fastapi import APIRouter, Depends
from backend.app.schemas.training import CreateTrainingRequest
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.database import get_db
from backend.app.models import User
from backend.app.dependencies import get_current_user
from backend.app.service.training import TrainingService

router = APIRouter(prefix="/training", tags=["/training"])

@router.post("/create")
async def create_trainig(data: CreateTrainingRequest, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TrainingService(db)

    return await service.create_training(current_user.id, data.exam_task_ids)

@router.get("/get_training_details/{training_id}")
async def get_trainig( training_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TrainingService(db)

    return await service.get_training_details(training_id, current_user.id)

@router.get("/get_training_result/{training_id}")
async def get_trainig_result( training_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TrainingService(db)

    return await service.get_training_result(training_id, current_user.id)

@router.post("/finish_training/{training_id}")
async def finish_trainig( training_id: int, db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = TrainingService(db)

    return await service.finish_training(training_id, current_user.id)