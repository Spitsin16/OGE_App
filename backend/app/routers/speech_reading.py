from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.speech import ReadingAnalysisResponse
from backend.app.service.speech_reading import SpeechReadingService
from backend.app.utils.reading_analysis import MAX_AUDIO_BYTES

router = APIRouter(prefix="/ai/oral/reading", tags=["Oral part"])


@router.post("/analyze", response_model=ReadingAnalysisResponse, status_code=202)
async def analyze_reading(task_id: int = Form(gt=0),exam_task_id: int = Form(gt=0),audio: UploadFile = File(),  training_item_id: int | None = Form(default=None, gt=0),db: AsyncSession = Depends(get_db),  current_user: User = Depends(get_current_user)):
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
    )


@router.get("/analyses/{job_id}", response_model=ReadingAnalysisResponse)
async def get_reading_analysis(job_id: int,db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    return await SpeechReadingService(db).get_result(current_user.id, job_id)
