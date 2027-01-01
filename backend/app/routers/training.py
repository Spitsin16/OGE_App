from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.training import (
    AutomaticTrainingResponse,
    CreateAutomaticTrainingRequest,
    CreateTrainingRequest,
)
from backend.app.service.training import TrainingService

router = APIRouter(prefix="/training", tags=["training"])
Database = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("/automatic", response_model=AutomaticTrainingResponse)
async def start_automatic_training(
    data: CreateAutomaticTrainingRequest, db: Database, current_user: CurrentUser
):
    """Подобрать задания на указанное время или продолжить такую тренировку."""
    return await TrainingService(db).start_automatic(current_user.id, data.minutes)


@router.get("/automatic/active", response_model=AutomaticTrainingResponse | None)
async def get_active_automatic_training(db: Database, current_user: CurrentUser):
    """Найти начатую тренировку после перезапуска приложения."""
    return await TrainingService(db).active_automatic(current_user.id)


@router.post("/create")
async def create_trainig(
    data: CreateTrainingRequest, db: Database, current_user: CurrentUser
):
    service = TrainingService(db)

    return await service.create_training(current_user.id, data.exam_task_ids)


@router.get("/get_training_details/{training_id}")
async def get_trainig(training_id: int, db: Database, current_user: CurrentUser):
    service = TrainingService(db)

    return await service.get_training_details(training_id, current_user.id)


@router.get("/get_training_result/{training_id}")
async def get_trainig_result(training_id: int, db: Database, current_user: CurrentUser):
    service = TrainingService(db)

    return await service.get_training_result(training_id, current_user.id)


@router.post("/finish_training/{training_id}")
async def finish_trainig(training_id: int, db: Database, current_user: CurrentUser):
    service = TrainingService(db)

    return await service.finish_training(training_id, current_user.id)
