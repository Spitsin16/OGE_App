from pydantic import BaseModel, ConfigDict, Field

from backend.app.schemas.task import ActiveSeconds


class LetterCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    k1: int = Field(ge=0, le=3)
    k2: int = Field(ge=0, le=2)
    k3: int = Field(ge=0, le=3)
    k4: int = Field(ge=0, le=2)
    feedback: list[str] = Field(max_length=10)


class SubmitLetterRequest(BaseModel):
    task_id: int = Field(gt=0)
    exam_task_id: int = Field(gt=0)
    letter_text: str = Field(max_length=20000)
    training_item_id: int | None = Field(default=None, gt=0)
    active_seconds: ActiveSeconds | None = None


class LetterSummary(BaseModel):
    attempt_id: int
    exam_task_result_id: int
    total_score: int
    max_score: int = 10
    word_count: int


class LetterResponse(LetterCheckResult, LetterSummary):
    pass
