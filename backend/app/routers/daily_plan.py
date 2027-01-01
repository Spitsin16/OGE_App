from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.daily_plan import DailyPlanResponse, StartDailyPlanRequest
from backend.app.service.daily_schedule import DailyScheduleService

router = APIRouter(prefix="/daily-plan", tags=["daily-plan"])
Database = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("/today", response_model=DailyPlanResponse)
async def get_today(
    db: Database, user: CurrentUser, minutes: int = 30
) -> DailyPlanResponse:
    return await DailyScheduleService(db).today(user.id, minutes)


@router.post("/start", response_model=DailyPlanResponse)
async def start_today(
    data: StartDailyPlanRequest, db: Database, user: CurrentUser
) -> DailyPlanResponse:
    return await DailyScheduleService(db).start(user.id, data.minutes)


@router.get("/{plan_id}", response_model=DailyPlanResponse)
async def get_daily_plan(
    plan_id: int, db: Database, user: CurrentUser
) -> DailyPlanResponse:
    return await DailyScheduleService(db).get(user.id, plan_id)


@router.post("/{plan_id}/steps/{step_id}/complete", response_model=DailyPlanResponse)
async def complete_daily_step(
    plan_id: int, step_id: int, db: Database, user: CurrentUser
) -> DailyPlanResponse:
    return await DailyScheduleService(db).complete_step(user.id, plan_id, step_id)
