from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models import User
from backend.app.schemas.latter import (
    LetterResponse,
    LetterSummary,
    SubmitLetterRequest,
)
from backend.app.service.ai_check import AiService

router = APIRouter(prefix="/ai", tags=["ai"])

Database = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("/letters/check", response_model=LetterResponse)
async def check_letter(
    data: SubmitLetterRequest,
    db: Database,
    current_user: CurrentUser,
):
    return await AiService(db).check_letter(
        user_id=current_user.id,
        task_id=data.task_id,
        exam_task_id=data.exam_task_id,
        letter_text=data.letter_text,
        training_item_id=data.training_item_id,
        active_seconds=data.active_seconds,
    )


@router.get(
    "/letters/results/{result_id}", response_model=LetterResponse | LetterSummary
)
async def get_letter_result(
    result_id: int,
    db: Database,
    current_user: CurrentUser,
):
    return await AiService(db).get_letter_result(current_user.id, result_id)
