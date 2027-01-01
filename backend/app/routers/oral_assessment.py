from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.oral_assessment import OralAssessmentResponse
from backend.app.schemas.task import FormActiveSeconds
from backend.app.service.oral_assessment import OralAssessmentService
from backend.app.utils.reading_analysis import MAX_AUDIO_BYTES

router = APIRouter(prefix="/ai/oral", tags=["oral part"])


@router.post("/assessments", response_model=OralAssessmentResponse, status_code=202)
async def start_oral_assessment(
    task_id: int = Form(gt=0),
    exam_task_id: int = Form(gt=0),
    answer_1: UploadFile | None = File(default=None),  # noqa: B008
    answer_2: UploadFile | None = File(default=None),  # noqa: B008
    answer_3: UploadFile | None = File(default=None),  # noqa: B008
    answer_4: UploadFile | None = File(default=None),  # noqa: B008
    answer_5: UploadFile | None = File(default=None),  # noqa: B008
    answer_6: UploadFile | None = File(default=None),  # noqa: B008
    training_item_id: int | None = Form(default=None, gt=0),
    active_seconds: Annotated[FormActiveSeconds | None, Form()] = None,
    db: AsyncSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
):
    answers = []
    for audio in (answer_1, answer_2, answer_3, answer_4, answer_5, answer_6):
        if audio is None:
            answers.append(b"")
        else:
            try:
                answers.append(await audio.read(MAX_AUDIO_BYTES + 1))
            finally:
                await audio.close()
    return await OralAssessmentService(db).start(
        current_user.id,
        task_id,
        exam_task_id,
        answers,
        training_item_id,
        active_seconds=active_seconds,
    )


@router.get("/assessments/{assessment_id}", response_model=OralAssessmentResponse)
async def get_oral_assessment(
    assessment_id: int,
    db: AsyncSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
):
    return await OralAssessmentService(db).get_result(current_user.id, assessment_id)


@router.post(
    "/assessments/{assessment_id}/retry",
    response_model=OralAssessmentResponse,
    status_code=202,
)
async def retry_interview_assessment(
    assessment_id: int,
    answer_1: UploadFile | None = File(default=None),  # noqa: B008
    answer_2: UploadFile | None = File(default=None),  # noqa: B008
    answer_3: UploadFile | None = File(default=None),  # noqa: B008
    answer_4: UploadFile | None = File(default=None),  # noqa: B008
    answer_5: UploadFile | None = File(default=None),  # noqa: B008
    answer_6: UploadFile | None = File(default=None),  # noqa: B008
    db: AsyncSession = Depends(get_db),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
):
    answers = []
    for audio in (answer_1, answer_2, answer_3, answer_4, answer_5, answer_6):
        if audio is None:
            answers.append(b"")
        else:
            try:
                answers.append(await audio.read(MAX_AUDIO_BYTES + 1))
            finally:
                await audio.close()
    return await OralAssessmentService(db).retry_interview(
        current_user.id, assessment_id, answers
    )
