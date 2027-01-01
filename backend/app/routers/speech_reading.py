from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.speech import ReadingAnalysisResponse
from backend.app.schemas.task import FormActiveSeconds
from backend.app.service.speech_reading import SpeechReadingService
from backend.app.utils.reading_analysis import MAX_AUDIO_BYTES

router = APIRouter(prefix="/ai/oral/reading", tags=["Oral part"])

Database = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("/analyze", response_model=ReadingAnalysisResponse, status_code=202)
async def analyze_reading(
    db: Database,
    current_user: CurrentUser,
    task_id: int = Form(gt=0),
    exam_task_id: int = Form(gt=0),
    audio: UploadFile = File(),  # noqa: B008
    training_item_id: int | None = Form(default=None, gt=0),
    active_seconds: Annotated[FormActiveSeconds | None, Form()] = None,
):
    try:
        content = await audio.read(MAX_AUDIO_BYTES + 1)
    finally:
        await audio.close()
    return await SpeechReadingService(db).start(
        current_user.id,
        task_id,
        exam_task_id,
        content,
        training_item_id,
        active_seconds=active_seconds,
    )


@router.get("/analyses/{job_id}", response_model=ReadingAnalysisResponse)
async def get_reading_analysis(job_id: int, db: Database, current_user: CurrentUser):
    return await SpeechReadingService(db).get_result(current_user.id, job_id)
